from geography.models import Country

DEFAULT_COUNTRY_CODE = "MW"
DEFAULT_COUNTRY_NAME = "Malawi"
LEGACY_COOKIE_VALUE = "927384,MW,Malawi,501009"

LANGUAGES = [
    {"code": "en-US", "label": "English"},
    {"code": "es-ES", "label": "Español"},
    {"code": "fr-FR", "label": "Français"},
    {"code": "pt-PT", "label": "Português"},
]


def _clean_country_code(raw_value):
    """Accept either an ISO2 code or the legacy 'id,CODE,Name,id' cookie value."""
    if not raw_value:
        return ""
    parts = [part.strip() for part in str(raw_value).split(",")]
    candidate = parts[1] if len(parts) > 1 else parts[0]
    if len(candidate) == 2 and candidate.isalpha():
        return candidate.upper()
    return ""


def selected_country_code(request):
    """Resolve the active country code, falling back to Malawi."""
    return (
        _clean_country_code(request.GET.get("country"))
        or _clean_country_code(request.COOKIES.get("SelectedCountry"))
        or DEFAULT_COUNTRY_CODE
    )


def get_selected_country(request):
    """Return the selected Country instance, or None when no countries are seeded."""
    code = selected_country_code(request)
    return (
        Country.objects.filter(iso2__iexact=code).first()
        or Country.objects.filter(iso2__iexact=DEFAULT_COUNTRY_CODE).first()
    )


def ui_context(request):
    """Shared country/language context for every UI template."""
    countries = []
    for country in Country.objects.filter(is_active=True).order_by("name"):
        code = country.iso2.upper()
        countries.append(
            {
                "code": code,
                "name": country.name,
                "cookie_value": f"{country.pk},{code},{country.name},501009",
            }
        )

    if not countries:
        countries = [
            {
                "code": DEFAULT_COUNTRY_CODE,
                "name": DEFAULT_COUNTRY_NAME,
                "cookie_value": LEGACY_COOKIE_VALUE,
            }
        ]

    code = selected_country_code(request)
    selected = next((item for item in countries if item["code"] == code), None)
    if selected is None:
        selected = next(
            (item for item in countries if item["code"] == DEFAULT_COUNTRY_CODE),
            countries[0],
        )

    return {
        "countries": countries,
        "selected_country_code": selected["code"],
        "selected_country_name": selected["name"],
        "country_cookie_value": selected["cookie_value"],
        "languages": LANGUAGES,
    }
