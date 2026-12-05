# Merge migration: reconciles the 0011 that was generated and applied on the
# production server (index rename + notification choices, never committed)
# with the repo's 0011_valet_day_block -> 0012_job_valet_day_display branch.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('main', '0011_rename_main_jobrea_booking_b1d7a0_idx_main_jobrea_booking_8eed9d_idx_and_more'),
        ('main', '0012_job_valet_day_display'),
    ]

    operations = [
    ]