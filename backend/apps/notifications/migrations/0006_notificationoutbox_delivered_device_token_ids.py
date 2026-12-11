from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0005_announcementschedule"),
    ]

    operations = [
        migrations.AddField(
            model_name="notificationoutbox",
            name="delivered_device_token_ids",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
