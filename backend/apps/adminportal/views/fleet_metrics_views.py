from asyncio.log import logger
from decimal import Decimal

from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status
from django.db import models
from apps.users.permissions import IsStaff
from apps.transporters.shift_service import effective_shift, shift_allows_work, reconcile_driver
from django.shortcuts import get_object_or_404
from django.http import JsonResponse
from django.db.models import OuterRef, Subquery
from apps.intracity.models import PackageStatus,Invoice, Package
from apps.bookkeeping.models import Expense
from apps.vehicles.models import MileageRecord, VehicleAssignment, Vehicle, FuelRecord
import django.utils.timezone as timezone
from logging import getLogger
from drf_spectacular.utils import extend_schema
from rest_framework import serializers

logger = getLogger(__name__)


class FleetMetricsView(APIView):
    permission_classes = [IsAuthenticated, IsStaff] 

    def post(self, request):
        from_date = request.data.get("from_date")
        to_date = request.data.get("to_date")

        from_date = timezone.datetime.strptime(from_date, "%Y-%m-%d").date() if from_date else None
        to_date = timezone.datetime.strptime(to_date, "%Y-%m-%d").date() if to_date else None

        vehicles = Vehicle.objects.filter(created_at__date__lte=to_date)

        number_of_bikes = vehicles.count()
        
        maintenance_costs = Expense.objects.filter(
            actual_date__date__gte=from_date, actual_date__date__lte=to_date,  expense_type__name="Motor Vehicle Maintenance"
            ).aggregate(total=models.Sum('amount'))['total'] or 0

        
        days_used_per_bike = {
            str(vehicle): VehicleAssignment.objects.filter(
                vehicle=vehicle,
                assigned_at__date__gte=from_date,
                assigned_at__date__lte=to_date
            ).count()
         for vehicle in vehicles}

        #get starting odometer_km value of all the vehicle and less from the ending odometer_km value to get distance travelled
        distance_travelled_per_bike = {
            str(vehicle): (
                MileageRecord.objects.filter(
                    vehicle=vehicle,
                    recorded_at__date__gte=from_date,
                    recorded_at__date__lte=to_date
                ).order_by('recorded_at').last().odometer_km -
                MileageRecord.objects.filter(
                    vehicle=vehicle,
                    recorded_at__date__gte=from_date,
                    recorded_at__date__lte=to_date
                ).order_by('recorded_at').first().odometer_km
            ) if MileageRecord.objects.filter(
                vehicle=vehicle,
                recorded_at__date__gte=from_date,
                recorded_at__date__lte=to_date
            ).exists() else 0
            for vehicle in vehicles
        }

        mileage_per_bike = {
            str(vehicle): (
                MileageRecord.objects.filter(
                    vehicle=vehicle,
                    recorded_at__date__gte=from_date,
                    recorded_at__date__lte=to_date
                ).order_by('recorded_at').last().odometer_km
            )if MileageRecord.objects.filter(
                vehicle=vehicle,
                recorded_at__date__gte=from_date,
                recorded_at__date__lte=to_date
            ).exists() else 0
            for vehicle in vehicles
        }

        fuel_per_bike = {
            str(vehicle): (
                FuelRecord.objects.filter(
                    vehicle=vehicle,
                    recorded_at__date__gte=from_date,
                    recorded_at__date__lte=to_date
                ).aggregate(total=models.Sum('quantity_litres'))['total'] or 0
            )
            for vehicle in vehicles
        }

        fuel_cost_per_bike = {
            str(vehicle): (
                FuelRecord.objects.filter(
                    vehicle=vehicle,
                    recorded_at__date__gte=from_date,
                    recorded_at__date__lte=to_date
                ).aggregate(total=models.Sum('expense__amount'))['total'] or 0
            )
            for vehicle in vehicles
        }

        fuel_consumption_per_bike = {
            str(vehicle): (
                fuel_per_bike[str(vehicle)] / distance_travelled_per_bike[str(vehicle)]
                if distance_travelled_per_bike[str(vehicle)] > 0 else 0
            )
            for vehicle in vehicles
        }

        fuel_cost_per_km_per_bike = {
            str(vehicle): (
                fuel_cost_per_bike[str(vehicle)] / distance_travelled_per_bike[str(vehicle)]
                if distance_travelled_per_bike[str(vehicle)] > 0 else 0
            )
            for vehicle in vehicles
        }

        context = {
            "maintenance_costs": maintenance_costs,
            "days_used_per_bike": days_used_per_bike,
            "distance_travelled_per_bike": distance_travelled_per_bike,
            "mileage_per_bike": mileage_per_bike,
            "fuel_per_bike": fuel_per_bike,
            "fuel_consumption_per_bike": fuel_consumption_per_bike,
            "fuel_cost_per_km_per_bike": fuel_cost_per_km_per_bike,
        } 

        logger.warning(number_of_bikes)
        logger.warning("Context: ")
        logger.warning(f"{context}")

        return JsonResponse(context)


