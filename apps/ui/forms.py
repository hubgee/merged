from django import forms

from clinics.models import Clinic, Person, PersonRole
from geography.models import AdministrativeDivision, Country, Locality
from organizations.models import Organization

# The legacy clinic form used human-readable frequency labels. Map those labels
# to the values stored by Clinic.Frequency without changing the database schema.
FREQUENCY_ALIASES = {
    "": "",
    "weekly": "weekly",
    "every week": "weekly",
    "fortnightly": "fortnightly",
    "every fortnight": "fortnightly",
    "monthly": "monthly",
    "every month": "monthly",
}

FREQUENCY_CHOICES = [
    ("", "-- select a frequency --"),
    ("every week", "Every week"),
    ("every fortnight", "Every fortnight"),
    ("every month", "Every month"),
]


class ClinicForm(forms.ModelForm):
    """Create/edit form for :class:`clinics.models.Clinic`."""

    country = forms.ModelChoiceField(
        queryset=Country.objects.filter(is_active=True),
        empty_label="-- select a country --",
    )
    code = forms.CharField(
        max_length=50,
        widget=forms.TextInput(attrs={"placeholder": "e.g. MWBKDZ"}),
    )
    division_1 = forms.ModelChoiceField(
        queryset=AdministrativeDivision.objects.filter(level=1),
        required=False,
        empty_label="-- select administrative division 1 --",
    )
    division_2 = forms.ModelChoiceField(
        queryset=AdministrativeDivision.objects.filter(level=2),
        required=False,
        empty_label="-- select administrative division 2 --",
    )
    division_3 = forms.ModelChoiceField(
        queryset=AdministrativeDivision.objects.filter(level=3),
        required=False,
        empty_label="-- select administrative division 3 --",
    )
    nearest_town = forms.ModelChoiceField(
        queryset=Locality.objects.all(),
        required=False,
        empty_label="-- select nearest main town --",
    )
    latitude = forms.DecimalField(max_digits=9, decimal_places=6, required=False)
    longitude = forms.DecimalField(max_digits=10, decimal_places=6, required=False)
    intended_frequency = forms.ChoiceField(choices=FREQUENCY_CHOICES, required=False)
    operating_days = forms.MultipleChoiceField(
        choices=Clinic.Day.choices,
        required=False,
    )
    is_active = forms.BooleanField(required=False, initial=True)

    class Meta:
        model = Clinic
        fields = [
            "country",
            "code",
            "name",
            "workplace_address",
            "division_1",
            "division_2",
            "division_3",
            "nearest_town",
            "latitude",
            "longitude",
            "intended_frequency",
            "operating_days",
            "is_active",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Enter plant clinic name"}),
            "workplace_address": forms.Textarea(attrs={"rows": 3}),
        }

    def clean_code(self):
        code = (self.cleaned_data.get("code") or "").strip().upper()
        if not code:
            raise forms.ValidationError("Clinic code is required.")
        matches = Clinic.objects.filter(code__iexact=code)
        if self.instance and self.instance.pk:
            matches = matches.exclude(pk=self.instance.pk)
        if matches.exists():
            raise forms.ValidationError("A clinic with this code already exists.")
        return code

    def clean_intended_frequency(self):
        raw = (self.cleaned_data.get("intended_frequency") or "").strip().lower()
        return FREQUENCY_ALIASES.get(raw, "")

    def clean_latitude(self):
        value = self.cleaned_data.get("latitude")
        return value if value not in (None, "") else None

    def clean_longitude(self):
        value = self.cleaned_data.get("longitude")
        return value if value not in (None, "") else None

    def clean(self):
        cleaned_data = super().clean()
        division_1 = cleaned_data.get("division_1")
        division_2 = cleaned_data.get("division_2")
        division_3 = cleaned_data.get("division_3")

        if division_2 and division_1 and division_2.parent_id != division_1.pk:
            self.add_error(
                "division_2",
                "Administrative division 2 must be under the selected division 1.",
            )
        if division_3 and division_2 and division_3.parent_id != division_2.pk:
            self.add_error(
                "division_3",
                "Administrative division 3 must be under the selected division 2.",
            )
        return cleaned_data


class PersonForm(forms.ModelForm):
    """Create/edit form for :class:`clinics.models.Person`."""

    country = forms.ModelChoiceField(
        queryset=Country.objects.filter(is_active=True),
        empty_label="-- select a country --",
    )
    organization = forms.ModelChoiceField(
        queryset=Organization.objects.filter(is_active=True),
        required=False,
        empty_label="-- select an organization --",
    )
    workplace_division_1 = forms.ModelChoiceField(
        queryset=AdministrativeDivision.objects.filter(level=1),
        required=False,
        empty_label="-- select administrative division 1 --",
    )
    workplace_division_2 = forms.ModelChoiceField(
        queryset=AdministrativeDivision.objects.filter(level=2),
        required=False,
        empty_label="-- select administrative division 2 --",
    )
    workplace_division_3 = forms.ModelChoiceField(
        queryset=AdministrativeDivision.objects.filter(level=3),
        required=False,
        empty_label="-- select administrative division 3 --",
    )
    workplace_locality = forms.ModelChoiceField(
        queryset=Locality.objects.all(),
        required=False,
        empty_label="-- select a locality/town --",
    )
    roles = forms.ModelMultipleChoiceField(
        queryset=PersonRole.objects.filter(is_active=True),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    clinic = forms.ModelChoiceField(
        queryset=Clinic.objects.select_related("country").order_by("name"),
        required=False,
        empty_label="-- no clinic association --",
    )

    class Meta:
        model = Person
        fields = [
            "country",
            "given_names",
            "family_names",
            "gender",
            "telephone",
            "alternative_telephone",
            "email",
            "organization",
            "workplace_division_1",
            "workplace_division_2",
            "workplace_division_3",
            "workplace_locality",
            "education_level",
            "roles",
            "is_active",
        ]
        widgets = {
            "given_names": forms.TextInput(attrs={"placeholder": "e.g. John"}),
            "family_names": forms.TextInput(attrs={"placeholder": "e.g. Banda"}),
            "gender": forms.RadioSelect,
            "education_level": forms.RadioSelect,
        }

    def clean_given_names(self):
        value = (self.cleaned_data.get("given_names") or "").strip()
        if not value:
            raise forms.ValidationError("Given name(s) are required.")
        return value

    def clean_family_names(self):
        value = (self.cleaned_data.get("family_names") or "").strip()
        if not value:
            raise forms.ValidationError("Family name(s) are required.")
        return value

    def clean_email(self):
        return (self.cleaned_data.get("email") or "").strip()
