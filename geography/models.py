from django.db import models
from django.core.exceptions import ValidationError

class Country(models.Model):
    name = models.CharField(max_length=150, unique=True)
    iso2 = models.CharField(max_length=2, unique=True)
    iso3 = models.CharField(max_length=3, blank=True)
    is_active = models.BooleanField(default=True)
    class Meta:
        ordering = ["name"]
        verbose_name_plural = "countries"
    def __str__(self):
        return self.name

class AdministrativeDivision(models.Model):
    class Level(models.IntegerChoices):
        LEVEL_1 = 1, "Administrative division 1"
        LEVEL_2 = 2, "Administrative division 2"
        LEVEL_3 = 3, "Administrative division 3"
        LEVEL_4 = 4, "Administrative division 4"
        LEVEL_5 = 5, "Administrative division 5"
    country = models.ForeignKey(Country, on_delete=models.PROTECT, related_name="divisions")
    parent = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="children")
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=50, blank=True)
    level = models.PositiveSmallIntegerField(choices=Level.choices)
    is_active = models.BooleanField(default=True)
    class Meta:
        ordering = ["level", "name"]
        constraints = [models.UniqueConstraint(fields=["country", "parent", "name", "level"], name="geo_unique_division")]
    def clean(self):
        if self.parent_id:
            if self.parent.country_id != self.country_id:
                raise ValidationError({"parent": "Parent must belong to the same country."})
            if self.parent.level >= self.level:
                raise ValidationError({"parent": "Parent must be at a higher administrative level."})
        elif self.level != self.Level.LEVEL_1:
            raise ValidationError({"parent": "Only level 1 divisions can have no parent."})
    def __str__(self):
        return self.name

class Locality(models.Model):
    class LocalityType(models.TextChoices):
        CITY = "city", "City"
        TOWN = "town", "Town"
        VILLAGE = "village", "Village"
        MARKET = "market", "Market"
        OTHER = "other", "Other"
    country = models.ForeignKey(Country, on_delete=models.PROTECT, related_name="localities")
    administrative_division = models.ForeignKey(AdministrativeDivision, on_delete=models.PROTECT, null=True, blank=True, related_name="localities")
    name = models.CharField(max_length=150)
    locality_type = models.CharField(max_length=20, choices=LocalityType.choices, default=LocalityType.OTHER)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=6, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    class Meta:
        ordering = ["name"]
    def clean(self):
        if self.administrative_division_id and self.administrative_division.country_id != self.country_id:
            raise ValidationError({"administrative_division": "Division must belong to selected country."})
    def __str__(self):
        return self.name
