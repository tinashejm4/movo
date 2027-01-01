from rest_framework.permissions import BasePermission

from apps.users.models import Biker, Staff


class IsBikerOrStaff(BasePermission):
    """Allow active drivers and staff members to create off-app orders."""

    message = "Only drivers and staff members may create orders for customers."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or not user.is_active:
            return False
        return (
            user.is_superuser
            or Staff.objects.filter(user_id=user.id).exists()
            or Biker.objects.filter(user_id=user.id).exists()
        )
