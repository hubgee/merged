from django.db import models
class Farmer(models.Model):
    class Gender(models.TextChoices):
        MALE = "male", "Male"
        FEMALE = "female", "Female"
        OTHER = "other", "Other"
        UNKNOWN = "unknown", "Unknown"
    class AgeCategory(models.TextChoices):
        CHILD = "child", "Child"
        YOUTH = "youth", "Youth"
        ADULT = "adult", "Adult"
        UNKNOWN = "unknown", "Unknown"
    country = models.ForeignKey("geography.Country", on_delete=models.PROTECT, related_name="farmers")
    given_names = models.CharField(max_length=150, blank=True)
    family_names = models.CharField(max_length=150, blank=True)
    gender = models.CharField(max_length=20, choices=Gender.choices, default=Gender.UNKNOWN)
    age = models.PositiveSmallIntegerField(null=True, blank=True)
    age_category = models.CharField(max_length=20, choices=AgeCategory.choices, blank=True)
    telephone = models.CharField(max_length=40, blank=True)
    other_contact_details = models.TextField(blank=True)
    division_1 = models.ForeignKey("geography.AdministrativeDivision", on_delete=models.SET_NULL, null=True, blank=True, related_name="farmers_l1")
    division_2 = models.ForeignKey("geography.AdministrativeDivision", on_delete=models.SET_NULL, null=True, blank=True, related_name="farmers_l2")
    division_3 = models.ForeignKey("geography.AdministrativeDivision", on_delete=models.SET_NULL, null=True, blank=True, related_name="farmers_l3")
    locality = models.ForeignKey("geography.Locality", on_delete=models.SET_NULL, null=True, blank=True, related_name="farmers")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    @property
    def full_name(self):
        return f"{self.given_names} {self.family_names}".strip()
    def __str__(self):
        return self.full_name or f"Farmer #{self.pk}"

class FarmerContact(models.Model):
    farmer = models.ForeignKey(Farmer, on_delete=models.CASCADE, related_name="contacts")
    contact_type = models.CharField(max_length=50)
    contact_value = models.CharField(max_length=255)
    is_primary = models.BooleanField(default=False)
    notes = models.CharField(max_length=255, blank=True)
    def __str__(self):
        return f"{self.contact_type}: {self.contact_value}"
