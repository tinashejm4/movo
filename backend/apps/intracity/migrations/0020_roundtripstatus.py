from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


def backfill_round_trip_status(apps, schema_editor):
    RoundTripOrder = apps.get_model("intracity", "RoundTripOrder")
    RoundTripStatus = apps.get_model("intracity", "RoundTripStatus")
    alias = schema_editor.connection.alias
    RoundTripStatus.objects.using(alias).bulk_create([
        RoundTripStatus(
            order_id=order.pk,
            status=order.status,
            updated_at=order.created_at,
        )
        for order in RoundTripOrder.objects.using(alias).all().iterator()
    ])


class Migration(migrations.Migration):
    dependencies = [("intracity", "0019_roundtriporder_expired_at_roundtriporder_is_renewed_and_more")]

    operations = [
        migrations.CreateModel(
            name="RoundTripStatus",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("status", models.CharField(choices=[("Pending", "Pending"), ("Assigned", "Assigned"), ("In Transit", "In Transit"), ("Exception", "Exception"), ("Completed", "Completed"), ("Expired", "Expired"), ("Cancelled", "Cancelled")], max_length=20)),
                ("comments", models.TextField(blank=True, max_length=500)),
                ("updated_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("order", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="status_history", to="intracity.roundtriporder")),
            ],
            options={"ordering": ["updated_at", "pk"]},
        ),
        migrations.RunPython(backfill_round_trip_status, migrations.RunPython.noop),
    ]
