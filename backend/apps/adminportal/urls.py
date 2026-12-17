from django.urls import path

from apps.adminportal.views.surbubs_views import (
    SuburbsImportView, 
    SuburbView, 
    CityView, 
    SuburbAliasiew,)

from apps.adminportal.views.live_dashboard import (
    BikerMetricsView, 
    MainMetricsView, 
    PackageListView,
    PackageDetailsView
)

from apps.adminportal.views.bikers_views import (
    BikersListView,
    BikerDetailView,
    BikerStatisticsView,
    BikerCreateView
)

from apps.adminportal.views.customer_views import (
    CustomersListView,
    CustomersDetailView,        
    CustomersMetricsView
)

from apps.adminportal.views.accounts_views import (
    AccountsListView,
    AccountTransactionsView,
    CreateFundsTransferView,
    ListExpensesView,
    ReceiptImageView,
    ExpenseReceiptView,
    ExpenseReversalView,
    ChargeReversalView,
    FundsTransferReversalView,
    CreateExpenseView,
    BulkExpensesView,
    ExpenseClassView,
    CreateChargeView
)
from .views.finance_reports_views import ExpenseReportView, RevenueReportView, ProfitReportView, ZimraReturnView

from .views.fleet_metrics_views import FleetMetricsView
from .views.finance_metrics_views import FinanceMetricsView
from .views.delivery_order_views import DeliveryPageView
from .views.asset_views import AssetImageContentView, AssetImagesView, AssetsView
from .views.driver_shift_views import WeeklyShiftsView, WeeklyShiftDetailView, DriverExceptionsView, DriverExceptionDetailView, DriverShiftReminderView, DriverShiftExceptionOverviewView, DriverShiftCheckView
from .views.handover_review_views import HandoverReviewListView, HandoverReviewResolveView
from .views.refund_review_views import RefundReviewListView, RefundReviewResolveView
from apps.app_versioning.admin_urls import urlpatterns as app_version_admin_urlpatterns
from apps.notifications.views import (
    AdminAnnouncementListView,
    AdminAnnouncementPublishView,
    AdminAnnouncementScheduleCancelView,
    AdminAnnouncementScheduleCreateView,
    AdminAnnouncementScheduleListView,
    AdminAnnouncementSchedulePauseView,
    AdminAnnouncementScheduleResumeView,
)

delivery_metrics = DeliveryPageView.as_view({"get": "delivery_metrics"})
delivery_order_list = DeliveryPageView.as_view({"get": "delivery_order_list"})
today_delivery_metrics = DeliveryPageView.as_view({"get": "today_delivery_metrics"})

