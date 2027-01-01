import secrets

from django.db import transaction

from apps.bookkeeping.models import ExchangeRate
from apps.users.models import City, Customer, Suburb

from ..models import Invoice, Package, PackageStatus
from .customer_provisioning import resolve_or_create_customer
from .creator_assignment import lock_available_creator_biker
from .current_package_updates import notify_current_packages_changed
from .package_assignment import assign_pending_packages_safely
from .package_notifications import notify_management_sms, send_package_booking_sms


class PackageCreationError(Exception):
    pass


class PackageCreationNotFound(PackageCreationError):
    pass


@transaction.atomic
def create_package(*, user, data):
    counterpart_phone = data.get("phone")
    counterpart_name = data.get("name")
    is_sender_initiated = bool(data.get("is_sender_initiated", True))

    counterpart = resolve_or_create_customer(
        counterpart_phone,
        counterpart_name,
    )
    if is_sender_initiated:
        sender = Customer.objects.get(user=user)
        receiver = counterpart
    else:
        sender = counterpart
        receiver = Customer.objects.get(user=user)

    #prevent deactivated users from receiving packages
    if not sender.user.is_active or not receiver.user.is_active:
        raise PackageCreationError("Sender or receiver has been deactivated")

    return create_package_for_customers(
        sender=sender,
        receiver=receiver,
        data=data,
        notification_phone=counterpart_phone,
        is_sender_initiated=is_sender_initiated,
    )


@transaction.atomic
def create_staff_package(*, creator, data):
    assigned_biker = lock_available_creator_biker(creator)
    sender_data = data["sender"]
    receiver_data = data["recipient"]
    sender = resolve_or_create_customer(sender_data["phone"], sender_data.get("name"))
    receiver = resolve_or_create_customer(receiver_data["phone"], receiver_data.get("name"))
    if not sender.user.is_active or not receiver.user.is_active:
        raise PackageCreationError("Sender or receiver has been deactivated")
    return create_package_for_customers(
        sender=sender,
        receiver=receiver,
        data=data,
        notification_phone=receiver_data["phone"],
        created_by=creator,
        assigned_biker=assigned_biker,
    )


@transaction.atomic
def create_package_for_customers(
    *, sender, receiver, data, notification_phone, is_sender_initiated=True,
    created_by=None, assigned_biker=None,
):
    city = City.objects.first()
    try:
        pickup_area = Suburb.objects.get(id=data["pickup_area_id"])
        dropoff_area = Suburb.objects.get(id=data["dropoff_area_id"])
    except Suburb.DoesNotExist as exc:
        raise PackageCreationNotFound("suburb not found") from exc

    package = Package.objects.create(
        sender=sender,
        receiver=receiver,
        is_sender_initiated=is_sender_initiated,
        city=city,
        is_fast_delivery=bool(data.get("is_fast_delivery", False)),
        pickup_area=pickup_area,
        pickup_address=data.get("pickup_location") or "",
        dropoff_area=dropoff_area,
        dropoff_address=data.get("dropoff_location") or "",
        receiver_code=_generate_collection_code(),
        sender_code=_generate_collection_code(),
        comments=data.get("comments"),
        created_by=created_by,
    )
    PackageStatus.objects.create(package=package, status="Pending")
    invoice = Invoice.objects.create(
        package=package,
        amount=data.get("amount"),
        is_pay_forward=bool(data.get("is_pay_forward", False)),
        is_paid=False,
        exchange_rate=ExchangeRate.objects.last(),
    )

    transaction.on_commit(
        lambda: send_package_booking_sms(
            notification_phone,
            package,
            invoice,
        )
    )
    transaction.on_commit(lambda: notify_management_sms(package,invoice))
    notify_current_packages_changed(package=package, reason="created")
    if assigned_biker is not None:
        from .package_assignment import assign_package_to_biker
        assign_package_to_biker(package, assigned_biker)
    transaction.on_commit(assign_pending_packages_safely)
    return package, invoice


def _generate_collection_code():
    while True:
        code = f"{secrets.randbelow(1_000_000):06d}"
        if not Package.objects.filter(receiver_code=code).exists():
            return code
