from django.db import models
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType

class CaseRecommendation(models.Model):
    class Stage(models.TextChoices):
        CURRENT = "current", "For current problem"
        PREVENTION = "prevention", "For future prevention"
    case_content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    case_object_id = models.PositiveBigIntegerField()
    case = GenericForeignKey("case_content_type", "case_object_id")
    recommendation_type = models.ForeignKey("terminology.HarmonizedTerm", on_delete=models.PROTECT, related_name="case_recommendations")
    stage = models.CharField(max_length=20, choices=Stage.choices)
    description = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["created_at"]
        indexes = [models.Index(fields=["case_content_type", "case_object_id"])]
    def __str__(self):
        return self.description[:100]
