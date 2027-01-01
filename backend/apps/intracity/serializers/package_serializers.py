from decimal import Decimal

from rest_framework import serializers

from ..models import PackageImage


class ErrorResponseSerializer(serializers.Serializer):
    error = serializers.CharField()


class PackageDetailRequestSerializer(serializers.Serializer):
    package_id = serializers.IntegerField()
    slug = serializers.CharField()
    initiator_id = serializers.IntegerField()
    sender_id = serializers.IntegerField()
    sender_name = serializers.CharField(allow_blank=True)
    sender_phone = serializers.CharField(allow_blank=True, required=False)
    receiver_id = serializers.IntegerField()
    receiver_name = serializers.CharField(allow_blank=True)
    receiver_phone = serializers.CharField(allow_blank=True, required=False)
    pickup_area = serializers.IntegerField(allow_null=True, required=False)
    pickup_address = serializers.CharField()
    dropoff_area = serializers.IntegerField(allow_null=True, required=False)
    dropoff_address = serializers.CharField()
    city = serializers.CharField()
    confirmation_code = serializers.CharField()
    comments = serializers.CharField(allow_null=True, allow_blank=True)
    is_fast_delivery = serializers.BooleanField()
    is_sender_initiated = serializers.BooleanField()
    package_created_at = serializers.DateTimeField()
    driver_id = serializers.IntegerField(allow_null=True, required=False)
    driver_name = serializers.CharField(allow_null=True, allow_blank=True)
    driver_number = serializers.CharField(allow_null=True, allow_blank=True)
    driver_profile_picture = serializers.CharField(
        allow_null=True, allow_blank=True, required=False
    )
    driver_assigned_at = serializers.DateTimeField(allow_null=True)
    invoice_id = serializers.IntegerField(allow_null=True, required=False)
    invoice_amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, allow_null=True
    )
    invoice_amount_zig = serializers.DecimalField(
        max_digits=20, decimal_places=2, allow_null=True
    )
    is_collected = serializers.BooleanField()
    collected_at = serializers.DateTimeField(allow_null=True)
    is_cancelled = serializers.BooleanField()
    cancelled_at = serializers.DateTimeField(allow_null=True)
    cancellation_reason = serializers.CharField(allow_null=True, allow_blank=True)
    can_cancel = serializers.BooleanField()
    is_renewed = serializers.BooleanField()
    can_renew = serializers.BooleanField()
    expired_at = serializers.DateTimeField(allow_null=True)
    pickup_date = serializers.DateField()
    refund_status = serializers.CharField(allow_null=True)
    is_delivered = serializers.BooleanField()
    delivered_at = serializers.DateTimeField(allow_null=True)


class PackageListStatusSerializer(serializers.Serializer):
    driver_number = serializers.CharField(allow_null=True, allow_blank=True)
    status = serializers.CharField()
    status_updated_at = serializers.DateTimeField(allow_null=True)
    is_active = serializers.BooleanField()
    assigned_at = serializers.DateTimeField(allow_null=True)
    is_collected = serializers.BooleanField()
    collected_at = serializers.DateTimeField(allow_null=True)
    is_cancelled = serializers.BooleanField()
    cancelled_at = serializers.DateTimeField(allow_null=True)
    can_cancel = serializers.BooleanField()
    is_renewed = serializers.BooleanField()
    can_renew = serializers.BooleanField()
    expired_at = serializers.DateTimeField(allow_null=True)
    pickup_date = serializers.DateField()
    refund_status = serializers.CharField(allow_null=True)
    is_delivered = serializers.BooleanField()
    delivered_at = serializers.DateTimeField(allow_null=True)


class PackageListRequestSerializer(serializers.Serializer):
    package_id = serializers.IntegerField()
    initiator_id = serializers.IntegerField()
    confirmation_code = serializers.CharField(allow_null=True)
    pickup_address = serializers.CharField()
    dropoff_address = serializers.CharField()
    slug = serializers.CharField()
    is_incoming = serializers.BooleanField(allow_null=True)
    package_created_at = serializers.DateTimeField()
    status = PackageListStatusSerializer()


PackageRequestSerializer = PackageDetailRequestSerializer
PackageDetailSerializer = PackageDetailRequestSerializer


class PackageListSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    results = PackageListRequestSerializer(many=True)


class PackageDetailQuerySerializer(serializers.Serializer):
    package_id = serializers.IntegerField(required=False)
    package_slug = serializers.CharField(required=False)


class CurrentPackageStatusSerializer(serializers.Serializer):
    package_id = serializers.IntegerField()
    slug = serializers.CharField()
    driver_number = serializers.CharField(allow_null=True, allow_blank=True)
    status = serializers.CharField()
    status_updated_at = serializers.DateTimeField(allow_null=True)
    is_active = serializers.BooleanField()
    is_collected = serializers.BooleanField()
    collected_at = serializers.DateTimeField(allow_null=True)
    is_cancelled = serializers.BooleanField()
    cancelled_at = serializers.DateTimeField(allow_null=True)
    can_cancel = serializers.BooleanField()
    is_renewed = serializers.BooleanField()
    can_renew = serializers.BooleanField()
    expired_at = serializers.DateTimeField(allow_null=True)
    pickup_date = serializers.DateField()
    refund_status = serializers.CharField(allow_null=True)
    is_delivered = serializers.BooleanField()
    delivered_at = serializers.DateTimeField(allow_null=True)


class PackageCreateSerializer(serializers.Serializer):
    phone = serializers.CharField(required=False)
    name = serializers.CharField(required=False)
    pickup_location = serializers.CharField(required=False)
    dropoff_location = serializers.CharField(required=False)
    pickup_area_id = serializers.IntegerField(required=True)
    dropoff_area_id = serializers.IntegerField(required=True)
    comments = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True
    )
    is_fast_delivery = serializers.BooleanField(required=False, default=False)
    is_pay_forward = serializers.BooleanField(required=False, default=False)
    is_sender_initiated = serializers.BooleanField(required=False, default=True)


class StaffCustomerContactSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False, allow_blank=True, allow_null=True)
    phone = serializers.CharField(max_length=30)

    def validate_phone(self, value):
        from apps.users.utils import is_valid_zimbabwean_number

        if not is_valid_zimbabwean_number(value):
            raise serializers.ValidationError("Enter a valid Zimbabwean phone number.")
        return value


class StaffPackageCreateSerializer(serializers.Serializer):
    sender = StaffCustomerContactSerializer()
    recipient = StaffCustomerContactSerializer()
    pickup_location = serializers.CharField(max_length=255, allow_null=True)
    dropoff_location = serializers.CharField(max_length=255, allow_null=True)
    pickup_area_id = serializers.IntegerField(min_value=1)
    dropoff_area_id = serializers.IntegerField(min_value=1)
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.01")
    )
    comments = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    is_fast_delivery = serializers.BooleanField(required=False, default=False)
    is_pay_forward = serializers.BooleanField(required=False, default=False)


class PackagePriceRequestSerializer(serializers.Serializer):
    city_id = serializers.IntegerField(required=True)
    from_suburb_id = serializers.IntegerField()
    to_suburb_id = serializers.IntegerField()
    is_fast_delivery = serializers.BooleanField(required=False, default=False)


class PackagePriceResponseSerializer(serializers.Serializer):
    city_id = serializers.IntegerField()
    distance_km = serializers.FloatField()
    is_fast_delivery = serializers.BooleanField()
    amount = serializers.DecimalField(max_digits=10, decimal_places=2)


class SuburbSearchQuerySerializer(serializers.Serializer):
    query = serializers.CharField(required=True)
    city_id = serializers.IntegerField(required=False)


class SuburbSearchItemSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()


class SuburbSearchResponseSerializer(serializers.Serializer):
    suburbs = SuburbSearchItemSerializer(many=True)


class PackageImageUploadSerializer(serializers.Serializer):
    image = serializers.ImageField()
    upload_id = serializers.UUIDField(required=False)
    stage = serializers.ChoiceField(choices=("pickup", "dropoff"), required=False)
    assignment_id = serializers.UUIDField(required=False)


class PackageImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = PackageImage
        fields = ("id", "package", "image", "uploaded_at", "upload_id", "stage")
        read_only_fields = ("id", "package", "uploaded_at", "upload_id", "stage")


class PackageImagesResponseSerializer(serializers.Serializer):
    images = PackageImageSerializer(many=True)
