from django.contrib import admin
from .models import PersonRole, Person, Clinic, ClinicPerson

admin.site.register(PersonRole)
admin.site.register(Person)
admin.site.register(Clinic)
admin.site.register(ClinicPerson)
