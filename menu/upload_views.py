"""Large-file uploads for study material (Uploads) and the media library selector.

The browser asks for a presigned S3 PUT URL and sends the file straight to S3, so the
file never passes through Django and the size limit is S3's single-PUT limit (5 GB).
When S3 is not configured, or the bucket rejects the browser's PUT (e.g. CORS), the
page falls back to `upload_file_server`, which streams the file to default storage.
"""
import json
import os
import re
import uuid

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.files.storage import default_storage
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_POST

from home.decorators import role_redirection
from home.models import MediaLibrary

MAX_UPLOAD_BYTES = 5 * 1024 ** 3  # S3 single PUT limit
IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "webp"}
VIDEO_EXTS = {"mp4", "avi", "mov", "wmv", "flv", "mkv", "webm", "m4v"}
PREFIXES = {"material": "uploads/materials", "media": "uploads"}


def _s3_ready():
    return bool(getattr(settings, "AWS_ACCESS_KEY_ID", None) and getattr(settings, "AWS_SECRET_ACCESS_KEY", None))


def _s3_client():
    import boto3
    from botocore.config import Config

    region = settings.AWS_S3_REGION_NAME
    return boto3.client(
        "s3",
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        region_name=region,
        endpoint_url=f"https://s3.{region}.amazonaws.com",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


def _safe_name(name):
    base, ext = os.path.splitext(os.path.basename(name or "file"))
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-.")[:80] or "file"
    ext = re.sub(r"[^A-Za-z0-9.]", "", ext)[:10].lower()
    return f"{base}{ext}"


def _new_key(filename, purpose):
    prefix = PREFIXES.get(purpose, PREFIXES["material"])
    if purpose == "material":
        now = timezone.now()
        prefix = f"{prefix}/{now:%Y}/{now:%m}"
    return f"{prefix}/{uuid.uuid4().hex[:12]}_{_safe_name(filename)}"


def _ext(name):
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _key_allowed(key):
    return bool(key) and ".." not in key and any(key.startswith(p + "/") for p in PREFIXES.values())


def _human_size(size):
    size = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.2f} {unit}"
        size /= 1024


@login_required
@role_redirection
@require_POST
def upload_presign(request):
    """Return a presigned S3 PUT URL for one file, or mode=server when S3 is unavailable."""
    try:
        data = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"success": False, "message": "Invalid request."}, status=400)

    filename = (data.get("filename") or "").strip()
    content_type = (data.get("content_type") or "application/octet-stream").strip()[:120]
    purpose = data.get("purpose") if data.get("purpose") in PREFIXES else "material"
    try:
        size = int(data.get("size") or 0)
    except (TypeError, ValueError):
        size = 0

    if not filename:
        return JsonResponse({"success": False, "message": "File name is required."}, status=400)
    if size > MAX_UPLOAD_BYTES:
        return JsonResponse({"success": False, "message": "File is larger than the 5 GB limit."}, status=400)
    if not _s3_ready():
        return JsonResponse({"success": True, "mode": "server"})

    key = _new_key(filename, purpose)
    try:
        url = _s3_client().generate_presigned_url(
            "put_object",
            Params={"Bucket": settings.AWS_STORAGE_BUCKET_NAME, "Key": key, "ContentType": content_type},
            ExpiresIn=6 * 3600,
        )
    except Exception as exc:  # credentials / config problems: let the page use the server path
        return JsonResponse({"success": True, "mode": "server", "message": str(exc)})

    return JsonResponse({
        "success": True,
        "mode": "s3",
        "upload_url": url,
        "content_type": content_type,
        "key": key,
        "file_url": default_storage.url(key),
    })


@login_required
@role_redirection
@require_POST
def upload_file_server(request):
    """Fallback: receive the file and save it to default storage (S3 when configured)."""
    f = request.FILES.get("file")
    if not f:
        return JsonResponse({"success": False, "message": "No file provided."}, status=400)
    if f.size > MAX_UPLOAD_BYTES:
        return JsonResponse({"success": False, "message": "File is larger than the 5 GB limit."}, status=400)
    purpose = request.POST.get("purpose") if request.POST.get("purpose") in PREFIXES else "material"

    key = default_storage.save(_new_key(f.name, purpose), f)
    resp = {"success": True, "key": key, "file_url": default_storage.url(key)}
    if purpose == "media":
        resp["media"] = _media_payload(_create_media(request.user, key, f.name, f.size))
    return JsonResponse(resp)


@login_required
@role_redirection
@require_POST
def media_register_s3(request):
    """After a direct S3 upload, record the object in the media library."""
    try:
        data = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"success": False, "message": "Invalid request."}, status=400)
    key = (data.get("key") or "").strip()
    # media keys are "uploads/<id>_<name>": one level, never the materials folder
    if not _key_allowed(key) or not key.startswith(PREFIXES["media"] + "/") or key.count("/") != 1:
        return JsonResponse({"success": False, "message": "Invalid file key."}, status=400)

    size = data.get("size") or 0
    if _s3_ready():
        try:
            head = _s3_client().head_object(Bucket=settings.AWS_STORAGE_BUCKET_NAME, Key=key)
            size = head.get("ContentLength", size)
        except Exception:
            return JsonResponse({"success": False, "message": "The file was not found on S3."}, status=400)

    media = _create_media(request.user, key, data.get("name") or key.rsplit("/", 1)[-1], size)
    return JsonResponse({"success": True, "media": _media_payload(media)})


def _create_media(user, key, name, size):
    ext = _ext(name)
    media_type = "image" if ext in IMAGE_EXTS else "video" if ext in VIDEO_EXTS else "file"
    media = MediaLibrary(
        file_name=name[:500],
        file_type=ext,
        file_size=_human_size(size),
        media_type=media_type,
        slider_file_path="",
        created_by=user,
        updated_by=user,
    )
    media.file_path.name = key
    media.thumb_file_path = default_storage.url(key)[:250] if media_type == "image" else ""
    media.save()
    return media


def _media_payload(media):
    url = media.file_path.url
    return {
        "id": media.id,
        "name": media.file_name,
        "url": url,
        "type": media.media_type,
        "thumb": url if media.media_type == "image" else "",
    }
