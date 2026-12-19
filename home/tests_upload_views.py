"""Uploads: AWS URL field and the large-file upload endpoints (presign / server fallback / media register)."""
import json
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from home import tests_installments
from home.models import MediaLibrary
from menu.forms import UploadForm

TMP_MEDIA = tempfile.mkdtemp()
LOCAL_STORAGE = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(AWS_ACCESS_KEY_ID=None, AWS_SECRET_ACCESS_KEY=None, STORAGES=LOCAL_STORAGE,
                   MEDIA_ROOT=TMP_MEDIA, MEDIA_URL="/media/")
class UploadFileTests(TestCase):
    setUp = tests_installments.InstallmentFlowTests.setUp

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP_MEDIA, ignore_errors=True)

    def post_json(self, name, payload):
        return self.client.post(reverse(name), json.dumps(payload), content_type="application/json")

    def test_presign_without_s3_falls_back_to_server(self):
        self.client.force_login(self.admin)
        resp = self.post_json("upload_presign", {"filename": "lecture.mp4", "size": 1024, "content_type": "video/mp4"})
        self.assertEqual(resp.json(), {"success": True, "mode": "server"})

        too_big = self.post_json("upload_presign", {"filename": "huge.mp4", "size": 6 * 1024 ** 3})
        self.assertEqual(too_big.status_code, 400)

    def test_server_upload_material_and_media(self):
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("upload_file_server"), {
            "file": SimpleUploadedFile("My Lecture (1).pdf", b"%PDF-1.4 test", content_type="application/pdf"),
            "purpose": "material",
        })
        data = resp.json()
        self.assertTrue(data["success"])
        self.assertTrue(data["key"].startswith("uploads/materials/"))
        self.assertTrue(data["key"].endswith("My-Lecture-1.pdf"))
        self.assertFalse(MediaLibrary.objects.exists())

        resp = self.client.post(reverse("upload_file_server"), {
            "file": SimpleUploadedFile("clip.mp4", b"0000", content_type="video/mp4"),
            "purpose": "media",
        })
        media = resp.json()["media"]
        row = MediaLibrary.objects.get(id=media["id"])
        self.assertEqual((row.media_type, row.file_type), ("video", "mp4"))

    def test_media_register_rejects_foreign_keys(self):
        self.client.force_login(self.admin)
        for key in ["../secret", "private/x.mp4", "uploads/materials/2026/01/x.mp4"]:
            self.assertEqual(self.post_json("media_register_s3", {"key": key}).status_code, 400, key)
        ok = self.post_json("media_register_s3", {"key": "uploads/abc_photo.png", "name": "photo.png", "size": 2048})
        self.assertEqual(MediaLibrary.objects.get(id=ok.json()["media"]["id"]).media_type, "image")

    def test_anonymous_cannot_upload(self):
        resp = self.post_json("upload_presign", {"filename": "a.mp4", "size": 1})
        self.assertEqual(resp.status_code, 302)

    def test_form_aws_url(self):
        form = UploadForm()
        self.assertIn("aws_url", form.fields)
        self.assertEqual(form.fields["aws_url"].max_length, 1000)
        f = UploadForm(data={"aws_url": "javascript:alert(1)"})
        f.is_valid()
        self.assertIn("aws_url", f.errors)
        f = UploadForm(data={"aws_url": "https://bucket.s3.amazonaws.com/L&M # 4 NOTES.mp4"})
        f.is_valid()
        self.assertNotIn("aws_url", f.errors)

    def test_create_video_json_returns_what_the_picker_needs(self):
        """The upload form selects a new video straight from this response (preview + format)."""
        self.client.force_login(self.admin)
        url = reverse("video_library_create_json")
        res = self.client.post(url, {
            "title": "Lecture", "upload_type": "media",
            "video_file": SimpleUploadedFile("lecture.mp4", b"x", content_type="video/mp4"),
        }).json()
        self.assertTrue(res["success"], res)
        self.assertEqual(res["video"]["type"], "video")
        self.assertTrue(res["video"]["url"].endswith(".mp4"))

        link = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        res = self.client.post(url, {"title": "Talk", "upload_type": "youtube", "youtube_url": link}).json()
        self.assertTrue(res["success"], res)
        self.assertEqual((res["video"]["type"], res["video"]["url"]), ("youtube", link))
