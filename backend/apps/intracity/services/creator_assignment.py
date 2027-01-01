from django.db import transaction

from apps.users.models import Biker

from .package_assignment import is_biker_busy


class CreatorDriverUnavailable(Exception):
    """Raised when a driver cannot take another order at creation time."""


def lock_available_creator_biker(creator):
    """Lock and validate the creator's biker profile before provisioning parties."""
    biker = Biker.objects.select_for_update().filter(user=creator).first()
    if biker is not None and is_biker_busy(biker):
        raise CreatorDriverUnavailable
    return biker
