from django.db import migrations, models


def backfill_app_target(apps, schema_editor):
    Notification = apps.get_model("notifications", "Notification")
    Notification.objects.filter(event_type__startswith="shift.").update(app_target="biker")
    Notification.objects.filter(
        event_type="package.assigned", title="New delivery assigned"
    ).update(app_target="biker")
    Notification.objects.filter(event_type="announcement.published").update(app_target="customer")


class Migration(migrations.Migration):
    dependencies = [("notifications", "0006_notificationoutbox_delivered_device_token_ids")]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="app_target",
            field=models.CharField(
                choices=[("customer", "Customer"), ("biker", "Biker")],
                default="customer", max_length=20,
            ),
        ),
        migrations.RunPython(backfill_app_target, migrations.RunPython.noop),
        migrations.AddIndex(
            model_name="notification",
            index=models.Index(fields=["user", "app_target", "read_at"], name="notif_user_app_read_idx"),
        ),
    ]
