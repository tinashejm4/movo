import secrets
import uuid

from django.db import models
from django.utils import timezone
from django.contrib.auth.models import User
from apps.users.models import Customer, City, Biker, Suburb
from apps.bookkeeping.models import ExchangeRate
from apps.transporters.handover_verifiers import new_salt_hex


class Package(models.Model):
    slug = models.SlugField(max_length=250, null=False, blank=False, editable=False)
    sender = models.ForeignKey(
        Customer, on_delete=models.CASCADE, related_name="local_sender"
    )
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="created_intracity_packages",
    )
    receiver = models.ForeignKey(
        Customer, on_delete=models.CASCADE, related_name="local_receiver"
    )
    is_sender_initiated = models.BooleanField(default=True)
    city = models.ForeignKey(City, on_delete=models.DO_NOTHING)
    biker = models.ForeignKey(Biker, on_delete=models.SET_NULL, null=True, blank=True)
    pickup_area = models.ForeignKey(
        Suburb,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pickup_area",
    )
    pickup_address = models.CharField(max_length=255)
    dropoff_area = models.ForeignKey(
        Suburb,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dropoff_area",
    )
    dropoff_address = models.CharField(max_length=255)
    sender_code = models.CharField(max_length=20)
    is_fast_delivery = models.BooleanField(default=False)
    receiver_code = models.CharField(max_length=20)
    comments = models.TextField(max_length=500, null=True, blank=True)
    assigned_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    added_at = models.DateTimeField(auto_now_add=True)
    is_renewed = models.BooleanField(default=False)
    renewed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.id} {self.sender} to {self.receiver}"

    def generate_unique_slug(self):
        while True:
            candidate = f"mov-{secrets.token_hex(6)}"
            if not Package.objects.filter(slug=candidate).exists():
                return candidate

    def save(self, *args, **kwargs):
        previous_biker_id = None
        if self.pk:
            previous_biker_id = type(self).objects.filter(pk=self.pk).values_list(
                "biker_id", flat=True
            ).first()
        if not self.slug:
            self.slug = self.generate_unique_slug()
        super().save(*args, **kwargs)
        biker_was_saved = kwargs.get("update_fields") is None or "biker" in kwargs["update_fields"]
        if biker_was_saved and self.biker_id and self.biker_id != previous_biker_id:
            PackageAssignment.objects.create(package=self, biker_id=self.biker_id)


class PackageAssignment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    package = models.ForeignKey(Package, on_delete=models.CASCADE, related_name="assignments")
    biker = models.ForeignKey(Biker, on_delete=models.CASCADE)
    assigned_at = models.DateTimeField(auto_now_add=True)
    pickup_salt = models.CharField(max_length=32, default=new_salt_hex)
    dropoff_salt = models.CharField(max_length=32, default=new_salt_hex)


class PackageStatus(models.Model):
    status_choices = [
        ("Pending", "Pending"),
        ("Assigned", "Assigned"),
        ("In Transit", "In Transit"),
        ("Delivered", "Delivered"),
        ("Cancelled", "Cancelled"),
        ("Expired", "Expired"),
    ]

    package = models.ForeignKey(Package, on_delete=models.CASCADE)
    status = models.CharField(max_length=20, choices=status_choices, default="Pending")
    comments = models.TextField(max_length=500, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.status} - {self.package.slug}"


