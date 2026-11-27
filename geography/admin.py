from django.contrib import admin
from .models import Country, AdministrativeDivision, Locality

admin.site.register(Country)
admin.site.register(AdministrativeDivision)
admin.site.register(Locality)
