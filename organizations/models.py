from django.db import models
class Organization(models.Model):
    name = models.CharField(max_length=255, unique=True)
    abbreviation = models.CharField(max_length=60, blank=True)
    description = models.TextField(blank=True)
    country = models.ForeignKey("geography.Country", on_delete=models.PROTECT, null=True, blank=True, related_name="organizations")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        ordering = ["name"]
    def __str__(self):
        return self.abbreviation or self.name