class PackageImage(models.Model):
    package = models.ForeignKey(Package, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField(upload_to="package_images/")
    uploaded_at = models.DateTimeField(auto_now_add=True)
    upload_id = models.UUIDField(unique=True, null=True, blank=True)
    upload_sha256 = models.CharField(max_length=64, blank=True)
    stage = models.CharField(max_length=10, blank=True)
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    assignment = models.ForeignKey(PackageAssignment, on_delete=models.SET_NULL, null=True, blank=True)

    def __str__(self):
        return f"Image for Package {self.package.slug}"


class HandoverAttempt(models.Model):
    id = models.UUIDField(primary_key=True, editable=False)
    package = models.ForeignKey(Package, on_delete=models.CASCADE)
    biker = models.ForeignKey(Biker, on_delete=models.CASCADE)
    assignment = models.ForeignKey(PackageAssignment, on_delete=models.CASCADE)
    image = models.ForeignKey(PackageImage, on_delete=models.PROTECT, null=True, blank=True)
    stage = models.CharField(max_length=10)
    cash_received = models.BooleanField(default=False)
    fingerprint = models.CharField(max_length=64)
    code_valid = models.BooleanField(default=False)
    outcome = models.CharField(max_length=12)
    conflict_reason = models.CharField(max_length=100, blank=True)
    response_status = models.PositiveSmallIntegerField()
    response_data = models.JSONField(default=dict)
    captured_at = models.DateTimeField(null=True, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    resolved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    resolution_reason = models.TextField(blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)


class Invoice(models.Model):
    payment_methods = [
        ("Ecocash", "Ecocash"),
        ("Cash", "Cash"),
        ("PaynowEcocash", "PaynowEcocash"),
    ]

    package = models.OneToOneField(Package, on_delete=models.CASCADE, null=True, blank=True)
    round_trip = models.OneToOneField(
        "RoundTripOrder", on_delete=models.CASCADE, null=True, blank=True,
        related_name="invoice",
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    exchange_rate = models.ForeignKey(
        ExchangeRate, on_delete=models.SET_NULL, null=True, blank=True
    )
    is_pay_forward = models.BooleanField(default=False)
    payment_method = models.CharField(
        max_length=20, choices=payment_methods, default="Cash", null=True, blank=True
    )
    is_paid = models.BooleanField(default=False)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=(models.Q(package__isnull=False, round_trip__isnull=True)
                       | models.Q(package__isnull=True, round_trip__isnull=False)),
            name="intracity_invoice_one_owner",
        )]

    def __str__(self):
        return (
            f'Payment for {(self.package or self.round_trip).slug} - {"Paid" if self.is_paid else "Unpaid"}'
        )

    def amount_in_zig(self):
        if self.exchange_rate:
            return float(self.amount) * float(self.exchange_rate.rate)
        return None


class RefundReview(models.Model):
    OUTCOMES = [("pending_review", "Pending review"), ("refunded", "Refunded"), ("rejected", "Rejected")]

    invoice = models.OneToOneField(Invoice, on_delete=models.PROTECT, related_name="refund_review")
    recipient = models.ForeignKey(Customer, on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment_method = models.CharField(max_length=20)
    status = models.CharField(max_length=20, choices=OUTCOMES, default="pending_review")
    reference = models.CharField(max_length=100, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)


class Price(models.Model):
    city = models.ForeignKey(City, on_delete=models.CASCADE)
    base_price = models.DecimalField(max_digits=10, decimal_places=2)
    rate_per_km = models.DecimalField(max_digits=10, decimal_places=2)
    fast_delivery_multiplier = models.DecimalField(
        max_digits=5, decimal_places=2, default=1.5
    )
    is_locked = models.BooleanField(default=False) #system cannot override this price once locked

    def __str__(self):
        return f"Price for {self.city.name} - Base: {self.base_price}, Rate per KM: {self.rate_per_km}, Fast Delivery Multiplier: {self.fast_delivery_multiplier}"


class SuburbSearchLog(models.Model):
    query = models.CharField(max_length=150)
    normalized_query = models.CharField(max_length=150)
    result_count = models.PositiveIntegerField(default=0)
    had_results = models.BooleanField(default=False)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.query} ({self.result_count})"


class EcocashPayment(models.Model):
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE)
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE)
    phone_number = models.CharField(max_length=20)
    client_correlator = models.CharField(
        max_length=100, blank=True, null=True
    )  # for the client correlator used in the Ecocash API request
    request_response = models.JSONField(
        blank=True, null=True
    )  # for the first response from the Ecocash API when initiating the payment request
    provider_response = models.JSONField(
        blank=True, null=True
    )  # for the response from the Ecocash API after processing the payment
    is_successful = models.BooleanField(default=False)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"EcoCash Payment for Invoice {self.invoice.id} - {'Successful' if self.is_successful else 'Failed'}"


class PaynowPayment(models.Model):
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE)
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE)
    phone_number = models.CharField(max_length=20)
    reference = models.CharField(max_length=100, unique=True)
    poll_url = models.URLField(max_length=200, blank=True, null=True)
    is_successful = models.BooleanField(default=False)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Invoice: {self.invoice.id} - {'Successful' if self.is_successful else 'Failed'}"


