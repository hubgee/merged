import uuid
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import models

class CaseRecordBase(models.Model):
    source_record_id = models.UUIDField(default=uuid.uuid4, db_index=True)
    external_form_id = models.CharField(max_length=120, blank=True, db_index=True)
    form_number = models.CharField(max_length=120, blank=True, db_index=True)
    date_recorded = models.DateField(null=True, blank=True)

    clinic = models.ForeignKey("clinics.Clinic", on_delete=models.PROTECT, null=True, blank=True, related_name="%(class)s_cases")
    clinic_code_raw = models.CharField(max_length=100, blank=True)
    plant_doctor = models.ForeignKey("clinics.Person", on_delete=models.SET_NULL, null=True, blank=True, related_name="%(class)s_cases")
    plant_doctor_name_raw = models.CharField(max_length=255, blank=True)

    farmer = models.ForeignKey("farmers.Farmer", on_delete=models.SET_NULL, null=True, blank=True, related_name="%(class)s_cases")
    farmer_name_raw = models.CharField(max_length=255, blank=True)
    farmer_gender_raw = models.CharField(max_length=50, blank=True)
    farmer_age_raw = models.CharField(max_length=50, blank=True)
    farmer_telephone_raw = models.CharField(max_length=100, blank=True)
    farmer_other_contacts_raw = models.TextField(blank=True)
    farmer_location_1_raw = models.CharField(max_length=255, blank=True)
    farmer_location_2_raw = models.CharField(max_length=255, blank=True)
    farmer_location_3_raw = models.CharField(max_length=255, blank=True)

    crop_raw = models.CharField(max_length=255, blank=True)
    crop_term = models.ForeignKey("terminology.HarmonizedTerm", on_delete=models.PROTECT, null=True, blank=True, related_name="%(class)s_crop_records")
    variety_raw = models.CharField(max_length=255, blank=True)
    variety_term = models.ForeignKey("terminology.HarmonizedTerm", on_delete=models.PROTECT, null=True, blank=True, related_name="%(class)s_variety_records")
    sample_brought = models.BooleanField(null=True, blank=True)
    development_stage_raw = models.CharField(max_length=255, blank=True)
    development_stage_term = models.ForeignKey("terminology.HarmonizedTerm", on_delete=models.PROTECT, null=True, blank=True, related_name="%(class)s_stage_records")
    part_affected_raw = models.CharField(max_length=255, blank=True)
    part_affected_term = models.ForeignKey("terminology.HarmonizedTerm", on_delete=models.PROTECT, null=True, blank=True, related_name="%(class)s_affected_part_records")
    year_first_noticed = models.PositiveSmallIntegerField(null=True, blank=True)
    area_planted = models.DecimalField(max_digits=15, decimal_places=4, null=True, blank=True)
    area_planted_unit_raw = models.CharField(max_length=100, blank=True)
    percent_crop_affected_raw = models.CharField(max_length=100, blank=True)

    symptoms_raw = models.TextField(blank=True)
    symptoms_term = models.ForeignKey("terminology.HarmonizedTerm", on_delete=models.PROTECT, null=True, blank=True, related_name="%(class)s_symptom_records")
    distribution_raw = models.CharField(max_length=255, blank=True)
    distribution_term = models.ForeignKey("terminology.HarmonizedTerm", on_delete=models.PROTECT, null=True, blank=True, related_name="%(class)s_distribution_records")
    description_of_problem = models.TextField(blank=True)
    problem_type_raw = models.CharField(max_length=255, blank=True)
    problem_type_term = models.ForeignKey("terminology.HarmonizedTerm", on_delete=models.PROTECT, null=True, blank=True, related_name="%(class)s_problem_type_records")
    diagnosis_raw = models.TextField(blank=True)
    diagnosis_term = models.ForeignKey("terminology.HarmonizedTerm", on_delete=models.PROTECT, null=True, blank=True, related_name="%(class)s_diagnosis_records")
    current_control_description = models.TextField(blank=True)
    recommendation_type_raw = models.TextField(blank=True)
    recommendation_current_problem = models.TextField(blank=True)
    recommendation_future_prevention = models.TextField(blank=True)

    sample_sent_to_lab = models.BooleanField(null=True, blank=True)
    factsheet_given = models.BooleanField(null=True, blank=True)
    field_visit_arranged = models.BooleanField(null=True, blank=True)

    country = models.ForeignKey("geography.Country", on_delete=models.PROTECT, null=True, blank=True, related_name="%(class)s_cases")
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=6, null=True, blank=True)
    gps_accuracy = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    location_source_raw = models.CharField(max_length=255, blank=True)

    batch = models.ForeignKey("data_management.DataBatch", on_delete=models.PROTECT, null=True, blank=True, related_name="%(class)s_cases")
    original_payload = models.JSONField(default=dict, blank=True)
    source_created_at = models.DateTimeField(null=True, blank=True)
    source_updated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def effective_farmer_gender(self):
        """Raw gender, falling back to the linked farmer's stored gender.

        Blank/raw values and missing or stale farmer links resolve to an empty
        string so KPI code can treat them as unknown without raising.
        """
        raw = (self.farmer_gender_raw or "").strip()
        if raw:
            return raw
        if not getattr(self, "farmer_id", None):
            return ""
        try:
            farmer = self.farmer
        except ObjectDoesNotExist:
            return ""
        return (farmer.gender or "").strip() if farmer is not None else ""

    class Meta:
        abstract = True
    def __str__(self):
        return self.form_number or self.external_form_id or str(self.pk)

class RawCase(CaseRecordBase):
    """Imported source records. No validation status or workflow is implemented."""
    class Meta:
        ordering = ["-date_recorded", "-created_at"]
        indexes = [
            models.Index(fields=["date_recorded"]),
            models.Index(fields=["clinic", "date_recorded"]),
            models.Index(fields=["batch"]),
        ]

class ValidatedCase(CaseRecordBase):
    """Records validated outside MaDiPHS and imported as the trusted dataset."""
    source_raw_case = models.OneToOneField(RawCase, on_delete=models.SET_NULL, null=True, blank=True, related_name="validated_copy")
    is_active = models.BooleanField(default=True)
    external_validation_reference = models.CharField(max_length=150, blank=True)
    imported_as_validated_at = models.DateTimeField(auto_now_add=True)
    imported_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="phims_validated_imports")
    notes = models.TextField(blank=True)
    class Meta:
        ordering = ["-date_recorded", "-imported_as_validated_at"]
        indexes = [
            models.Index(fields=["date_recorded"]),
            models.Index(fields=["clinic", "date_recorded"]),
            models.Index(fields=["crop_term", "date_recorded"]),
        ]
