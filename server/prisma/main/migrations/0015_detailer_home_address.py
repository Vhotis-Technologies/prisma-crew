from django.db import migrations, models


def copy_signup_address_text(apps, schema_editor):
    """Copy stored signup address text. Do not copy GPS lat/lng — login overwrites those."""
    Detailer = apps.get_model("main", "Detailer")
    for detailer in Detailer.objects.all().iterator():
        if detailer.home_address:
            continue
        parts = [detailer.address, detailer.city, detailer.post_code, detailer.country]
        text = ", ".join(part for part in parts if part)
        if not text:
            continue
        detailer.home_address = text[:255]
        detailer.save(update_fields=["home_address"])


class Migration(migrations.Migration):

    dependencies = [
        ("main", "0014_notification_type_tip_received"),
    ]

    operations = [
        migrations.AddField(
            model_name="detailer",
            name="home_address",
            field=models.CharField(blank=True, max_length=255, null=True),
        ),
        migrations.AddField(
            model_name="detailer",
            name="home_latitude",
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="detailer",
            name="home_longitude",
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.RunPython(copy_signup_address_text, migrations.RunPython.noop),
    ]
