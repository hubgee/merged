from django.core.management.base import BaseCommand
from django.db import transaction
from geography.models import Country, AdministrativeDivision
from clinics.models import PersonRole
from terminology.models import TerminologyDomain, HarmonizedTerm, TermAlias

DISTRICTS = {
    "Northern Region": ["Chitipa", "Karonga", "Likoma", "Mzimba", "Nkhata Bay", "Rumphi"],
    "Central Region": ["Dedza", "Dowa", "Kasungu", "Lilongwe", "Mchinji", "Nkhotakota", "Ntcheu", "Ntchisi", "Salima"],
    "Southern Region": ["Balaka", "Blantyre", "Chikwawa", "Chiradzulu", "Machinga", "Mangochi", "Mulanje", "Mwanza", "Neno", "Nsanje", "Phalombe", "Thyolo", "Zomba"],
}
ROLES = [
    "Author", "CABI Person", "Clinic Clerk", "Clinic Nurse", "Clinic Supervisor",
    "Cluster Coordinator", "Data Clerk", "Data Manager", "Deputy Cluster Coordinator",
    "Deputy National Coordinator", "District Coordinator", "National Coordinator",
    "National Steering Committee Member", "Notify Upload Errors", "Other",
    "Plant Doctor", "Regional Coordinator", "Trainer", "Working Group Member",
]
DOMAINS = [
    ("crop", "Crop"), ("variety", "Crop variety"),
    ("development_stage", "Development stage"), ("plant_part", "Affected plant part"),
    ("symptom", "Symptom"), ("distribution", "Problem distribution"),
    ("problem_type", "Problem type"), ("diagnosis", "Diagnosis"),
    ("recommendation_type", "Recommendation type"), ("area_unit", "Area planted unit"),
]

class Command(BaseCommand):
    help = "Seed Malawi regions and districts, clinic roles, and terminology domains."

    @transaction.atomic
    def handle(self, *args, **kwargs):
        country, _ = Country.objects.update_or_create(
            iso2="MW",
            defaults={"name": "Malawi", "iso3": "MWI", "is_active": True},
        )
        for region_name, district_names in DISTRICTS.items():
            region, _ = AdministrativeDivision.objects.update_or_create(
                country=country, parent=None, name=region_name, level=1,
                defaults={"is_active": True},
            )
            for district_name in district_names:
                AdministrativeDivision.objects.update_or_create(
                    country=country, parent=region, name=district_name, level=2,
                    defaults={"is_active": True},
                )
        for name in ROLES:
            PersonRole.objects.get_or_create(name=name)
        domain_objects = {}
        for code, name in DOMAINS:
            domain_objects[code], _ = TerminologyDomain.objects.get_or_create(
                code=code, defaults={"name": name, "is_active": True}
            )

        # Starter vocabulary based on the supplied sample export. Extend through
        # terminology administration as the national vocabulary is agreed.
        starter_terms = {
            "crop": ["Cowpea", "Maize", "Groundnut"],
            "variety": ["Sudan 1"],
            "development_stage": ["Intermediate"],
            "plant_part": ["Whole plant", "Leaf", "Stem", "Root", "Fruit"],
            "symptom": ["Insect seen", "Wilting", "Yellowing"],
            "distribution": ["Individual plants", "Scattered", "Widespread"],
            "problem_type": ["Insect", "Disease", "Nutrient deficiency", "Weed"],
            "diagnosis": ["Termites", "Fall armyworm"],
            "recommendation_type": ["Cultural", "Insecticide/acaricide", "Biological control"],
            "area_unit": ["Plants", "Hectares", "Acres"],
        }
        for domain_code, terms in starter_terms.items():
            domain = domain_objects[domain_code]
            for preferred_term in terms:
                HarmonizedTerm.objects.get_or_create(
                    domain=domain, preferred_term=preferred_term
                )

        # Known aliases for the canonical Fall armyworm term.
        diagnosis_domain = domain_objects["diagnosis"]
        fall_armyworm, _ = HarmonizedTerm.objects.get_or_create(
            domain=diagnosis_domain, preferred_term="Fall armyworm"
        )
        for alias, alias_type in [
            ("FAW", "abbreviation"),
            ("Fall army worm", "alternative"),
            ("Fall armyworm pest", "alternative"),
        ]:
            TermAlias.objects.get_or_create(
                domain=diagnosis_domain,
                alias=alias,
                defaults={"term": fall_armyworm, "alias_type": alias_type},
            )

        self.stdout.write(self.style.SUCCESS(
            "Seeded Malawi, 3 regions, 28 districts, clinic roles, terminology domains, "
            "starter terms and Fall armyworm aliases."
        ))
        self.stdout.write(
            "Level 3+ divisions and localities are not fabricated; import authoritative lists."
        )
