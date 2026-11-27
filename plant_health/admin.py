from django.contrib import admin
from .models import RawCase, ValidatedCase

admin.site.register(RawCase)
admin.site.register(ValidatedCase)
