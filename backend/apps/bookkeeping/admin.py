from django.contrib import admin
from .models import (Account, IntracitySale, ExpenseAccount, Expense, FundsTransfer, Charge, ExchangeRate, LedgerEntry,
                     Receipt, Asset, AssetImage, CapitalExpense, VAT)


admin.site.register([Account, 
                     IntracitySale, 
                     ExpenseAccount, 
                     Expense, 
                     FundsTransfer, 
                     Charge, 
                     ExchangeRate,
                     LedgerEntry,
                     Receipt,
                     Asset,
                     AssetImage,
                     CapitalExpense,
                     VAT
                     ])

