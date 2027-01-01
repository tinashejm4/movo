from django.conf import settings
from django.utils import timezone
from django.db import transaction
import hashlib
import uuid

from django.db.models import Case, IntegerField, OuterRef, Q, Subquery, When
from rest_framework import status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ViewSet
from apps.users.models import Customer, ProfileImage, Suburb
from apps.users.views import request_otp
from apps.notifications.services import queue_package_customer_notification
from ..serializers.package_serializers import (
    CurrentPackageStatusSerializer,
    ErrorResponseSerializer,
    PackageDetailQuerySerializer,
    PackageDetailSerializer,
    PackageImageSerializer,
    PackageImagesResponseSerializer,
    PackageImageUploadSerializer,
    PackageListSerializer,
    PackageCreateSerializer,
    StaffPackageCreateSerializer,
    PackagePriceRequestSerializer,
    PackagePriceResponseSerializer,
    SuburbSearchResponseSerializer,
    PackageListRequestSerializer,
)
from ..models import (
    Package,
    PackageAssignment,
    PackageImage,
    PackageStatus,
    Invoice,
    SuburbSearchLog,
)
from ..services.create_package import (
    PackageCreationError,
    PackageCreationNotFound,
    create_package as create_package_service,
    create_staff_package as create_staff_package_service,
)
from ..services.creator_assignment import CreatorDriverUnavailable
from ..permissions import IsBikerOrStaff
from ..services.package_pricing import (
    PackagePricingError,
    PackagePricingNotFound,
    calculate_package_price,
)
from ..services.package_cancellation import can_cancel_package
from ..services.package_assignment import assign_pending_packages_safely
from ..services.package_expiration import pickup_date, refund_status_for
from ..services.current_package_updates import notify_current_packages_changed
from ..services.package_access import (
    package_confirmation_code_for_user,
    package_initiator_user_id,
    package_is_incoming_for_user,
)
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from apps.users.utils import is_valid_zimbabwean_number

import logging

logger = logging.getLogger(__name__)


class PackageListPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 10


