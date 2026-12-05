"""Active valet-day blocks count as busy time for a detailer."""
import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("main", "0010_remove_timeslot_trainingrecord"),
    ]

    operations = [
        migrations.AddField(
            model_name="job",
            name="valet_day_id",
            field=models.UUIDField(blank=True, db_index=True, null=True),
        ),
        migrations.CreateModel(
            name="ValetDayBlock",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("valet_day_id", models.UUIDField(db_index=True)),
                ("starts_at", models.DateTimeField()),
                ("ends_at", models.DateTimeField()),
                (
                    "status",
                    models.CharField(
                        choices=[("active", "Active"), ("released", "Released")],
                        default="active",
                        max_length=20,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "detailer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="valet_day_blocks",
                        to="main.detailer",
                    ),
                ),
            ],
        ),
        migrations.AddIndex(
            model_name="valetdayblock",
            index=models.Index(fields=["detailer", "status", "starts_at"], name="main_vblock_detailer_idx"),
        ),
        migrations.AddConstraint(
            model_name="valetdayblock",
            constraint=models.UniqueConstraint(
                condition=models.Q(("status", "active")),
                fields=("valet_day_id",),
                name="one_active_valet_day_block",
            ),
        ),
    ]
