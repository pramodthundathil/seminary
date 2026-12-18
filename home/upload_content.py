"""What an Uploads row actually holds, for previews in the admin and student pages.

An upload's content comes from exactly one source: a YouTube video, a Video
library entry, or an AWS / file URL. Its Media Library item is only the
thumbnail image, never the content.
"""
import os
import re
from urllib.parse import quote, unquote, urlparse

YOUTUBE_RE = re.compile(
    r'(?:youtube\.com/(?:watch\?(?:.*&)?v=|embed/|v/|shorts/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})'
)

VIDEO_EXTS = {'mp4', 'webm', 'mov', 'm4v', 'avi', 'mkv', 'wmv', 'flv', 'ogv'}
AUDIO_EXTS = {'mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac'}
IMAGE_EXTS = {'jpg', 'jpeg', 'png', 'gif', 'webp', 'svg', 'bmp'}
OFFICE_EXTS = {'doc', 'docx', 'ppt', 'pptx', 'pps', 'ppsx', 'xls', 'xlsx'}
TEXT_EXTS = {'txt', 'csv'}

# kind -> (label, Font Awesome icon)
KIND_META = {
    'youtube': ('YouTube video', 'fab fa-youtube'),
    'video': ('Video', 'fas fa-film'),
    'audio': ('Audio', 'fas fa-music'),
    'pdf': ('PDF document', 'fas fa-file-pdf'),
    'office': ('Document', 'fas fa-file-word'),
    'image': ('Image', 'fas fa-file-image'),
    'text': ('Text file', 'fas fa-file-alt'),
    'file': ('File', 'fas fa-file'),
    'none': ('No content', 'fas fa-ban'),
}
OFFICE_LABELS = {
    'doc': ('Word document', 'fas fa-file-word'), 'docx': ('Word document', 'fas fa-file-word'),
    'ppt': ('PowerPoint', 'fas fa-file-powerpoint'), 'pptx': ('PowerPoint', 'fas fa-file-powerpoint'),
    'pps': ('PowerPoint', 'fas fa-file-powerpoint'), 'ppsx': ('PowerPoint', 'fas fa-file-powerpoint'),
    'xls': ('Excel sheet', 'fas fa-file-excel'), 'xlsx': ('Excel sheet', 'fas fa-file-excel'),
}

SOURCE_LABELS = {'youtube': 'YouTube', 'video': 'Video library', 'aws': 'AWS / file URL', 'media': 'Media library', '': 'None'}


def youtube_id(url):
    m = YOUTUBE_RE.search(url or '')
    return m.group(1) if m else ''


def _ext(url):
    path = urlparse(url or '').path or (url or '')
    return os.path.splitext(path)[1].lstrip('.').lower()


def _abs_url(val):
    from menu.templatetags.custom_filters import media_url
    return media_url(val)


def _safe(url):
    """Percent-encode spaces etc. without touching an already-valid URL.
    '#' is encoded too: stored file URLs never carry a fragment, but S3 keys can contain '#'."""
    return quote(url, safe=":/?&=%~+@,;!$'()*[]") if url else ''


def _file_url(field):
    if not field:
        return ''
    try:
        return field.url
    except Exception:
        return _abs_url(str(field))


def _media_is_image(media):
    mt = (media.media_type or '').strip().lower()
    if mt in ('image', 'images', 'photo'):
        return True
    return _ext(str(media.file_path or media.file_name or '')) in IMAGE_EXTS


def thumbnail_url(upload):
    media = upload.media
    if media and media.file_path and _media_is_image(media):
        return _safe(_file_url(media.file_path))
    yt = upload.youtube or (upload.video_id.youtube if upload.video_id else None)
    if yt:
        if yt.thumb_file_path:
            return _safe(_abs_url(yt.thumb_file_path))
        vid = youtube_id(yt.file_path)
        if vid:
            return f'https://img.youtube.com/vi/{vid}/hqdefault.jpg'
    return ''


def describe(upload):
    """Return a dict describing the upload's real content."""
    source, url, title = '', '', ''

    if upload.youtube_id and upload.youtube:
        source, url = 'youtube', (upload.youtube.file_path or '').strip()
    elif upload.video_id_id and upload.video_id:
        video = upload.video_id
        source, title = 'video', video.title or ''
        if video.youtube:
            url = (video.youtube.file_path or '').strip()
        elif video.media and video.media.file_path:
            url = _file_url(video.media.file_path)
    elif (upload.aws_url or '').strip():
        source, url = 'aws', _abs_url(upload.aws_url.strip())
    elif upload.media and upload.media.file_path and not _media_is_image(upload.media):
        # legacy rows whose only content is a non-image media file
        source, url = 'media', _file_url(upload.media.file_path)

    yt = youtube_id(url)
    ext = '' if yt else _ext(_safe(url))
    if not url:
        kind = 'none'
    elif yt:
        kind = 'youtube'
    elif ext in VIDEO_EXTS:
        kind = 'video'
    elif ext in AUDIO_EXTS:
        kind = 'audio'
    elif ext == 'pdf':
        kind = 'pdf'
    elif ext in OFFICE_EXTS:
        kind = 'office'
    elif ext in IMAGE_EXTS:
        kind = 'image'
    elif ext in TEXT_EXTS:
        kind = 'text'
    else:
        kind = 'file'

    url = url if yt else _safe(url)
    ext = ext if yt else _ext(url)
    label, icon = OFFICE_LABELS.get(ext) if kind == 'office' else KIND_META[kind]

    embed = ''
    if kind == 'youtube':
        embed = f'https://www.youtube.com/embed/{yt}?rel=0'
    elif kind == 'pdf':
        embed = url + '#toolbar=1&view=FitH'
    elif kind == 'office' and url.startswith('http'):
        embed = 'https://view.officeapps.live.com/op/embed.aspx?src=' + quote(url, safe='')
    elif kind == 'text':
        embed = url

    return {
        'source': source,
        'source_label': SOURCE_LABELS[source],
        'kind': kind,
        'label': label,
        'icon': icon,
        'ext': ext,
        'url': url,
        'embed_url': embed,
        'youtube_id': yt,
        'title': title,
        'file_name': unquote(os.path.basename(urlparse(url).path)) if url and not yt else '',
        'thumb': thumbnail_url(upload),
    }
