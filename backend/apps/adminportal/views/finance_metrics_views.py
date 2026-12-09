from asyncio.log import logger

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
import django.utils.timezone as timezone
from logging import getLogger
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
logger = getLogger(__name__)


class FinanceMetricSerializer(serializers.Serializer):
    revenue = serializers.DecimalField(max_digits=10, decimal_places=2)
    previous_period_revenue = serializers.DecimalField(max_digits=10, decimal_places=2)
    revenue_growth = serializers.DecimalField(max_digits=10, decimal_places=2)
    average_revenue = serializers.DecimalField(max_digits=10, decimal_places=2)
    variable_expenses = serializers.DecimalField(max_digits=10, decimal_places=2)
    fixed_expenses = serializers.DecimalField(max_digits=10, decimal_places=2)
    contribution = serializers.DecimalField(max_digits=10, decimal_places=2)
    contribution_margin = serializers.DecimalField(max_digits=10, decimal_places=2)
    operating_profit = serializers.DecimalField(max_digits=10, decimal_places=2)

class FinanceMetricsView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    def get(self, request):
        from_date = request.query_params.get("from_date")
        to_date = request.query_params.get("to_date")
        #revenue

#?from_date=2026-09-01&to_date=2026-12-09

        from_date = timezone.datetime.strptime(from_date, "%Y-%m-%d").date() if from_date else None
        to_date = timezone.datetime.strptime(to_date, "%Y-%m-%d").date() if to_date else None

        period_sales = Invoice.objects.filter(
            paid_at__date__gte=from_date,
            paid_at__date__lte=to_date,
            is_paid=True
        )

        revenue = period_sales.aggregate(total_revenue=models.Sum("amount"))["total_revenue"] or 0

        previous_period_start_date = None
        if from_date:
            days = (to_date - from_date).days
            previous_period_start_date = from_date - timezone.timedelta(days=days)
        
        previous_period_revenue = Invoice.objects.filter(
            paid_at__date__gte=previous_period_start_date,
            paid_at__date__lt=from_date,
            is_paid=True
        ).aggregate(total_revenue=models.Sum("amount"))["total_revenue"] or 0

        revenue_growth = 0
        if previous_period_revenue:
            revenue_growth = (revenue - previous_period_revenue) / previous_period_revenue * 100

        average_revenue = 0
        if revenue and period_sales.count() > 0:
            average_revenue = revenue / period_sales.count()

        variable_expenses = Expense.objects.filter(
            expense_type__is_variable=True,
            actual_date__date__gte=from_date,
            actual_date__date__lte=to_date
        ).aggregate(total_expenses=models.Sum("amount"))["total_expenses"] or 0

        fixed_expenses = Expense.objects.filter(
            expense_type__is_variable=False,
            actual_date__date__gte=from_date,
            actual_date__date__lte=to_date
        ).aggregate(total_expenses=models.Sum("amount"))["total_expenses"] or 0

        contribution = revenue - variable_expenses
        contribution_margin = 0
        if revenue:
            contribution_margin = contribution / revenue * 100

        operating_profit = contribution - fixed_expenses

        data = {
            "revenue": revenue,
            "previous_period_revenue": previous_period_revenue,
            "revenue_growth": revenue_growth,
            "average_revenue": average_revenue,
            "variable_expenses": variable_expenses,
            "fixed_expenses": fixed_expenses,
            "contribution": contribution,
            "contribution_margin": contribution_margin,
            "operating_profit": operating_profit
        }
        logger.warning(data)

        serializer = FinanceMetricSerializer(data)
        return Response(serializer.data, status=status.HTTP_200_OK)
