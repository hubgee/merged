from django.conf import settings
from django.db import models
from django.db.models.functions import Lower

class TerminologyDomain(models.Model):
    name = models.CharField(max_length=100, unique=True)
    code = models.SlugField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    class Meta:
        ordering = ["name"]
    def __str__(self):
        return self.name

class HarmonizedTerm(models.Model):
    domain = models.ForeignKey(TerminologyDomain, on_delete=models.PROTECT, related_name="terms")
    preferred_term = models.CharField(max_length=255)
    definition = models.TextField(blank=True)
    scientific_name = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_harmonized_terms")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        ordering = ["preferred_term"]
        constraints = [models.UniqueConstraint(fields=["domain", "preferred_term"], name="term_domain_preferred_unique")]
    def __str__(self):
        return f"{self.preferred_term} ({self.domain.code})"

class TermAlias(models.Model):
    class AliasType(models.TextChoices):
        ABBREVIATION = "abbreviation", "Abbreviation"
        ALTERNATIVE = "alternative", "Alternative name"
        MISSPELLING = "misspelling", "Misspelling"
        LOCAL = "local", "Local name"
        SYNONYM = "synonym", "Synonym"
    domain = models.ForeignKey(TerminologyDomain, on_delete=models.PROTECT, related_name="aliases")
    term = models.ForeignKey(HarmonizedTerm, on_delete=models.CASCADE, related_name="aliases")
    alias = models.CharField(max_length=255)
    alias_type = models.CharField(max_length=30, choices=AliasType.choices, default=AliasType.ALTERNATIVE)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["alias"]
        constraints = [models.UniqueConstraint(Lower("alias"), models.F("domain"), name="term_alias_domain_ci_unique")]
    def clean(self):
        from django.core.exceptions import ValidationError
        if self.term_id and self.domain_id and self.term.domain_id != self.domain_id:
            raise ValidationError({"domain": "Alias domain must match canonical term domain."})
    def __str__(self):
        return f"{self.alias} → {self.term.preferred_term}"

class HarmonizationRun(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
    domain = models.ForeignKey(TerminologyDomain, on_delete=models.PROTECT, related_name="harmonization_runs")
    initiated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="phims_harmonization_runs")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    records_examined = models.PositiveIntegerField(default=0)
    records_updated = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    def __str__(self):
        return f"Harmonisation #{self.pk} - {self.domain}"

class HarmonizationChange(models.Model):
    run = models.ForeignKey(HarmonizationRun, on_delete=models.PROTECT, related_name="changes")
    content_type = models.ForeignKey("contenttypes.ContentType", on_delete=models.PROTECT)
    object_id = models.PositiveBigIntegerField()
    field_name = models.CharField(max_length=100)
    original_value = models.TextField(blank=True)
    previous_term = models.ForeignKey(HarmonizedTerm, on_delete=models.PROTECT, null=True, blank=True, related_name="previous_changes")
    standardized_term = models.ForeignKey(HarmonizedTerm, on_delete=models.PROTECT, related_name="standardized_changes")
    changed_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-changed_at"]
    def __str__(self):
        return f"{self.original_value} → {self.standardized_term}"
