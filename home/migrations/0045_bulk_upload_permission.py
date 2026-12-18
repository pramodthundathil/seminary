from django.db import migrations
from django.utils import timezone

PERMISSION_NAME = "bulk-upload-users"


def add_permission(apps, schema_editor):
    Permissions = apps.get_model("home", "Permissions")
    if not Permissions.objects.filter(name=PERMISSION_NAME).exists():
        now = timezone.now()
        Permissions.objects.create(
            name=PERMISSION_NAME,
            group_name="users",
            guard_name="web",
            created_at=now,
            updated_at=now,
        )


def remove_permission(apps, schema_editor):
    Permissions = apps.get_model("home", "Permissions")
    Permissions.objects.filter(name=PERMISSION_NAME).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("home", "0044_uploads_aws_url_length"),
    ]

    operations = [
        migrations.RunPython(add_permission, remove_permission),
    ]
