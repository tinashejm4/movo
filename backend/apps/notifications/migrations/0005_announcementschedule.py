from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0004_announcement_and_read_receipts"),
    ]

    operations = [
        migrations.CreateModel(
            name="AnnouncementSchedule",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("interval_days", models.PositiveSmallIntegerField()),
                ("starts_at", models.DateTimeField()),
                ("end_date", models.DateField()),
                ("next_send_at", models.DateTimeField()),
                ("status", models.CharField(choices=[("scheduled", "Scheduled"), ("active", "Active"), ("paused", "Paused"), ("completed", "Completed"), ("cancelled", "Cancelled")], default="scheduled", max_length=16)),
                ("sent_count", models.PositiveIntegerField(default=0)),
                ("last_sent_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("announcement", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="recurring_schedule", to="notifications.announcement")),
            ],
            options={
                "ordering": ("next_send_at", "id"),
                "indexes": [models.Index(fields=["status", "next_send_at"], name="notif_sched_status_next_idx")],
            },
        ),
    ]