urlpatterns = [
    path("refund-reviews/", RefundReviewListView.as_view(), name="admin_refund_reviews"),
    path("refund-reviews/<int:review_id>/resolve/", RefundReviewResolveView.as_view(), name="admin_refund_review_resolve"),
    path("handover-reviews/", HandoverReviewListView.as_view(), name="admin_handover_reviews"),
    path("handover-reviews/<uuid:attempt_id>/resolve/", HandoverReviewResolveView.as_view(), name="admin_handover_review_resolve"),
    path("driver-shifts/reminder/", DriverShiftReminderView.as_view(), name="admin_driver_shift_reminder"),
    path("driver-shifts/check/", DriverShiftCheckView.as_view(), name="driver_shift_check"),
    path("driver-shift-exceptions/", DriverShiftExceptionOverviewView.as_view(), name="admin_driver_shift_exception_overview"),
    path("driver-shifts/", WeeklyShiftsView.as_view(), name="admin_driver_shifts"),
    path("driver-shifts/<int:weekday>/", WeeklyShiftDetailView.as_view(), name="admin_driver_shift_detail"),
    path("bikers/<int:biker_user_id>/shift-exceptions/", DriverExceptionsView.as_view(), name="admin_driver_shift_exceptions"),
    path("bikers/<int:biker_user_id>/shift-exceptions/<str:day>/", DriverExceptionDetailView.as_view(), name="admin_driver_shift_exception_detail"),
    path("delivery_metrics/", delivery_metrics, name="admin_delivery_metrics"),
    path("deliveries/", delivery_order_list, name="admin_delivery_order_list"),
    path("deliveries/today/", today_delivery_metrics, name="admin_today_delivery_metrics"),
    path("cities/", CityView.as_view(), name="city_view"),
    path("suburbs/import-areas/", SuburbsImportView.as_view(), name="import_suburbs"),
    path("suburbs/<int:city_id>/", SuburbView.as_view(), name="suburb_view"),
    path("suburbs/alias/", SuburbAliasiew.as_view(), name="suburb_alias_view"),
    path("bikers/", BikersListView.as_view(), name="biker_list_view"),
    path("bikers/<int:biker_user_id>/", BikerDetailView.as_view(), name="biker_view"),
    path("bikers/create/", BikerCreateView.as_view(), name="biker_create_view"),
    path("bikers/statistics/", BikerStatisticsView.as_view(), name="biker_statistics_view"),
    path("bikers-metrics/", BikerMetricsView.as_view(), name="biker_live_metrics_view"),
    path("main-metrics/", MainMetricsView.as_view(), name="main_live_metrics_view"),
    path("packages-list/", PackageListView.as_view(), name="packages_live_metrics_view"),
    path("packages-details/", PackageDetailsView.as_view(), name="packages_details_view"),
    path("customers-metrics/", CustomersMetricsView.as_view(), name="customers_metrics_view"),
    path("customers/", CustomersListView.as_view(), name="customers_list_view"),
    path("customers/<int:pk>/", CustomersDetailView.as_view(), name="customers_detail_view"),
    #Accounting Page ------------------------------------------------------------------------------
    
    path("accounts/", AccountsListView.as_view(), name="accounts_list_view"),
    path("assets/", AssetsView.as_view(), name="admin_assets"),
    path("assets/<int:asset_id>/images/", AssetImagesView.as_view(), name="admin_asset_images"),
    path("assets/<int:asset_id>/images/<int:image_id>/", AssetImageContentView.as_view(), name="admin_asset_image"),
    path("accounts/expense-classes/", ExpenseClassView.as_view(), name="expense_class_view"),
    path("accounts/create-expense/", CreateExpenseView.as_view(), name="create_expense_view"),
    path("accounts/create-charge/", CreateChargeView.as_view(), name="create_charge_view"),
    path("accounts/create-funds-transfer/", CreateFundsTransferView.as_view(), name="create_funds_transfer_view"),
    path("accounts/<int:account_id>/transactions/", AccountTransactionsView.as_view(), name="account_transactions_view"),
    path("accounts/<int:account_id>/receipt-image/", ReceiptImageView.as_view(), name="receipt_image_view"),
    path("accounts/<int:account_id>/expenses/<int:expense_id>/receipt/", ExpenseReceiptView.as_view(), name="expense_receipt_view"),
    path("accounts/<int:account_id>/expense-reversal/", ExpenseReversalView.as_view(), name="expense_reversal_view"),
    path("accounts/<int:account_id>/charge-reversal/", ChargeReversalView.as_view(), name="charge_reversal_view"),
    path("accounts/<int:account_id>/funds-transfer-reversal/", FundsTransferReversalView.as_view(), name="funds_transfer_reversal_view"),
    path("accounts/<int:account_id>/list-expenses/", ListExpensesView.as_view(), name="list_expenses_view"),
    path("accounts/<int:account_id>/bulk-expenses/", BulkExpensesView.as_view(), name="bulk_expenses_view"),
    path("accounts/finance-metrics/", FinanceMetricsView.as_view(), name="finance_metrics_view"),
    path("accounts/expense-report/", ExpenseReportView.as_view(), name="expense_report_view"),
    path("accounts/revenue-report/", RevenueReportView.as_view(), name="revenue_report_view"),
    path("accounts/profit-report/", ProfitReportView.as_view(), name="profit_report_view"),
    path("accounts/zimra-return/", ZimraReturnView.as_view(), name="zimra_return_view"),
    path("fleet/fleet-metrics/", FleetMetricsView.as_view(), name="fleet_metrics_view"),
]

urlpatterns += app_version_admin_urlpatterns
urlpatterns += [
    path("announcements/", AdminAnnouncementListView.as_view(), name="admin_announcements"),
    path("announcements/<int:announcement_id>/publish/", AdminAnnouncementPublishView.as_view(), name="admin_announcement_publish"),
    path("announcement-schedules/", AdminAnnouncementScheduleListView.as_view(), name="admin_announcement_schedules"),
    path("announcements/<int:announcement_id>/schedule/", AdminAnnouncementScheduleCreateView.as_view(), name="admin_announcement_schedule_create"),
    path("announcement-schedules/<int:schedule_id>/pause/", AdminAnnouncementSchedulePauseView.as_view(), name="admin_announcement_schedule_pause"),
    path("announcement-schedules/<int:schedule_id>/resume/", AdminAnnouncementScheduleResumeView.as_view(), name="admin_announcement_schedule_resume"),
    path("announcement-schedules/<int:schedule_id>/cancel/", AdminAnnouncementScheduleCancelView.as_view(), name="admin_announcement_schedule_cancel"),
]
