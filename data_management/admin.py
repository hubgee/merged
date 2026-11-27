from django.contrib import admin
from .models import DataBatch, DataImportError

admin.site.register(DataBatch)
admin.site.register(DataImportError)
