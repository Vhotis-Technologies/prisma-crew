"""Venue name, bay instructions, and window copied onto a valet job."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("main", "0011_valet_day_block"),
    ]

    operations = [
        migrations.AddField(
            model_name="job",
            name="valet_venue_name",
            field=models.CharField(blank=True, max_length=200),
        ),
        migrations.AddField(
            model_name="job",
            name="valet_bay_instructions",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="job",
            name="valet_window_label",
            field=models.CharField(blank=True, max_length=32),
        ),
        migrations.AddField(
            model_name="job",
            name="valet_location_note",
            field=models.TextField(blank=True),
        ),
    ]
