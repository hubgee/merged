from django.conf import settings
from django.db import models
from django.core.exceptions import ValidationError

class PersonRole(models.Model):
    name = models.CharField(max_length=120, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    class Meta:
        ordering = ["name"]
    def __str__(self):
        return self.name

class Person(models.Model):
    class Gender(models.TextChoices):
        MALE = "male", "Male"
        FEMALE = "female", "Female"
        OTHER = "other", "Other"
        NOT_STATED = "not_stated", "Not stated"
    class EducationLevel(models.TextChoices):
        SCHOOL = "school", "School"
        COLLEGE = "college", "College"
        UNIVERSITY = "university", "University"
        MASTERS = "masters", "Postgraduate MSc"
        PHD = "phd", "PhD"
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="phims_person")
    country = models.ForeignKey("geography.Country", on_delete=models.PROTECT, related_name="people")
    given_names = models.CharField(max_length=150)
    family_names = models.CharField(max_length=150)
    gender = models.CharField(max_length=20, choices=Gender.choices, blank=True)
    telephone = models.CharField(max_length=40, blank=True)
    alternative_telephone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    organization = models.ForeignKey("organizations.Organization", on_delete=models.SET_NULL, null=True, blank=True, related_name="people")
    workplace_division_1 = models.ForeignKey("geography.AdministrativeDivision", on_delete=models.SET_NULL, null=True, blank=True, related_name="workplace_people_l1")
    workplace_division_2 = models.ForeignKey("geography.AdministrativeDivision", on_delete=models.SET_NULL, null=True, blank=True, related_name="workplace_people_l2")
    workplace_division_3 = models.ForeignKey("geography.AdministrativeDivision", on_delete=models.SET_NULL, null=True, blank=True, related_name="workplace_people_l3")
    workplace_locality = models.ForeignKey("geography.Locality", on_delete=models.SET_NULL, null=True, blank=True, related_name="workplace_people")
    education_level = models.CharField(max_length=30, choices=EducationLevel.choices, blank=True)
    roles = models.ManyToManyField(PersonRole, blank=True, related_name="people")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        ordering = ["family_names", "given_names"]
    @property
    def full_name(self):
        return f"{self.given_names} {self.family_names}".strip()
    def __str__(self):
        return self.full_name

class Clinic(models.Model):
    class Frequency(models.TextChoices):
        WEEKLY = "weekly", "Every week"
        FORTNIGHTLY = "fortnightly", "Every fortnight"
        MONTHLY = "monthly", "Every month"
    class Day(models.TextChoices):
        MON = "mon", "Monday"
        TUE = "tue", "Tuesday"
        WED = "wed", "Wednesday"
        THU = "thu", "Thursday"
        FRI = "fri", "Friday"
        SAT = "sat", "Saturday"
        SUN = "sun", "Sunday"
        FLEXIBLE = "flexible", "Flexible"
    country = models.ForeignKey("geography.Country", on_delete=models.PROTECT, related_name="clinics")
    code = models.CharField(max_length=50, unique=True)
    name = models.CharField(max_length=255)
    workplace_address = models.TextField(blank=True)
    division_1 = models.ForeignKey("geography.AdministrativeDivision", on_delete=models.PROTECT, null=True, blank=True, related_name="clinics_l1")
    division_2 = models.ForeignKey("geography.AdministrativeDivision", on_delete=models.PROTECT, null=True, blank=True, related_name="clinics_l2")
    division_3 = models.ForeignKey("geography.AdministrativeDivision", on_delete=models.PROTECT, null=True, blank=True, related_name="clinics_l3")
    nearest_town = models.ForeignKey("geography.Locality", on_delete=models.SET_NULL, null=True, blank=True, related_name="nearby_clinics")
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=6, null=True, blank=True)
    gps_accuracy = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    intended_frequency = models.CharField(max_length=20, choices=Frequency.choices, blank=True)
    operating_days = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_phims_clinics")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        ordering = ["name"]
    def clean(self):
        for field_name, expected_level in (("division_1", 1), ("division_2", 2), ("division_3", 3)):
            division = getattr(self, field_name, None)
            if division:
                if division.country_id != self.country_id:
                    raise ValidationError({field_name: "Division must belong to clinic country."})
                if division.level != expected_level:
                    raise ValidationError({field_name: f"Expected administrative level {expected_level}."})
        if self.nearest_town_id and self.nearest_town.country_id != self.country_id:
            raise ValidationError({"nearest_town": "Town must belong to clinic country."})
        valid_days = {v for v, _ in self.Day.choices}
        if not isinstance(self.operating_days, list) or any(v not in valid_days for v in self.operating_days):
            raise ValidationError({"operating_days": "Use a list of valid clinic day codes."})
    def __str__(self):
        return f"{self.code} - {self.name}"

class ClinicPerson(models.Model):
    clinic = models.ForeignKey(Clinic, on_delete=models.CASCADE, related_name="people_links")
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="clinic_links")
    roles = models.ManyToManyField(PersonRole, blank=True, related_name="clinic_assignments")
    is_active = models.BooleanField(default=True)
    date_associated = models.DateField(null=True, blank=True)
    date_disassociated = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["clinic", "person"], name="clinic_person_unique")]
    def __str__(self):
        return f"{self.person} - {self.clinic}"