class RoundTripOrder(models.Model):
    STATUS = [(value, value) for value in (
        "Pending", "Assigned", "In Transit", "Exception", "Completed", "Expired", "Cancelled"
    )]
    slug = models.SlugField(max_length=32, unique=True, editable=False)
    sender = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="round_trips_sent")
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="created_intracity_round_trips",
    )
    recipient = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="round_trips_received")
    city = models.ForeignKey(City, on_delete=models.PROTECT)
    biker = models.ForeignKey(Biker, on_delete=models.SET_NULL, null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS, default="Pending")
    cash_amount = models.DecimalField(max_digits=10, decimal_places=2)
    cash_currency = models.CharField(max_length=3, choices=[("USD", "USD"), ("ZIG", "ZIG")])
    is_fast_delivery = models.BooleanField(default=False)
    comments = models.TextField(max_length=500, blank=True)
    assigned_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    expired_at = models.DateTimeField(null=True, blank=True)
    is_renewed = models.BooleanField(default=False)
    renewed_at = models.DateTimeField(null=True, blank=True)
    exception_reason = models.CharField(max_length=120, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "created_at"], name="intracity_rt_queue_idx"),
            models.Index(fields=["biker", "status"], name="intracity_rt_biker_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = f"rt-{secrets.token_hex(6)}"
        super().save(*args, **kwargs)


class RoundTripStatus(models.Model):
    order = models.ForeignKey(RoundTripOrder, on_delete=models.CASCADE, related_name="status_history")
    status = models.CharField(max_length=20, choices=RoundTripOrder.STATUS)
    comments = models.TextField(max_length=500, blank=True)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["updated_at", "pk"]

    def __str__(self):
        return f"{self.status} - {self.order.slug}"


class RoundTripParcel(models.Model):
    order = models.OneToOneField(RoundTripOrder, on_delete=models.CASCADE, related_name="parcel")
    description = models.TextField(max_length=500)


class RoundTripAssignment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(RoundTripOrder, on_delete=models.CASCADE, related_name="assignments")
    biker = models.ForeignKey(Biker, on_delete=models.PROTECT)
    assigned_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)


class RoundTripStop(models.Model):
    KINDS = [(value, value) for value in ("sender_pickup", "recipient", "sender_return")]
    order = models.ForeignKey(RoundTripOrder, on_delete=models.CASCADE, related_name="stops")
    sequence = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=20, choices=KINDS)
    area = models.ForeignKey(Suburb, on_delete=models.PROTECT)
    address = models.CharField(max_length=255)
    contact = models.ForeignKey(Customer, on_delete=models.PROTECT)
    completed_at = models.DateTimeField(null=True, blank=True)
    otp_hash = models.CharField(max_length=128, blank=True)
    otp_encrypted = models.TextField(blank=True)
    otp_issued_at = models.DateTimeField(null=True, blank=True)
    otp_used_at = models.DateTimeField(null=True, blank=True)
    otp_failures = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sequence"]
        constraints = [models.UniqueConstraint(fields=["order", "sequence"], name="uniq_round_trip_stop_sequence")]


class RoundTripStopAction(models.Model):
    TYPES = [(value, value) for value in (
        "PICKUP_ITEM", "DROP_OFF_ITEM", "COLLECT_CASH", "HAND_OVER_CASH", "VERIFY_HANDOFF"
    )]
    stop = models.ForeignKey(RoundTripStop, on_delete=models.CASCADE, related_name="actions")
    action = models.CharField(max_length=20, choices=TYPES)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["stop", "action"], name="uniq_round_trip_stop_action")]


class RoundTripPOD(models.Model):
    stop = models.OneToOneField(RoundTripStop, on_delete=models.PROTECT, related_name="pod")
    assignment = models.ForeignKey(RoundTripAssignment, on_delete=models.PROTECT)
    image = models.ImageField(upload_to="round_trip_pod/")
    upload_id = models.UUIDField(unique=True)
    sha256 = models.CharField(max_length=64)
    uploaded_by = models.ForeignKey(User, on_delete=models.PROTECT)
    uploaded_at = models.DateTimeField(auto_now_add=True)


class RoundTripCashEvent(models.Model):
    KINDS = [("collected", "Collected"), ("returned", "Returned")]
    order = models.ForeignKey(RoundTripOrder, on_delete=models.PROTECT, related_name="cash_events")
    stop = models.OneToOneField(RoundTripStop, on_delete=models.PROTECT)
    assignment = models.ForeignKey(RoundTripAssignment, on_delete=models.PROTECT)
    kind = models.CharField(max_length=10, choices=KINDS)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3)
    recorded_by = models.ForeignKey(User, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)


class RoundTripVerificationAttempt(models.Model):
    stop = models.ForeignKey(RoundTripStop, on_delete=models.CASCADE, related_name="verification_attempts")
    assignment = models.ForeignKey(RoundTripAssignment, on_delete=models.PROTECT)
    biker = models.ForeignKey(Biker, on_delete=models.PROTECT)
    accepted = models.BooleanField(default=False)
    reason = models.CharField(max_length=100, blank=True)
    attempted_at = models.DateTimeField(auto_now_add=True)


class RoundTripResolution(models.Model):
    OUTCOMES = [(value, value) for value in ("resume", "cancelled")]
    order = models.ForeignKey(RoundTripOrder, on_delete=models.PROTECT, related_name="resolutions")
    outcome = models.CharField(max_length=12, choices=OUTCOMES)
    reason = models.TextField()
    actual_collected = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    actual_returned = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    reported_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    reported_currency = models.CharField(max_length=3, blank=True)
    item_returned_to_sender = models.BooleanField(default=False)
    resolved_by = models.ForeignKey(User, on_delete=models.PROTECT)
    resolved_at = models.DateTimeField(auto_now_add=True)

