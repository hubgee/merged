from django.contrib import admin
from .models import TerminologyDomain, HarmonizedTerm, TermAlias, HarmonizationRun, HarmonizationChange

admin.site.register(TerminologyDomain)
admin.site.register(HarmonizedTerm)
admin.site.register(TermAlias)
admin.site.register(HarmonizationRun)
admin.site.register(HarmonizationChange)
