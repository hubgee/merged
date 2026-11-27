from django.contrib import admin, messages

from .models import DataBatch, DataImportError
from .services import import_batch


class DataBatchAdmin(admin.ModelAdmin):
    list_display = (
        "batch_number", "source_type", "status", "total_records",
        "successful_records", "failed_records", "upload_date",
    )
    list_filter = ("source_type", "status")
    search_fields = ("batch_number", "source_name", "notes")
    readonly_fields = ("completed_at",)
    actions = ("import_selected_batches",)

    @admin.action(description="Import selected batches from their uploaded files")
    def import_selected_batches(self, request, queryset):
        for batch in queryset:
            result = import_batch(batch)
            if result["skipped"]:
                level = messages.WARNING
            elif result["status"] == DataBatch.Status.FAILED:
                level = messages.ERROR
            else:
                level = messages.SUCCESS
            self.message_user(request, f"{batch.batch_number}: {result['message']}", level=level)


class DataImportErrorAdmin(admin.ModelAdmin):
    list_display = ("batch", "row_number", "field_name", "error_message")
    list_filter = ("batch",)
    search_fields = ("error_message", "original_value", "field_name")


admin.site.register(DataBatch, DataBatchAdmin)
admin.site.register(DataImportError, DataImportErrorAdmin)