class PackageViewSet(ViewSet):
    ACTIVE_PACKAGE_STATUSES = {"Pending", "Assigned", "In Transit"}

    @extend_schema(
        tags=["intracity/Packages"],
        request={
            "application/json": {
                "type": "object",
                "properties": {"package_id": {"type": "integer"}},
                "required": ["package_id"],
            }
        },
    )
    @transaction.atomic
    def renew_package(self, request):
        package_id = request.data.get("package_id")
        if not str(package_id).isdigit():
            return Response(
                {"error": "package_id is required"}, status=status.HTTP_400_BAD_REQUEST
            )
        package = Package.objects.select_for_update().filter(pk=package_id).first()
        if not package:
            return Response(
                {"error": "Package not found"}, status=status.HTTP_404_NOT_FOUND
            )
        if request.user.id != package_initiator_user_id(package):
            return Response(
                {"error": "Only the original booking initiator can renew this package"},
                status=status.HTTP_403_FORBIDDEN,
            )
        current_status = (
            PackageStatus.objects.filter(package=package)
            .order_by("-updated_at", "-pk")
            .values_list("status", flat=True)
            .first()
        )
        if current_status != "Expired" or package.is_renewed:
            return Response(
                {
                    "error": "Package cannot be renewed",
                    "current_status": current_status,
                },
                status=status.HTTP_409_CONFLICT,
            )
        package.is_renewed = True
        package.renewed_at = timezone.now()
        package.save(update_fields=["is_renewed", "renewed_at"])
        PackageStatus.objects.create(package=package, status="Pending")
        notify_current_packages_changed(package=package, reason="renewed")
        queue_package_customer_notification(
            package=package, event_type="package.renewed"
        )
        transaction.on_commit(assign_pending_packages_safely)
        return Response(
            {
                "package_id": package.id,
                "status": "Pending",
                "is_renewed": True,
                "pickup_date": pickup_date(package).isoformat(),
            },
            status=status.HTTP_200_OK,
        )

    def get_permissions(self):
        if self.action in {
            "create_package",
            "list_packages",
            "package_detail",
        }:
            return [IsAuthenticated()]
        if self.action == "staff_create_package":
            return [IsBikerOrStaff()]
        if self.action in {
            "package_price",
            "search_suburb",
            "current_status",
            "sender_receiver_login",
        }:
            return [AllowAny()]
        return [IsAuthenticated()]

    @extend_schema(
        tags=["intracity/Packages"],
        responses={
            201: OpenApiResponse(description="OTP sent"),
            400: OpenApiResponse(
                ErrorResponseSerializer, description="package_id is required"
            ),
            404: OpenApiResponse(
                ErrorResponseSerializer, description="Package not found"
            ),
        },
    )
    def sender_receiver_login(self, request):
        package_id = request.data.get("package_id")
        last_4_digits = (request.data.get("last_digits") or "").strip()
        if not package_id:
            return Response(
                {"error": "package_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        package = (
            Package.objects.select_related("sender__user", "receiver__user")
            .filter(id=package_id)
            .first()
        )
        if not package:
            return Response(
                {"error": "Package not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        customer = package.receiver if package.is_sender_initiated else package.sender

        if last_4_digits == customer.user.username[-4:]:
            request_otp(customer.user.username)
            return Response(
                {
                    "message": "OTP sent to the registered phone number",
                    "phone_number": customer.user.username,
                },
                status=status.HTTP_201_CREATED,
            )
        else:
            return Response(
                {"error": "Last 4 digits of phone number do not match"},
                status=status.HTTP_400_BAD_REQUEST,
            )

    @extend_schema(
        tags=["intracity/Packages"],
        parameters=[PackageDetailQuerySerializer],
        responses={
            200: CurrentPackageStatusSerializer,
            400: OpenApiResponse(
                ErrorResponseSerializer, description="package_id is required"
            ),
            404: OpenApiResponse(
                ErrorResponseSerializer, description="Package not found"
            ),
        },
    )
    def current_status(self, request):
        package_id = request.query_params.get("package_id")
        package_slug = request.query_params.get("package_slug")
        if not package_id and not package_slug:
            return Response(
                {"error": "package_id or package_slug is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        package_query = Package.objects.select_related(
            "sender__user", "receiver__user", "biker__user", "invoice"
        ).filter(Q(id=package_id) | Q(slug=package_slug))

        if request.user.is_authenticated:
            package_query = package_query.filter(
                Q(sender__user=request.user)
                | Q(receiver__user=request.user)
                | Q(biker__user=request.user)
            )

        package = package_query.first()
        if not package:
            return Response(
                {
                    "error": f"Package not found. Please check the package code and try again."
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        status_records = list(
            PackageStatus.objects.filter(package=package).order_by("updated_at")
        )
        latest_status = status_records[-1] if status_records else None
        current_status = latest_status.status if latest_status else "Pending"
        invoice = getattr(package, "invoice", None)

        status_map = {}
        for status_record in status_records:
            status_map.setdefault(status_record.status, status_record.updated_at)

        delivered_at = package.delivered_at or status_map.get("Delivered")
        collected_at = status_map.get("In Transit")
        cancelled_at = status_map.get("Cancelled")
        expired_at = status_map.get("Expired")

        payload = {
            "package_id": package.id,
            "slug": package.slug,
            "driver_number": (
                self.get_phone_number(package.biker.user) if package.biker else None
            ),
            "status": current_status,
            "status_updated_at": latest_status.updated_at if latest_status else None,
            "is_active": (latest_status.status if latest_status else "Pending")
            in self.ACTIVE_PACKAGE_STATUSES,
            "is_collected": collected_at is not None or delivered_at is not None,
            "collected_at": collected_at,
            "is_cancelled": cancelled_at is not None,
            "cancelled_at": cancelled_at,
            "can_cancel": can_cancel_package(
                invoice=invoice,
                current_status=current_status,
            )
            and (
                current_status != "Expired"
                or request.user.id == package_initiator_user_id(package)
            ),
            "is_renewed": package.is_renewed,
            "can_renew": current_status == "Expired"
            and not package.is_renewed
            and request.user.id == package_initiator_user_id(package),
            "expired_at": expired_at,
            "pickup_date": pickup_date(package),
            "refund_status": refund_status_for(package),
            "is_delivered": delivered_at is not None,
            "delivered_at": delivered_at,
        }
        return Response(payload, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["intracity/Packages"],
        request=None,
        parameters=[
            OpenApiParameter(
                name="search",
                description=(
                    "Search by tracking slug, address, city, package status, or "
                    "sender, receiver, or driver details."
                ),
                required=False,
                type=str,
            ),
            OpenApiParameter(name="page", required=False, type=int),
            OpenApiParameter(name="page_size", required=False, type=int),
        ],
        responses={
            200: PackageListSerializer,
            400: OpenApiResponse(
                ErrorResponseSerializer, description="Incorrect request parameters"
            ),
        },
    )
    def list_packages(self, request):
        latest_status = (
            PackageStatus.objects.filter(package=OuterRef("pk"))
            .order_by("-updated_at")
            .values("status")[:1]
        )

        packages = (
            Package.objects.select_related(
                "sender__user",
                "receiver__user",
                "city",
                "biker__user__contact",
                "invoice",
            )
            .annotate(current_status=Subquery(latest_status))
            .filter(
                Q(sender__user=request.user)
                | Q(receiver__user=request.user)
                | Q(biker__user=request.user)
            )
            .distinct()
            .order_by("-added_at")
        )

        search_query = request.query_params.get("search", "").strip()
        if search_query:
            packages = packages.filter(
                Q(slug__icontains=search_query)
                | Q(pickup_address__icontains=search_query)
                | Q(dropoff_address__icontains=search_query)
                | Q(city__name__icontains=search_query)
                | Q(current_status__icontains=search_query)
                | Q(sender__user__first_name__icontains=search_query)
                | Q(sender__user__last_name__icontains=search_query)
                | Q(sender__user__username__icontains=search_query)
                | Q(receiver__user__first_name__icontains=search_query)
                | Q(receiver__user__last_name__icontains=search_query)
                | Q(receiver__user__username__icontains=search_query)
                | Q(biker__user__first_name__icontains=search_query)
                | Q(biker__user__last_name__icontains=search_query)
                | Q(biker__user__username__icontains=search_query)
            )

        paginator = PackageListPagination()
        page = paginator.paginate_queryset(packages, request, view=self)

        page_packages = list(page)
        package_ids = [package.id for package in page_packages]
        status_records_by_package_id = {}
        for status_record in PackageStatus.objects.filter(
            package_id__in=package_ids
        ).order_by("updated_at"):
            status_records_by_package_id.setdefault(
                status_record.package_id, []
            ).append(status_record)

        response_data = [
            self.build_package_list_payload(
                package=package,
                requester_user_id=request.user.id,
                status_records=status_records_by_package_id.get(package.id, []),
            )
            for package in page_packages
        ]

        return paginator.get_paginated_response(response_data)

    @extend_schema(
        tags=["intracity/Packages"],
        parameters=[PackageDetailQuerySerializer],
        responses={
            200: PackageDetailSerializer,
            400: OpenApiResponse(
                ErrorResponseSerializer, description="Incorrect request parameters"
            ),
        },
    )
    def package_detail(self, request):
        package_id = request.query_params.get("package_id")
        if not package_id:
            return Response(
                {"error": "package_id is required"}, status=status.HTTP_400_BAD_REQUEST
            )

        package = (
            Package.objects.select_related(
                "sender__user", "receiver__user", "biker__user"
            )
            .filter(id=package_id)
            .first()
        )
        if not package:
            return Response(
                {"error": f"Package not found for id {package_id}"},
                status=status.HTTP_404_NOT_FOUND,
            )

        if request.user.id not in {
            package.sender.user_id,
            package.receiver.user_id,
        }:
            return Response(
                {"error": "You do not have access to this package"},
                status=status.HTTP_403_FORBIDDEN,
            )

        invoice = Invoice.objects.filter(package=package).first()
        status_records = list(
            PackageStatus.objects.filter(package=package).order_by("updated_at")
        )

        return Response(
            self.build_package_payload(
                package,
                requester_user_id=request.user.id,
                invoice=invoice,
                status_records=status_records,
            ),
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=["intracity/Packages"],
        request=PackageCreateSerializer,
        responses={
            200: PackageDetailSerializer,
            400: OpenApiResponse(
                ErrorResponseSerializer, description="Incorrect request parameters"
            ),
        },
    )
    def create_package(self, request):
        if not request.user.is_authenticated:
            return Response(
                {"error": "Authentication credentials were not provided."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        serializer = PackageCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        data = serializer.validated_data
        counterpart_phone = data.get("phone")
        counterpart_name = data.get("name")
        pickup_address = data.get("pickup_location")
        dropoff_address = data.get("dropoff_location")

        required_fields = {
            "phone": counterpart_phone,
            "name": counterpart_name,
            "pickup_location": pickup_address,
            "dropoff_location": dropoff_address,
        }
        missing_fields = [
            field for field, value in required_fields.items() if not value
        ]
        if missing_fields:
            return Response(
                {"error": f"Missing required fields: {', '.join(missing_fields)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not is_valid_zimbabwean_number(counterpart_phone):
            return Response(
                {"error": f"Phone number format is incorrect: {counterpart_phone}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            package, invoice = create_package_service(user=request.user, data=data)
        except PackageCreationNotFound as exc:
            return Response(
                {"error": str(exc)},
                status=status.HTTP_404_NOT_FOUND,
            )
        except PackageCreationError as exc:
            return Response(
                {"error": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Automatic dispatch runs after the package-creation transaction commits.
        # It updates a different Package instance, so reload before serializing the
        # create response or its driver fields remain stale even after assignment.
        package = Package.objects.select_related(
            "sender__user", "receiver__user", "city", "biker__user"
        ).get(pk=package.pk)

        status_records = list(
            PackageStatus.objects.filter(package=package).order_by("updated_at")
        )

        return Response(
            self.build_package_payload(
                package,
                requester_user_id=request.user.id,
                invoice=invoice,
                status_records=status_records,
            ),
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(
        tags=["intracity/Packages"],
        request=StaffPackageCreateSerializer,
        responses={201: PackageDetailSerializer},
    )
    def staff_create_package(self, request):
        serializer = StaffPackageCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            package, invoice = create_staff_package_service(
                creator=request.user, data=serializer.validated_data
            )
        except PackageCreationNotFound as exc:
            return Response({"error": str(exc)}, status=status.HTTP_404_NOT_FOUND)
        except CreatorDriverUnavailable:
            return Response(
                {"error": "Driver is currently unavailable. Ask staff to create this order for normal dispatch."},
                status=status.HTTP_409_CONFLICT,
            )
        except PackageCreationError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        package = Package.objects.select_related(
            "sender__user", "receiver__user", "city", "biker__user"
        ).get(pk=package.pk)
        status_records = list(
            PackageStatus.objects.filter(package=package).order_by("updated_at")
        )
        return Response(
            self.build_package_payload(
                package,
                requester_user_id=package.sender.user_id,
                invoice=invoice,
                status_records=status_records,
            ),
            status=status.HTTP_201_CREATED,
        )

    def build_package_list_payload(
        self, package, requester_user_id, status_records=None
    ):
        if status_records is None:
            status_records = list(
                PackageStatus.objects.filter(package=package).order_by("updated_at")
            )

        status_map = {}
        for status_record in status_records:
            status_map.setdefault(status_record.status, status_record.updated_at)

        delivered_at = package.delivered_at or status_map.get("Delivered")
        collected_at = status_map.get("In Transit")
        cancelled_at = status_map.get("Cancelled")
        expired_at = status_map.get("Expired")
        assigned_at = status_map.get("Assigned")
        latest_status = status_records[-1] if status_records else None
        current_status = latest_status.status if latest_status else "Pending"
        invoice = getattr(package, "invoice", None)

        serializer = PackageListRequestSerializer(
            {
                "package_id": package.id,
                "initiator_id": package_initiator_user_id(package),
                "confirmation_code": package_confirmation_code_for_user(
                    package,
                    requester_user_id,
                    current_status=current_status,
                ),
                "pickup_address": package.pickup_address,
                "dropoff_address": package.dropoff_address,
                "slug": package.slug,
                "is_incoming": package_is_incoming_for_user(package, requester_user_id),
                "package_created_at": package.added_at,
                "status": {
                    "driver_number": (
                        self.get_phone_number(package.biker.user)
                        if package.biker
                        else None
                    ),
                    "status": current_status,
                    "status_updated_at": (
                        latest_status.updated_at if latest_status else None
                    ),
                    "is_active": current_status in self.ACTIVE_PACKAGE_STATUSES,
                    "assigned_at": assigned_at,
                    "is_collected": collected_at is not None
                    or delivered_at is not None,
                    "collected_at": collected_at,
                    "is_cancelled": cancelled_at is not None,
                    "cancelled_at": cancelled_at,
                    "can_cancel": can_cancel_package(
                        invoice=invoice,
                        current_status=current_status,
                    )
                    and (
                        current_status != "Expired"
                        or requester_user_id == package_initiator_user_id(package)
                    ),
                    "is_renewed": package.is_renewed,
                    "can_renew": current_status == "Expired"
                    and not package.is_renewed
                    and requester_user_id == package_initiator_user_id(package),
                    "expired_at": expired_at,
                    "pickup_date": pickup_date(package),
                    "refund_status": refund_status_for(package),
                    "is_delivered": delivered_at is not None,
                    "delivered_at": delivered_at,
                },
            }
        )
        return serializer.data

    def build_package_payload(
        self, package, requester_user_id, invoice=None, status_records=None
    ):
        if status_records is None:
            status_records = list(
                PackageStatus.objects.filter(package=package).order_by("updated_at")
            )

        status_map = {}
        for status_record in status_records:
            status_map.setdefault(status_record.status, status_record.updated_at)

        delivered_at = package.delivered_at or status_map.get("Delivered")
        collected_at = status_map.get("In Transit")
        cancelled_at = status_map.get("Cancelled")
        expired_at = status_map.get("Expired")
        current_status = status_records[-1].status if status_records else "Pending"
        cancellation_status = next(
            (
                status_record
                for status_record in reversed(status_records)
                if status_record.status == "Cancelled"
            ),
            None,
        )
        cancellation_reason = (
            cancellation_status.comments if cancellation_status else None
        )
        driver_profile_picture = None
        if package.biker:
            profile_image = ProfileImage.objects.filter(user=package.biker.user).first()
            if profile_image and profile_image.profile_image:
                driver_profile_picture = profile_image.profile_image.url

        receiver_id = package.receiver.id
        sender_id = package.sender.id
        initiator_id = (
            package.sender.id if package.is_sender_initiated else package.receiver.id
        )

        serializer = PackageDetailSerializer(
            {
                "package_id": package.id,
                "slug": package.slug,
                "initiator_id": initiator_id,
                "receiver_id": receiver_id,
                "receiver_name": f"{package.receiver.user.first_name} {package.receiver.user.last_name}".strip(),
                "sender_id": sender_id,
                "sender_name": f"{package.sender.user.first_name} {package.sender.user.last_name}".strip(),
                "sender_phone": self.get_phone_number(package.sender.user),
                "receiver_phone": self.get_phone_number(package.receiver.user),
                "pickup_address": package.pickup_address,
                "pickup_area": package.pickup_area_id,
                "dropoff_address": package.dropoff_address,
                "dropoff_area": package.dropoff_area_id,
                "city": package.city.name,
                "is_fast_delivery": package.is_fast_delivery,
                "driver_name": (
                    f"{package.biker.user.first_name} {package.biker.user.last_name}".strip()
                    if package.biker
                    else None
                ),
                "driver_number": (
                    self.get_phone_number(package.biker.user) if package.biker else None
                ),
                "driver_profile_picture": driver_profile_picture,
                "confirmation_code": package_confirmation_code_for_user(
                    package,
                    requester_user_id,
                    current_status=current_status,
                ),
                "comments": package.comments,
                "is_sender_initiated": package.is_sender_initiated,
                "package_created_at": package.added_at,
                "driver_id": package.biker.id if package.biker else None,
                "driver_assigned_at": package.assigned_at,
                "invoice_id": invoice.id if invoice else None,
                "is_collected": collected_at is not None or delivered_at is not None,
                "collected_at": collected_at,
                "is_cancelled": cancelled_at is not None,
                "cancelled_at": cancelled_at,
                "cancellation_reason": cancellation_reason,
                "can_cancel": can_cancel_package(
                    invoice=invoice,
                    current_status=current_status,
                )
                and (
                    current_status != "Expired"
                    or requester_user_id == package_initiator_user_id(package)
                ),
                "is_renewed": package.is_renewed,
                "can_renew": current_status == "Expired"
                and not package.is_renewed
                and requester_user_id == package_initiator_user_id(package),
                "expired_at": expired_at,
                "pickup_date": pickup_date(package),
                "refund_status": refund_status_for(package),
                "is_delivered": delivered_at is not None,
                "delivered_at": delivered_at,
                "invoice_amount": invoice.amount if invoice else None,
                "invoice_amount_zig": invoice.amount_in_zig() if invoice else None,
            }
        )
        return serializer.data

    def get_phone_number(self, user):
        contact = getattr(user, "contact", None)
        if contact and contact.phone_number:
            return contact.phone_number
        return ""

    @extend_schema(
        tags=["intracity/Packages"],
        request=PackagePriceRequestSerializer,
        responses={
            200: PackagePriceResponseSerializer,
            400: OpenApiResponse(
                ErrorResponseSerializer, description="Incorrect request parameters"
            ),
        },
    )
    def package_price(self, request):
        serializer = PackagePriceRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=False)
        data = serializer.initial_data

        from_suburb_id = data.get("from_suburb_id")
        to_suburb_id = data.get("to_suburb_id")

        is_fast_delivery_raw = data.get("is_fast_delivery", False)
        city_id = data.get("city_id")

        logger.warning(
            f"Calculating package price with from_suburb_id={from_suburb_id}, "
            f"to_suburb_id={to_suburb_id}, city_id={city_id}, "
            f"is_fast_delivery={is_fast_delivery_raw}"
        )

        price_result = calculate_package_price(
            from_suburb_id=from_suburb_id,
            to_suburb_id=to_suburb_id,
            city_id=city_id,
            is_fast_delivery=is_fast_delivery_raw,
        )

        try:
            price_result = calculate_package_price(
                from_suburb_id=from_suburb_id,
                to_suburb_id=to_suburb_id,
                city_id=city_id,
                is_fast_delivery=is_fast_delivery_raw,
            )
        except PackagePricingNotFound as exc:
            return Response(
                {"error": str(exc)},
                status=status.HTTP_404_NOT_FOUND,
            )
        except PackagePricingError as exc:
            return Response(
                {"error": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = PackagePriceResponseSerializer(price_result)
        return Response(
            serializer.data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=["intracity/Packages"],
        request=None,
        parameters=[
            OpenApiParameter(
                name="search",
                description=(
                    "Search by tracking slug, address, city, package status, or "
                    "sender, receiver, or driver details."
                ),
                required=False,
                type=str,
            ),
            OpenApiParameter(name="page", required=False, type=int),
            OpenApiParameter(name="page_size", required=False, type=int),
        ],
        responses={
            200: SuburbSearchResponseSerializer,
            400: OpenApiResponse(
                ErrorResponseSerializer, description="Incorrect request parameters"
            ),
        },
    )
    @extend_schema(
        tags=["intracity/Packages"],
        parameters=[
            OpenApiParameter(
                name="query",
                description=("Search by suburb name."),
                required=False,
                type=str,
            ),
            OpenApiParameter(name="city_id", required=True, type=int),
            OpenApiParameter(name="page", required=False, type=int),
            OpenApiParameter(name="page_size", required=False, type=int),
        ],
        responses={
            200: SuburbSearchResponseSerializer,
            400: OpenApiResponse(
                ErrorResponseSerializer, description="Incorrect request parameters"
            ),
            403: OpenApiResponse(
                ErrorResponseSerializer,
                description="User cannot get this suburb",
            ),
        },
    )
    def search_suburb(self, request):
        query = request.query_params.get("query", "").strip()
        city_id = request.query_params.get("city_id") or request.query_params.get(
            "city"
        )
        if not query:
            return Response(
                {"error": "query is required"}, status=status.HTTP_400_BAD_REQUEST
            )
        normalized_query = query.lower()

        suburbs_qs = Suburb.objects.filter(
            Q(name__icontains=query) | Q(aliases__alias__icontains=query),
            is_active=True,
        )
        if city_id:
            suburbs_qs = suburbs_qs.filter(city__id=city_id)

        suburbs = []
        for suburb in suburbs_qs.order_by("name").distinct():
            name = suburb.name
            if normalized_query not in name.lower():
                matched_alias = (
                    suburb.aliases.filter(alias__icontains=query)
                    .order_by("alias")
                    .values_list("alias", flat=True)
                    .first()
                )
                if matched_alias:
                    name = f"{matched_alias} - {name}"
            suburbs.append({"id": suburb.id, "name": name})

        if len(query) > 2:
            SuburbSearchLog.objects.create(
                query=query,
                normalized_query=normalized_query,
                result_count=len(suburbs),
                had_results=bool(suburbs),
                user=request.user if request.user.is_authenticated else None,
            )

        return Response({"suburbs": suburbs}, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["intracity/Packages"],
        request=None,
        parameters=[
            OpenApiParameter(
                name="search",
                description=(
                    "Returns the current packages placed today for the authenticated user, "
                ),
                required=False,
                type=str,
            ),
        ],
        responses={
            200: PackageListSerializer,
            400: OpenApiResponse(
                ErrorResponseSerializer, description="Incorrect request parameters"
            ),
        },
    )
    def current_packages(self, request):
        user = request.user
        if not user.is_authenticated:
            return Response(
                {"error": "Authentication required"},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        customer = Customer.objects.filter(user=user).first()
        if not customer:
            return Response(
                {"error": "Customer profile not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        latest_status = (
            PackageStatus.objects.filter(package=OuterRef("pk"))
            .order_by("-updated_at", "-pk")
            .values("status")[:1]
        )
        current_packages = (
            Package.objects.select_related(
                "sender__user",
                "receiver__user",
                "biker__user__contact",
                "invoice",
            )
            .filter(
                Q(sender=customer) | Q(receiver=customer),
            )
            .annotate(current_status=Subquery(latest_status))
            .filter(
                Q(is_renewed=False, added_at__date=timezone.localdate())
                | Q(is_renewed=True, renewed_at__date=timezone.localdate())
                | Q(current_status="In Transit")
            )
            .filter(current_status__in=["Pending", "Assigned", "In Transit"])
            .annotate(
                current_package_priority=Case(
                    When(current_status="In Transit", then=0),
                    When(current_status="Assigned", then=1),
                    When(current_status="Pending", then=2),
                    default=3,
                    output_field=IntegerField(),
                )
            )
            .order_by("current_package_priority", "-added_at", "-pk")
        )

        page_packages = list(current_packages)
        package_ids = [package.id for package in page_packages]
        status_records_by_package_id = {}
        for status_record in PackageStatus.objects.filter(
            package_id__in=package_ids
        ).order_by("updated_at"):
            status_records_by_package_id.setdefault(
                status_record.package_id, []
            ).append(status_record)

        response_data = [
            self.build_package_list_payload(
                package=package,
                requester_user_id=request.user.id,
                status_records=status_records_by_package_id.get(package.id, []),
            )
            for package in current_packages
        ]

        return Response({"packages": response_data}, status=status.HTTP_200_OK)

    def _image_package_for_user(self, request, package_id):
        package = (
            Package.objects.select_related("sender", "receiver", "biker")
            .filter(id=package_id)
            .first()
        )
        if not package:
            return Response(
                {"error": "Package not found"}, status=status.HTTP_404_NOT_FOUND
            )

        if not request.user.is_staff and request.user.id not in {
            package.sender.user_id,
            package.receiver.user_id,
            package.biker.user_id if package.biker else None,
        }:
            return Response(
                {"error": "You do not have access to this package"},
                status=status.HTTP_403_FORBIDDEN,
            )
        return package

    @extend_schema(
        tags=["intracity/Packages"],
        responses={
            200: PackageImagesResponseSerializer,
            403: ErrorResponseSerializer,
            404: ErrorResponseSerializer,
        },
        description="List the original images uploaded for this package.",
    )
    def get_package_images(self, request, package_id):
        package = self._image_package_for_user(request, package_id)
        if isinstance(package, Response):
            return package

        images = PackageImage.objects.filter(package=package).order_by(
            "uploaded_at", "id"
        )
        serializer = PackageImageSerializer(images, many=True)
        return Response({"images": serializer.data}, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["intracity/Packages"],
        request={"multipart/form-data": PackageImageUploadSerializer},
        responses={
            200: PackageImageSerializer,
            201: PackageImageSerializer,
            400: ErrorResponseSerializer,
            403: ErrorResponseSerializer,
            404: ErrorResponseSerializer,
            409: ErrorResponseSerializer,
        },
        description=(
            "Upload an image without changing its bytes. For a driver proof-of-delivery "
            "upload, send upload_id, stage and assignment_id together. Reusing the same "
            "upload_id and bytes returns the existing image (200); conflicting reuse returns 409."
        ),
    )
    def post_package_image(self, request, package_id):
        upload = request.FILES.get("image")
        upload_id = request.data.get("upload_id")
        stage = request.data.get("stage")
        assignment_id = request.data.get("assignment_id")
        pod_upload = any(
            value is not None for value in (upload_id, stage, assignment_id)
        )

        if not pod_upload:
            package = self._image_package_for_user(request, package_id)
            if isinstance(package, Response):
                return package
            serializer = PackageImageSerializer(data={"image": upload})
            serializer.is_valid(raise_exception=True)
            serializer.save(package=package, uploaded_by=request.user)
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        if not upload_id or stage not in {"pickup", "dropoff"} or not assignment_id:
            return Response(
                {"error": "upload_id, stage and assignment_id are required"}, status=400
            )
        try:
            upload_id = uuid.UUID(str(upload_id))
            assignment_id = uuid.UUID(str(assignment_id))
        except ValueError:
            return Response({"error": "Invalid upload_id or assignment_id"}, status=400)
        if not upload:
            return Response({"error": "image is required"}, status=400)

        digest = hashlib.sha256()
        for chunk in upload.chunks():
            digest.update(chunk)
        upload.seek(0)
        checksum = digest.hexdigest()

        with transaction.atomic():
            assignment = (
                PackageAssignment.objects.select_for_update()
                .filter(
                    pk=assignment_id, package_id=package_id, biker__user=request.user
                )
                .first()
            )
            if not assignment:
                return Response({"error": "Assignment not found"}, status=403)
            existing = PackageImage.objects.filter(upload_id=upload_id).first()
            if existing:
                if (
                    existing.package_id != package_id
                    or existing.assignment_id != assignment_id
                    or existing.uploaded_by_id != request.user.id
                    or existing.stage != stage
                    or existing.upload_sha256 != checksum
                ):
                    return Response(
                        {"error": "upload_id was reused with different data"},
                        status=409,
                    )
                return Response(PackageImageSerializer(existing).data, status=200)

            serializer = PackageImageSerializer(data={"image": upload})
            serializer.is_valid(raise_exception=True)
            serializer.save(
                package_id=package_id,
                assignment=assignment,
                uploaded_by=request.user,
                upload_id=upload_id,
                upload_sha256=checksum,
                stage=stage,
            )
            return Response(serializer.data, status=status.HTTP_201_CREATED)

    # test only
    # Cancels all pending and in transit and expired packages for all users - for testing purposes only
    @transaction.atomic
    def cancel_all_packages(self, request):

        latest_status = (
            PackageStatus.objects.filter(package=OuterRef("pk"))
            .order_by("-updated_at", "-pk")
            .values("status")[:1]
        )
        packages = list(
            Package.objects.select_for_update(of=("self",))
            .annotate(current_status=Subquery(latest_status))
            .filter(current_status__in=["Pending", "In Transit", "Expired"])
        )

        for package in packages:
            PackageStatus.objects.create(
                package=package,
                status="Cancelled",
                comments="Cancelled by test endpoint",
            )
            notify_current_packages_changed(package=package, reason="cancelled")

        return Response(
            {
                "message": "All pending, in transit and expired packages cancelled",
                "cancelled_count": len(packages),
            },
            status=status.HTTP_200_OK,
        )

