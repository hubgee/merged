from django.conf import settings
from django.db import models

class DataBatch(models.Model):
    class SourceType(models.TextChoices):
        EXCEL = "excel", "Excel"
        CSV = "csv", "CSV"
        API = "api", "API"
        MANUAL = "manual", "Manual entry"
        OTHER = "other", "Other"
    class Status(models.TextChoices):
        UPLOADED = "uploaded", "Uploaded"
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
    batch_number = models.CharField(max_length=100, unique=True)
    source_type = models.CharField(max_length=20, choices=SourceType.choices)
    source_name = models.CharField(max_length=255, blank=True)
    uploaded_file = models.FileField(upload_to="phims_uploads/%Y/%m/", null=True, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="phims_uploaded_batches")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.UPLOADED)
    total_records = models.PositiveIntegerField(default=0)
    successful_records = models.PositiveIntegerField(default=0)
    failed_records = models.PositiveIntegerField(default=0)
    upload_date = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    class Meta:
        ordering = ["-upload_date"]
    def __str__(self):
        return self.batch_number

class DataImportError(models.Model):
    batch = models.ForeignKey(DataBatch, on_delete=models.CASCADE, related_name="import_errors")
    row_number = models.PositiveIntegerField()
    field_name = models.CharField(max_length=150, blank=True)
    error_message = models.TextField()
    original_value = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["row_number"]
    def __str__(self):
        return f"{self.batch.batch_number} / row {self.row_number}"
