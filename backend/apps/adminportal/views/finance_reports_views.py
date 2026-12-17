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
from apps.bookkeeping.models import Expense, VAT, CapitalExpense, Account
import django.utils.timezone as timezone
from logging import getLogger
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
logger = getLogger(__name__)

class ExpenseReportView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    def post(self, request):
        from_date = request.data.get("from_date")
        to_date = request.data.get("to_date")

        if not from_date or not to_date:
            return Response({"error": "Both from_date and to_date are required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            from_date = timezone.datetime.strptime(from_date, "%Y-%m-%d").date()
            to_date = timezone.datetime.strptime(to_date, "%Y-%m-%d").date()
        except ValueError:
            return Response({"error": "Dates must be in YYYY-MM-DD format."}, status=status.HTTP_400_BAD_REQUEST)
        #i need you to output the list of expenses and the details
        expenses = Expense.objects.filter(actual_date__date__range=[from_date, to_date])
        total_expense = expenses.aggregate(total=models.Sum("amount"))["total"] or 0

        context = {
            "from_date": from_date,
            "to_date": to_date,
            "total_expense": total_expense,
            "expenses": [{
                "id": expense.id,
                "account": expense.account.name if expense.account else None,
                "expense_type": expense.expense_type.name if expense.expense_type else None,
                "amount": expense.amount,
                "description": expense.description,
                "supplier": expense.supplier,
                "actual_date": expense.actual_date,
                "added_at": expense.added_at,
                "added_by": expense.added_by.username if expense.added_by else None
            } for expense in expenses]
        }

        logger.warning(f"Expense report generated from {from_date} to {to_date} with total expense {context}")

        return Response(context, status=status.HTTP_200_OK)


class RevenueReportView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    def post(self, request):
        from_date = request.data.get("from_date")
        to_date = request.data.get("to_date")

        if not from_date or not to_date:
            return Response({"error": "Both from_date and to_date are required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            from_date = timezone.datetime.strptime(from_date, "%Y-%m-%d").date()
            to_date = timezone.datetime.strptime(to_date, "%Y-%m-%d").date()
        except ValueError:
            return Response({"error": "Dates must be in YYYY-MM-DD format."}, status=status.HTTP_400_BAD_REQUEST)

        invoices = Invoice.objects.filter(paid_at__date__range=[from_date, to_date], is_paid = True)
        total_revenue = invoices.aggregate(total=models.Sum("amount"))["total"] or 0

        context = {
            "from_date": from_date,
            "to_date": to_date,
            "total_revenue": total_revenue,
            "invoices": [{
                "id": invoice.id,
                "package": invoice.package.slug if invoice.package else None,
                "amount": invoice.amount,
                "payment_method": invoice.payment_method,
                "created_at": invoice.paid_at,
                "added_by": "-"
            } for invoice in invoices]
        }

        return Response(context, status=status.HTTP_200_OK)

class ProfitReportView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    def post(self, request):
        from_date = request.data.get("from_date")
        to_date = request.data.get("to_date")

        if not from_date or not to_date:
            return Response({"error": "Both from_date and to_date are required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            from_date = timezone.datetime.strptime(from_date, "%Y-%m-%d").date()
            to_date = timezone.datetime.strptime(to_date, "%Y-%m-%d").date()
        except ValueError:
            return Response({"error": "Dates must be in YYYY-MM-DD format."}, status=status.HTTP_400_BAD_REQUEST)

        invoices = Invoice.objects.filter(paid_at__date__range=[from_date, to_date], is_paid = True)
        total_revenue = invoices.aggregate(total=models.Sum("amount"))["total"] or 0

        expenses = Expense.objects.filter(actual_date__date__range=[from_date, to_date], expense_type__is_variable=False)
        total_expense = expenses.aggregate(total=models.Sum("amount"))["total"] or 0

        #filter variable expenses using the expense typ obj with is_variable field set to True
        variable_expenses = Expense.objects.filter(actual_date__date__range=[from_date, to_date], expense_type__is_variable=True)
        total_variable_expense = variable_expenses.aggregate(total=models.Sum("amount"))["total"] or 0

        context = {
            "from_date": from_date,
            "to_date": to_date,
            "total_revenue": total_revenue,
            "total_variable_expense": float(total_variable_expense),
            "contribution": float(total_revenue) - float(total_variable_expense),
            "total_expense": float(total_expense),
            "net_profit": float(total_revenue) - (float(total_expense) + float(total_variable_expense)),
            #summ the expenses for each variable expense type
            "variable_expenses": [{
                "expense": expense_type.name if expense_type else None,
                "amount": float(variable_expenses.filter(expense_type=expense_type).aggregate(total=models.Sum("amount"))["total"] or 0)
            } for expense_type in set(expense.expense_type for expense in variable_expenses)],
            "expenses": [{
                "expense": expense_type.name if expense_type else None,
                "amount": float(expenses.filter(expense_type=expense_type).aggregate(total=models.Sum("amount"))["total"] or 0)
            } for expense_type in set(expense.expense_type for expense in expenses)]
        }

        return Response(context, status=status.HTTP_200_OK)

class ZimraReturnView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    def post(self, request):
        quater_number = request.data.get("quater_number")
        year = request.data.get("year")

        if quater_number not in ["1", "2", "3", "4"]:
            return Response({"error": "Invalid quater_number. Must be 1, 2, 3, or 4."}, status=status.HTTP_400_BAD_REQUEST)
        if not year:
            return Response({"error": "Year is required."}, status=status.HTTP_400_BAD_REQUEST)

        current_year = int(year)
        if quater_number == "1":
            from_date = f"{current_year}-01-01"
            to_date = f"{current_year}-03-31"
        elif quater_number == "2":
            from_date = f"{current_year}-04-01"
            to_date = f"{current_year}-06-30"
        elif quater_number == "3":
            from_date = f"{current_year}-07-01"
            to_date = f"{current_year}-09-30"
        else:
            from_date = f"{current_year}-10-01"
            to_date = f"{current_year}-12-31"

        if not from_date or not to_date:
            return Response({"error": "Both from_date and to_date are required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            from_date = timezone.datetime.strptime(from_date, "%Y-%m-%d").date()
            to_date = timezone.datetime.strptime(to_date, "%Y-%m-%d").date()
        except ValueError:
            return Response({"error": "Dates must be in YYYY-MM-DD format."}, status=status.HTTP_400_BAD_REQUEST)

        invoices = Invoice.objects.filter(paid_at__date__range=[from_date, to_date], is_paid = True)
        total_revenue = invoices.aggregate(total=models.Sum("amount"))["total"] or 0

        variable_expenses = Expense.objects.filter(expense_type__is_variable=True, actual_date__range=[from_date, to_date])
        total_variable_expense = variable_expenses.aggregate(total=models.Sum("amount"))["total"] or 0

        vat = VAT.objects.all().latest("effective_from")

        expenses = Expense.objects.filter(expense_type__is_variable=False, actual_date__range=[from_date, to_date]).exclude(expense_type__name="Salary")
        total_expense = expenses.aggregate(total=models.Sum("amount"))["total"] or 0

        salaries = Expense.objects.filter(expense_type__name="Salaries", actual_date__range=[from_date, to_date])
        total_salaries = salaries.aggregate(total=models.Sum("amount"))["total"] or 0

        assets_opening = CapitalExpense.objects.filter(added_at__date__lt=from_date).aggregate(total=models.Sum("expense__amount"))["total"] or 0
        assets_acquired = CapitalExpense.objects.filter(added_at__date__range=[from_date, to_date]).aggregate(total=models.Sum("expense__amount"))["total"] or 0

        assets_closing = assets_opening + assets_acquired

        context = {
            "revenue": total_revenue,
            "revenue_excluding_vat": total_revenue - (total_revenue * vat.rate / 100),
            "cost_of_sales": total_variable_expense,
            "expenses": total_expense,
            "salaries": total_salaries,
            "assets_opening": assets_opening,
            "assets_acquired": assets_acquired,
            "assets_closing": assets_closing,
        }

        return Response(context, status=status.HTTP_200_OK)