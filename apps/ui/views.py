import csv
import re
from collections import Counter
from datetime import datetime

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.db.models import ProtectedError, Q, RestrictedError
from django.http import FileResponse, HttpResponse, HttpResponseNotFound, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from clinics.models import Clinic, ClinicPerson, Person, PersonRole
from clinics.services import expected_sessions_for_clinics
from data_management.models import DataBatch
from geography.models import AdministrativeDivision, Country, Locality
from organizations.models import Organization
from plant_health.models import RawCase, ValidatedCase
from recommendations.models import CaseRecommendation
from terminology.models import HarmonizationChange, HarmonizationRun

from .context_processors import get_selected_country, ui_context
from .forms import ClinicForm, PersonForm

User = get_user_model()


def _is_admin(user):
    return bool(user.is_authenticated and (user.is_staff or user.is_superuser))


def _admin_protect(request, *, json_response=False):
    """Guard write-style endpoints so only staff/superuser admins may use them.

    Returns ``True`` for an allowed admin user. Anonymous visitors either get a
    redirect to the login page (HTML views) or a JSON 403 (fetch/AJAX endpoints).
    Authenticated non-admin users get an immediate ``PermissionDenied`` (403).
    """
    user = request.user
    if user.is_authenticated and (user.is_staff or user.is_superuser):
        return True
    if not user.is_authenticated:
        if json_response:
            return JsonResponse(
                {"error": "Administrator privileges are required."}, status=403
            )
        return redirect(f"{reverse('login')}?next={request.get_full_path()}")
    raise PermissionDenied("Administrator privileges are required to modify records.")


TOOLS_DIR = settings.BASE_DIR / "static" / "tools"
ANALYSIS_TOOL_FILENAME = "Clinic data analysis tool v3.xlsm"
VALIDATION_TOOL_FILENAME = "Validation tool v9b.xlsm"
DIAGNOSIS_SEPARATORS = re.compile(r"\s*(?:;|,|/|\band\b)\s*", re.IGNORECASE)


def _serve_tool(filename, description):
    tool_path = TOOLS_DIR / filename
    if not tool_path.is_file():
        return HttpResponseNotFound(
            f'{description} ("{filename}") has not been uploaded yet. '
            "Place the file in static/tools/ to enable this download.",
            content_type="text/plain; charset=utf-8",
        )
    return FileResponse(
        tool_path.open("rb"),
        as_attachment=True,
        filename=filename,
        content_type="application/vnd.ms-excel.sheet.macroEnabled.12",
    )


def _diagnosis_labels(case):
    raw_value = (case.diagnosis_raw or "").strip()
    labels = [
        part.strip()
        for part in DIAGNOSIS_SEPARATORS.split(raw_value)
        if part.strip()
    ] if raw_value else []
    if not labels and case.diagnosis_term_id:
        labels = [case.diagnosis_term.preferred_term]
    return labels


def _case_rows_for_country(country):
    """Validated records plus raw records that have no validated copy."""
    scope = Q(country=country) | Q(clinic__country=country)
    validated = (
        ValidatedCase.objects.filter(scope)
        .select_related("diagnosis_term", "crop_term", "clinic", "farmer")
    )
    raw_without_validated = (
        RawCase.objects.filter(scope, validated_copy__isnull=True)
        .select_related("diagnosis_term", "crop_term", "clinic", "farmer")
    )
    return list(validated) + list(raw_without_validated)


def _empty_stats():
    return {
        "total_clinics": 0,
        "active_clinics": 0,
        "total_queries": 0,
        "single_diagnosis": 0,
        "mixed_diagnosis": 0,
        "registered_personnel": 0,
        "follow_up_visits": 0,
        "factsheets_distributed": 0,
        "plant_doctors": 0,
        "female_farmer_share": 0,
        "crops_diagnosed": 0,
    }


def _build_stats(country, case_rows=None):
    clinics = Clinic.objects.filter(country=country)
    people = Person.objects.filter(country=country)
    if case_rows is None:
        case_rows = _case_rows_for_country(country)

    diagnosis_counts = [len(_diagnosis_labels(row)) for row in case_rows]
    # Prefer the exported value; fall back to the linked Farmer's stored gender.
    genders = [(row.effective_farmer_gender or "").strip().lower() for row in case_rows]
    female_values = {"female", "f", "woman"}
    known_genders = female_values | {"male", "m"}
    known_count = sum(1 for value in genders if value in known_genders)
    female_count = sum(1 for value in genders if value in female_values)

    crop_terms = {row.crop_term_id for row in case_rows if row.crop_term_id}
    crop_raw_names = {
        (row.crop_raw or "").strip().lower()
        for row in case_rows
        if (row.crop_raw or "").strip()
    }

    return {
        "total_clinics": clinics.count(),
        "active_clinics": clinics.filter(is_active=True).count(),
        "total_queries": len(case_rows),
        "single_diagnosis": sum(1 for count in diagnosis_counts if count == 1),
        "mixed_diagnosis": sum(1 for count in diagnosis_counts if count > 1),
        "registered_personnel": people.count(),
        "follow_up_visits": sum(1 for row in case_rows if row.field_visit_arranged),
        "factsheets_distributed": sum(1 for row in case_rows if row.factsheet_given),
        "plant_doctors": people.filter(
            roles__name__iexact="Plant Doctor", is_active=True
        ).distinct().count(),
        "female_farmer_share": (
            round(female_count * 100 / known_count, 1) if known_count else 0
        ),
        "crops_diagnosed": len(crop_terms) if crop_terms else len(crop_raw_names),
    }


def _crop_label(case):
    if case.crop_term_id:
        return case.crop_term.preferred_term
    return (case.crop_raw or "").strip()


def _top_crops(case_rows, limit=4):
    counts = Counter()
    for row in case_rows:
        label = _crop_label(row)
        if label:
            counts[label] += 1
    return [
        {"label": label, "count": count}
        for label, count in counts.most_common(limit)
    ]


def _top_diagnoses(case_rows, limit=5):
    counts = Counter()
    crops = {}
    for row in case_rows:
        crop = _crop_label(row) or "—"
        for label in _diagnosis_labels(row):
            counts[label] += 1
            crops.setdefault(label, crop)
    return [
        {"label": label, "crop": crops[label], "count": count}
        for label, count in counts.most_common(limit)
    ]


def _clinic_markers(country):
    rows = (
        Clinic.objects.filter(
            country=country,
            latitude__isnull=False,
            longitude__isnull=False,
        )
        .order_by("name")
        .values_list("code", "name", "latitude", "longitude")
    )
    return [
        {"code": code, "name": name, "lat": float(latitude), "lng": float(longitude)}
        for code, name, latitude, longitude in rows
    ]


@login_required
def dashboard(request):
    country = get_selected_country(request)
    if country is None:
        context = {"stats": _empty_stats(), "clinic_markers": []}
    else:
        context = {
            "stats": _build_stats(country),
            "clinic_markers": _clinic_markers(country),
        }
    return render(request, 'core/dashboard.html', context)


@login_required
def get_data_tools(request):
    return render(request, 'datatools/get_data_tools.html')


@login_required
def download_analysis_tool(request):
    return _serve_tool(ANALYSIS_TOOL_FILENAME, "The clinic data analysis tool")


@login_required
def download_validation_tool(request):
    return _serve_tool(VALIDATION_TOOL_FILENAME, "The validation tool")


@login_required
def explore_data(request):
    country = get_selected_country(request)
    context = ui_context(request)
    context["stats"] = _build_stats(country) if country else _empty_stats()
    return render(request, 'queries/explore_data.html', context)


@login_required
def explore_data_report(request):
    country = get_selected_country(request)
    if country is None:
        stats = _empty_stats()
        payload = {
            "country": {"code": "MW", "name": "Malawi"},
            **stats,
            "clinics": stats["total_clinics"],
            "top_crops": [],
            "top_diagnoses": [],
        }
    else:
        case_rows = _case_rows_for_country(country)
        stats = _build_stats(country, case_rows)
        payload = {
            "country": {"code": country.iso2.upper(), "name": country.name},
            **stats,
            "clinics": stats["total_clinics"],
            "top_crops": _top_crops(case_rows),
            "top_diagnoses": _top_diagnoses(case_rows),
        }
    return JsonResponse(payload)


# ---------------------------------------------------------------------------
# Advanced analysis — server-computed aggregates and exports
# ---------------------------------------------------------------------------

ANALYSIS_VALIDATION_ORDER = ("accepted", "caution", "rejected", "unvalidated")
ANALYSIS_VALIDATION_LABELS = {
    "accepted": "Accepted",
    "caution": "Accepted With Caution",
    "rejected": "Rejected",
    "unvalidated": "Not yet validated",
}
# Raw fields that must be harmonized before a validated record counts as fully
# accepted. This maps the UI's validation outcomes onto existing model state
# without adding new columns.
ANALYSIS_HARMONIZATION_FIELDS = (
    ("crop_raw", "crop_term"),
    ("diagnosis_raw", "diagnosis_term"),
    ("problem_type_raw", "problem_type_term"),
    ("symptoms_raw", "symptoms_term"),
    ("part_affected_raw", "part_affected_term"),
)
ANALYSIS_KPI_LABELS = (
    ("clinics_with_data", "Number of clinics with submitted data"),
    ("sessions", "Number of clinic sessions run"),
    ("total_queries", "Total number of queries"),
    ("single_diagnosis", "Single diagnosis queries"),
    ("mixed_diagnosis", "Mixed diagnosis queries"),
    ("female_queries", "Number of female queries"),
    ("male_queries", "Number of male queries"),
    ("samples_sent", "Number of samples sent"),
    ("factsheets_given", "Number of factsheets given"),
    ("farm_visits", "Number of farm visits"),
)
ANALYSIS_MONTH_ABBR = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
ANALYSIS_SAMPLE_LIMIT = 5000


def _analysis_bucket(case):
    """Map a case record onto the analysis UI's validation outcomes.

    accepted    -> active ValidatedCase whose raw fields are fully harmonized
    caution     -> active ValidatedCase still awaiting some harmonization
    rejected    -> inactive ValidatedCase
    unvalidated -> RawCase with no validated copy
    """
    if isinstance(case, ValidatedCase):
        if not case.is_active:
            return "rejected"
        for raw_field, term_field in ANALYSIS_HARMONIZATION_FIELDS:
            if (getattr(case, raw_field) or "").strip() and getattr(
                case, f"{term_field}_id"
            ) is None:
                return "caution"
        return "accepted"
    return "unvalidated"


def _analysis_clinic_label(case):
    if case.clinic_id:
        return case.clinic.code
    return (case.clinic_code_raw or "").strip() or "(unknown)"


def _analysis_clinic_ids(country, rows):
    """Resolve case rows to clinics by FK or by exported clinic code."""
    clinic_ids = set()
    codes = set()
    for row in rows:
        if row.clinic_id:
            clinic_ids.add(row.clinic_id)
        else:
            code = (row.clinic_code_raw or "").strip()
            if code:
                codes.add(code)
    if codes:
        clinic_ids.update(
            Clinic.objects.filter(country=country, code__in=codes).values_list(
                "id", flat=True
            )
        )
    return clinic_ids


def _analysis_doctor_label(case):
    if case.plant_doctor_id:
        return case.plant_doctor.full_name
    return (case.plant_doctor_name_raw or "").strip() or "-"


def _analysis_gender(case):
    value = (case.farmer_gender_raw or "").strip().lower()
    if value in {"female", "f", "woman"}:
        return "female"
    if value in {"male", "m", "man"}:
        return "male"
    return "unrecorded"


def _analysis_clinic_options(country):
    clinics = (
        Clinic.objects.filter(country=country)
        .select_related("division_1", "division_2", "nearest_town")
        .order_by("code")
    )
    options = []
    for clinic in clinics:
        location = ""
        if clinic.division_2_id:
            location = clinic.division_2.name
        elif clinic.division_1_id:
            location = clinic.division_1.name
        elif clinic.nearest_town_id:
            location = clinic.nearest_town.name
        options.append(
            {
                "code": clinic.code,
                "name": clinic.name,
                "location": location or clinic.name,
                "is_active": clinic.is_active,
            }
        )
    return options


def _analysis_filter_values(request):
    def _multi(*keys):
        values = []
        for key in keys:
            for raw in request.GET.getlist(key):
                values.extend(
                    part.strip() for part in raw.split(",") if part.strip()
                )
        return values

    clinic_codes = _multi("clinic", "clinics", "clinicCodes")
    raw_validation = _multi("validation", "validationOutcome", "outcomes")
    if "none" in raw_validation:
        selected_validation = []
    elif raw_validation:
        selected_validation = [
            value
            for value in ANALYSIS_VALIDATION_ORDER
            if value in raw_validation
        ]
    else:
        selected_validation = list(ANALYSIS_VALIDATION_ORDER)

    date_mode = (
        "all"
        if (request.GET.get("date_filter") or "range").strip().lower() == "all"
        else "range"
    )
    return {
        "clinic_codes": clinic_codes,
        "selected_validation": selected_validation,
        "date_mode": date_mode,
        "from_date": _parse_report_date(
            request.GET.get("filterFromDate") or request.GET.get("FromDate")
        ),
        "to_date": _parse_report_date(
            request.GET.get("filterToDate") or request.GET.get("ToDate")
        ),
    }


def _analysis_recommendation_pairs(rows):
    """Return (case, CaseRecommendation) pairs for the filtered case rows."""
    model_ids = {}
    for row in rows:
        model_ids.setdefault(type(row), []).append(row.pk)
    if not model_ids:
        return []

    content_types = {}
    query = Q()
    for model, ids in model_ids.items():
        content_type = ContentType.objects.get_for_model(model)
        content_types[content_type.id] = model
        query |= Q(case_content_type=content_type, case_object_id__in=ids)

    case_lookup = {}
    for row in rows:
        content_type = ContentType.objects.get_for_model(type(row))
        case_lookup[(content_type.id, row.pk)] = row

    pairs = []
    for recommendation in CaseRecommendation.objects.filter(query).select_related(
        "recommendation_type"
    ):
        case = case_lookup.get(
            (recommendation.case_content_type_id, recommendation.case_object_id)
        )
        if case is not None:
            pairs.append((case, recommendation))
    return pairs


def _analysis_dataset(request, country):
    filters = _analysis_filter_values(request)

    base_rows = _case_rows_for_country(country)
    if filters["clinic_codes"]:
        wanted = set(filters["clinic_codes"])
        base_rows = [
            row for row in base_rows if _analysis_clinic_label(row) in wanted
        ]
    if filters["date_mode"] != "all":
        if filters["from_date"]:
            base_rows = [
                row
                for row in base_rows
                if row.date_recorded and row.date_recorded >= filters["from_date"]
            ]
        if filters["to_date"]:
            base_rows = [
                row
                for row in base_rows
                if row.date_recorded and row.date_recorded <= filters["to_date"]
            ]

    validation_counts = Counter(_analysis_bucket(row) for row in base_rows)
    selected_validation = filters["selected_validation"]
    rows = [
        row for row in base_rows if _analysis_bucket(row) in selected_validation
    ]

    # --- KPIs -------------------------------------------------------------
    diagnosis_lengths = [len(_diagnosis_labels(row)) for row in rows]
    genders = Counter(_analysis_gender(row) for row in rows)
    clinics_with_data = {_analysis_clinic_label(row) for row in rows}
    sessions = {
        (_analysis_clinic_label(row), row.date_recorded)
        for row in rows
        if row.date_recorded is not None
    }
    recorded_dates = [row.date_recorded for row in rows if row.date_recorded is not None]
    expected_sessions = expected_sessions_for_clinics(
        _analysis_clinic_ids(country, rows),
        min(recorded_dates) if recorded_dates else None,
        max(recorded_dates) if recorded_dates else None,
    )
    kpis = {
        "clinics_with_data": len(clinics_with_data),
        "sessions": len(sessions),
        "expected_sessions": expected_sessions,
        "sessions_coverage": (
            round(len(sessions) * 100 / expected_sessions, 1)
            if expected_sessions
            else 0
        ),
        "total_queries": len(rows),
        "single_diagnosis": sum(1 for count in diagnosis_lengths if count == 1),
        "mixed_diagnosis": sum(1 for count in diagnosis_lengths if count > 1),
        "female_queries": genders["female"],
        "male_queries": genders["male"],
        "samples_sent": sum(1 for row in rows if row.sample_sent_to_lab),
        "factsheets_given": sum(1 for row in rows if row.factsheet_given),
        "farm_visits": sum(1 for row in rows if row.field_visit_arranged),
    }

    # --- Queries over time ------------------------------------------------
    month_counts = {}
    for row in rows:
        if row.date_recorded is None:
            continue
        key = (row.date_recorded.year, row.date_recorded.month)
        month_counts.setdefault(key, Counter())[_analysis_gender(row)] += 1
    month_keys = sorted(month_counts)[-13:]
    time_labels = [
        f"{ANALYSIS_MONTH_ABBR[month]} {year}" for year, month in month_keys
    ]
    time_datasets = [
        {
            "label": label,
            "data": [month_counts.get(key, Counter()).get(bucket, 0) for key in month_keys],
        }
        for label, bucket in (
            ("Males", "male"),
            ("Females", "female"),
            ("Unrecorded", "unrecorded"),
        )
    ]

    # --- Crops ------------------------------------------------------------
    crop_counts = Counter()
    crop_gender = {}
    crop_diagnoses = {}
    for row in rows:
        crop = _crop_label(row)
        if not crop:
            continue
        crop_counts[crop] += 1
        crop_gender.setdefault(crop, Counter())[_analysis_gender(row)] += 1
        for label in _diagnosis_labels(row):
            crop_diagnoses.setdefault(crop, Counter())[label] += 1

    crop_keys = [crop for crop, _ in crop_counts.most_common(5)]
    crop_datasets = [
        {
            "label": label,
            "data": [crop_gender.get(crop, Counter()).get(bucket, 0) for crop in crop_keys],
        }
        for label, bucket in (
            ("Males", "male"),
            ("Females", "female"),
            ("Unrecorded", "unrecorded"),
        )
    ]
    top_crops_detail = [
        {
            "crop": crop,
            "count": count,
            "diagnoses": [
                {"label": label, "count": value}
                for label, value in crop_diagnoses.get(crop, Counter()).most_common(3)
            ],
        }
        for crop, count in crop_counts.most_common(9)
    ]

    # --- Recommendations --------------------------------------------------
    pairs = _analysis_recommendation_pairs(rows)
    recommendation_counts = Counter(
        recommendation.recommendation_type.preferred_term
        for _, recommendation in pairs
    )
    recommendation_labels = [
        label for label, _ in recommendation_counts.most_common(9)
    ]
    recommendation_values = [
        recommendation_counts[label] for label in recommendation_labels
    ]
    recommendations_by_case = {}
    for case, recommendation in pairs:
        key = (type(case).__name__, case.pk)
        recommendations_by_case.setdefault(key, []).append(
            recommendation.recommendation_type.preferred_term
        )

    # --- Biotic diagnosis vs recommendation type --------------------------
    diagnosis_recommendations = {}
    for case, recommendation in pairs:
        for diagnosis in _diagnosis_labels(case) or ["(undiagnosed)"]:
            diagnosis_recommendations.setdefault(diagnosis, Counter())[
                recommendation.recommendation_type.preferred_term
            ] += 1
    diagnosis_totals = Counter(
        {label: sum(counts.values()) for label, counts in diagnosis_recommendations.items()}
    )
    biotic_labels = [label for label, _ in diagnosis_totals.most_common(5)]
    biotic_datasets = [
        {
            "label": label,
            "data": [
                diagnosis_recommendations.get(diagnosis, Counter()).get(label, 0)
                for diagnosis in biotic_labels
            ],
        }
        for label in recommendation_labels[:4]
    ]

    # --- Presentation -----------------------------------------------------
    if filters["date_mode"] == "all":
        summary_text = f"{len(rows):,} records across all dates"
    else:
        from_text = (
            filters["from_date"].strftime("%d-%m-%Y")
            if filters["from_date"]
            else "earliest record"
        )
        to_text = (
            filters["to_date"].strftime("%d-%m-%Y")
            if filters["to_date"]
            else "latest record"
        )
        summary_text = f"{len(rows):,} records from {from_text} to {to_text}"

    payload = {
        "country": {"code": country.iso2.upper(), "name": country.name},
        "filters": {
            "date_mode": filters["date_mode"],
            "from_date": (
                filters["from_date"].strftime("%d-%m-%Y")
                if filters["from_date"]
                else ""
            ),
            "to_date": (
                filters["to_date"].strftime("%d-%m-%Y")
                if filters["to_date"]
                else ""
            ),
            "clinics": filters["clinic_codes"],
            "validation": selected_validation,
        },
        "summary_text": summary_text,
        "kpis": kpis,
        "validation": {
            "counts": {
                bucket: validation_counts.get(bucket, 0)
                for bucket in ANALYSIS_VALIDATION_ORDER
            },
            "selected": selected_validation,
            "total": len(base_rows),
        },
        "charts": {
            "queries_over_time": {"labels": time_labels, "datasets": time_datasets},
            "top_crops": {"labels": crop_keys, "datasets": crop_datasets},
            "recommendations": {
                "labels": recommendation_labels,
                "values": recommendation_values,
            },
            "biotic_diagnosis": {
                "labels": biotic_labels,
                "datasets": biotic_datasets,
            },
        },
        "top_crops_detail": top_crops_detail,
        "record_count": len(rows),
    }
    return {
        "payload": payload,
        "rows": rows,
        "filters": filters,
        "recommendations_by_case": recommendations_by_case,
    }


def _empty_analysis_payload():
    return {
        "country": {"code": "", "name": ""},
        "filters": {
            "date_mode": "range",
            "from_date": "",
            "to_date": "",
            "clinics": [],
            "validation": list(ANALYSIS_VALIDATION_ORDER),
        },
        "summary_text": "0 records",
        "kpis": {key: 0 for key, _ in ANALYSIS_KPI_LABELS},
        "validation": {
            "counts": {bucket: 0 for bucket in ANALYSIS_VALIDATION_ORDER},
            "selected": list(ANALYSIS_VALIDATION_ORDER),
            "total": 0,
        },
        "charts": {
            "queries_over_time": {"labels": [], "datasets": []},
            "top_crops": {"labels": [], "datasets": []},
            "recommendations": {"labels": [], "values": []},
            "biotic_diagnosis": {"labels": [], "datasets": []},
        },
        "top_crops_detail": [],
        "record_count": 0,
    }


@login_required
def advanced_analysis(request):
    country = get_selected_country(request)
    context = ui_context(request)
    if country is None:
        context["clinics"] = []
        context["analysis_data"] = _empty_analysis_payload()
    else:
        dataset = _analysis_dataset(request, country)
        context["clinics"] = _analysis_clinic_options(country)
        context["analysis_data"] = dataset["payload"]
    return render(request, "queries/advanced_analysis.html", context)


@login_required
def analysis_update(request):
    country = get_selected_country(request)
    if country is None:
        return JsonResponse(
            {"error": "No country is configured."}, status=404
        )
    return JsonResponse(_analysis_dataset(request, country)["payload"])


@login_required
def analysis_export(request):
    country = get_selected_country(request)
    if country is None:
        return HttpResponse(
            "No country is configured.",
            status=404,
            content_type="text/plain; charset=utf-8",
        )

    dataset = _analysis_dataset(request, country)
    payload = dataset["payload"]
    rows = dataset["rows"]
    recommendations_by_case = dataset["recommendations_by_case"]

    export_format = (request.GET.get("exportFormat") or "csv").strip().lower()
    if export_format not in ("csv", "tsv"):
        export_format = "csv"
    delimiter = "\t" if export_format == "tsv" else ","

    export_scope = (request.GET.get("exportScope") or "summary").strip().lower()
    if export_scope not in ("summary", "sample"):
        export_scope = "summary"

    content_type = (
        "text/tab-separated-values; charset=utf-8"
        if export_format == "tsv"
        else "text/csv; charset=utf-8"
    )
    response = HttpResponse(content_type=content_type)
    filename = (
        f"poms_{country.iso2.lower()}_analysis_{export_scope}.{export_format}"
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    writer = csv.writer(response, delimiter=delimiter)

    if export_scope == "summary":
        writer.writerow(["Metric", "Value"])
        writer.writerow(["Country", payload["country"]["name"]])
        writer.writerow(["Scope", payload["summary_text"]])
        writer.writerow([
            "Clinics",
            ", ".join(payload["filters"]["clinics"]) or "All clinics",
        ])
        writer.writerow([
            "Validation outcomes",
            ", ".join(
                ANALYSIS_VALIDATION_LABELS[bucket]
                for bucket in payload["filters"]["validation"]
            )
            or "None",
        ])
        writer.writerow([])
        writer.writerow(["Quick stats", "Value"])
        for key, label in ANALYSIS_KPI_LABELS:
            writer.writerow([label, payload["kpis"][key]])
        writer.writerow([])
        writer.writerow(["Validation outcome", "Records"])
        for bucket in ANALYSIS_VALIDATION_ORDER:
            writer.writerow([
                ANALYSIS_VALIDATION_LABELS[bucket],
                payload["validation"]["counts"].get(bucket, 0),
            ])
        writer.writerow([])
        writer.writerow(["Crop", "Reports", "Top diagnosis", "Diagnosis reports"])
        for item in payload["top_crops_detail"]:
            if item["diagnoses"]:
                for diagnosis in item["diagnoses"]:
                    writer.writerow([
                        item["crop"],
                        item["count"],
                        diagnosis["label"],
                        diagnosis["count"],
                    ])
            else:
                writer.writerow([item["crop"], item["count"], "", ""])
        writer.writerow([])
        writer.writerow(["Recommendation type", "Count"])
        for label, value in zip(
            payload["charts"]["recommendations"]["labels"],
            payload["charts"]["recommendations"]["values"],
        ):
            writer.writerow([label, value])
    else:
        writer.writerow([
            "Date",
            "Clinic code",
            "Plant doctor",
            "Farmer gender",
            "Crop",
            "Diagnosis",
            "Validation outcome",
            "Samples sent",
            "Factsheet given",
            "Farm visit",
            "Recommendations",
        ])
        for row in rows[:ANALYSIS_SAMPLE_LIMIT]:
            recommendations = recommendations_by_case.get(
                (type(row).__name__, row.pk), []
            )
            writer.writerow([
                row.date_recorded.strftime("%d-%m-%Y") if row.date_recorded else "",
                _analysis_clinic_label(row),
                _analysis_doctor_label(row),
                _analysis_gender(row).title(),
                _crop_label(row),
                "; ".join(_diagnosis_labels(row)),
                ANALYSIS_VALIDATION_LABELS[_analysis_bucket(row)],
                "Yes" if row.sample_sent_to_lab else "No",
                "Yes" if row.factsheet_given else "No",
                "Yes" if row.field_visit_arranged else "No",
                "; ".join(recommendations),
            ])
        if len(rows) > ANALYSIS_SAMPLE_LIMIT:
            writer.writerow([
                f"Truncated to {ANALYSIS_SAMPLE_LIMIT:,} of {len(rows):,} records."
            ])

    return response


# ---------------------------------------------------------------------------
# People — database-backed CRUD
# ---------------------------------------------------------------------------

PERSON_EXPORT_HEADERS = [
    "Country",
    "Given names",
    "Family names",
    "Gender",
    "Role(s)",
    "Organization",
    "Clinic",
    "Email",
    "Telephone",
    "Active",
]


def _person_queryset():
    return Person.objects.select_related(
        "country",
        "organization",
        "workplace_division_1",
        "workplace_division_2",
        "workplace_division_3",
        "workplace_locality",
    ).prefetch_related("roles", "clinic_links__clinic")


def _person_role_names(person):
    return [role.name for role in person.roles.all()]


def _person_clinic_names(person):
    return [
        link.clinic.name
        for link in person.clinic_links.all()
        if link.clinic_id and link.is_active
    ]


def _person_row(person):
    roles = _person_role_names(person)
    clinics = _person_clinic_names(person)
    return {
        "id": person.pk,
        "country": person.country.name if person.country_id else "-",
        "given_names": person.given_names,
        "family_names": person.family_names,
        "full_name": person.full_name,
        "gender": person.gender,
        "gender_display": person.get_gender_display() if person.gender else "-",
        "education": person.education_level,
        "education_display": (
            person.get_education_level_display() if person.education_level else "-"
        ),
        "roles": ", ".join(roles) if roles else "-",
        "role_list": roles,
        "organization": person.organization.name if person.organization_id else "-",
        "clinics": clinics,
        "clinic": ", ".join(clinics) if clinics else "-",
        "email": person.email or "",
        "telephone": person.telephone or "",
        "alternative_telephone": person.alternative_telephone or "",
        "workplace_division_1": (
            person.workplace_division_1.name if person.workplace_division_1_id else "-"
        ),
        "workplace_division_2": (
            person.workplace_division_2.name if person.workplace_division_2_id else "-"
        ),
        "workplace_division_3": (
            person.workplace_division_3.name if person.workplace_division_3_id else "-"
        ),
        "workplace_locality": (
            person.workplace_locality.name if person.workplace_locality_id else "-"
        ),
        "active": person.is_active,
    }


def _filtered_people(request):
    queryset = _person_queryset().order_by("family_names", "given_names")

    query = (request.GET.get("q") or request.GET.get("search") or "").strip()
    search_mode = (request.GET.get("search_mode") or "name").lower()
    if query:
        if search_mode == "role":
            queryset = queryset.filter(roles__name__icontains=query)
        else:
            queryset = queryset.filter(
                Q(given_names__icontains=query) | Q(family_names__icontains=query)
            )

    country_code = (request.GET.get("country") or "").strip().upper()
    if country_code:
        queryset = queryset.filter(country__iso2__iexact=country_code)

    active_filter = (request.GET.get("active") or "all").lower()
    if active_filter == "active":
        queryset = queryset.filter(is_active=True)
    elif active_filter == "inactive":
        queryset = queryset.filter(is_active=False)

    return queryset.distinct()


def _person_filter_context(request):
    return {
        "search_query": (request.GET.get("q") or request.GET.get("search") or "").strip(),
        "search_mode": (request.GET.get("search_mode") or "name").lower(),
        "country_filter": (request.GET.get("country") or "").strip().upper(),
        "active_filter": (request.GET.get("active") or "all").lower(),
    }


def _person_form_context(request, form, person=None):
    context = ui_context(request)
    context.update(
        {
            "form": form,
            "person": _person_row(person) if person else None,
            "person_object": person,
            "is_edit": person is not None,
            "form_countries": [
                {
                    "pk": country.pk,
                    "code": country.iso2.upper(),
                    "name": country.name,
                }
                for country in Country.objects.filter(is_active=True)
            ],
        }
    )
    return context


def _save_person_form(request, form):
    """Persist a valid person form and maintain the optional clinic link."""
    person = form.save(commit=False)
    try:
        person.full_clean()
        person.save()
        form.save_m2m()
    except ValidationError as exc:
        message_dict = getattr(exc, "message_dict", None)
        if message_dict:
            for field, errors in message_dict.items():
                for error in errors:
                    form.add_error(field if field in form.fields else None, error)
        else:
            form.add_error(None, "; ".join(getattr(exc, "messages", [str(exc)])))
        return None

    clinic = form.cleaned_data.get("clinic")
    if clinic is not None:
        link, _ = ClinicPerson.objects.get_or_create(clinic=clinic, person=person)
        link.is_active = True
        link.save()
        link.roles.set(person.roles.all())

    return person


@login_required
def people_list(request):
    rows = [_person_row(person) for person in _filtered_people(request)]
    context = ui_context(request)
    context.update(
        {
            "people": rows,
            "person_count": len(rows),
            "active_count": sum(1 for row in rows if row["active"]),
        }
    )
    context.update(_person_filter_context(request))
    return render(request, "people/person_list.html", context)


@login_required
def person_check_names(request):
    """Server-side similar-name check used by the add/edit page."""
    gate = _admin_protect(request, json_response=True)
    if gate is not True:
        return gate
    given = (request.GET.get("given") or request.GET.get("given_names") or "").strip()
    family = (request.GET.get("family") or request.GET.get("family_names") or "").strip()
    country_param = (request.GET.get("country") or "").strip()
    exclude_raw = str(request.GET.get("exclude") or "")
    exclude_pk = int(exclude_raw) if exclude_raw.isdigit() else None

    queryset = _person_queryset()
    if country_param:
        if country_param.isdigit():
            queryset = queryset.filter(country_id=int(country_param))
        else:
            queryset = queryset.filter(country__iso2__iexact=country_param)
    if exclude_pk:
        queryset = queryset.exclude(pk=exclude_pk)

    name_query = Q()
    if given:
        name_query |= Q(given_names__icontains=given)
    if family:
        name_query |= Q(family_names__icontains=family)

    if given or family:
        matches = list(queryset.filter(name_query).distinct()[:20])
    else:
        matches = []

    if matches:
        message = "Similar people were found."
    elif given or family:
        message = "No similar people found."
    else:
        message = "Enter a name to check."

    return JsonResponse(
        {
            "given": given,
            "family": family,
            "count": len(matches),
            "message": message,
            "matches": [
                {
                    "id": person.pk,
                    "given_names": person.given_names,
                    "family_names": person.family_names,
                    "organization": (
                        person.organization.name if person.organization_id else ""
                    ),
                    "roles": ", ".join(_person_role_names(person)),
                    "active": person.is_active,
                    "detail_url": reverse("person_detail", args=[person.pk]),
                }
                for person in matches
            ],
        }
    )


@login_required
def person_detail(request, pk):
    person = get_object_or_404(_person_queryset(), pk=pk)
    return render(
        request,
        "people/person_detail.html",
        {"person": _person_row(person), "person_object": person},
    )


@login_required
def person_add(request):
    gate = _admin_protect(request)
    if gate is not True:
        return gate
    if request.method == "POST":
        form = PersonForm(request.POST)
        if form.is_valid():
            person = _save_person_form(request, form)
            if person is not None:
                messages.success(request, f"{person.full_name} was created.")
                return redirect("person_detail", pk=person.pk)
    else:
        initial = {"is_active": True}
        selected_country = get_selected_country(request)
        if selected_country:
            initial["country"] = selected_country.pk
        form = PersonForm(initial=initial)
    return render(request, "people/person_add.html", _person_form_context(request, form))


@login_required
def person_update(request, pk):
    gate = _admin_protect(request)
    if gate is not True:
        return gate
    person = get_object_or_404(_person_queryset(), pk=pk)
    if request.method == "POST":
        form = PersonForm(request.POST, instance=person)
        if form.is_valid():
            saved = _save_person_form(request, form)
            if saved is not None:
                messages.success(request, f"{saved.full_name} was updated.")
                return redirect("person_detail", pk=saved.pk)
    else:
        initial = {}
        active_link = person.clinic_links.filter(is_active=True).first()
        if active_link:
            initial["clinic"] = active_link.clinic_id
        form = PersonForm(instance=person, initial=initial)
    return render(
        request, "people/person_add.html", _person_form_context(request, form, person)
    )


@login_required
def person_delete(request, pk):
    """Prefer a soft delete (is_active=False) so PROTECT relations stay intact."""
    gate = _admin_protect(request)
    if gate is not True:
        return gate
    person = get_object_or_404(Person, pk=pk)
    if request.method == "POST":
        if person.is_active:
            person.is_active = False
            person.save(update_fields=["is_active", "updated_at"])
            messages.success(request, f"{person.full_name} was deactivated.")
        else:
            messages.info(request, f"{person.full_name} is already inactive.")
        return redirect("people_list")
    return redirect("person_detail", pk=pk)


@login_required
def people_export(request):
    rows = [_person_row(person) for person in _filtered_people(request)]
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="people.csv"'
    writer = csv.writer(response)
    writer.writerow(PERSON_EXPORT_HEADERS)
    for row in rows:
        writer.writerow(
            [
                row["country"],
                row["given_names"],
                row["family_names"],
                row["gender_display"],
                row["roles"],
                row["organization"],
                row["clinic"],
                row["email"],
                row["telephone"],
                "Yes" if row["active"] else "No",
            ]
        )
    return response


# ---------------------------------------------------------------------------
# Clinics — database-backed CRUD
# ---------------------------------------------------------------------------

CLINIC_EXPORT_HEADERS = [
    "Code",
    "Plant clinic name",
    "Country",
    "Place",
    "Date established",
    "Active",
    "Status",
    "Latitude",
    "Longitude",
    "Intended frequency",
    "Workplace address",
]


def _clinic_queryset():
    return Clinic.objects.select_related(
        "country", "division_1", "division_2", "division_3", "nearest_town"
    )


def _clinic_place(clinic):
    """A short human-readable location for the clinic list."""
    for value in (clinic.division_2, clinic.division_3, clinic.nearest_town):
        if value:
            return str(value)
    address = (clinic.workplace_address or "").strip()
    return address.splitlines()[0] if address else "-"


def _clinic_status(clinic):
    has_location = any(
        (
            clinic.division_1_id,
            clinic.division_2_id,
            clinic.division_3_id,
            clinic.nearest_town_id,
        )
    ) or bool((clinic.workplace_address or "").strip())
    complete = bool(clinic.code and clinic.name and clinic.country_id and has_location)
    return "Complete" if complete else "Incomplete"


def _clinic_row(clinic):
    """Serializable representation shared by the list, detail and CSV views."""
    return {
        "id": clinic.pk,
        "code": clinic.code,
        "name": clinic.name,
        "country": clinic.country.name if clinic.country_id else "-",
        "place": _clinic_place(clinic),
        "date_established": "-",
        "active": clinic.is_active,
        "status": _clinic_status(clinic),
        "latitude": clinic.latitude,
        "longitude": clinic.longitude,
        "intended_frequency": (
            clinic.get_intended_frequency_display() if clinic.intended_frequency else "-"
        ),
        "workplace_address": clinic.workplace_address or "",
    }


def _filtered_clinics(request):
    queryset = _clinic_queryset().order_by("name")

    query = (request.GET.get("q") or request.GET.get("search") or "").strip()
    search_mode = (request.GET.get("search_mode") or "location").lower()
    if query:
        if search_mode == "code":
            queryset = queryset.filter(code__icontains=query)
        else:
            queryset = queryset.filter(
                Q(name__icontains=query)
                | Q(code__icontains=query)
                | Q(workplace_address__icontains=query)
                | Q(division_2__name__icontains=query)
                | Q(division_3__name__icontains=query)
                | Q(nearest_town__name__icontains=query)
            )

    country_code = (request.GET.get("country") or "").strip().upper()
    if country_code:
        queryset = queryset.filter(country__iso2__iexact=country_code)

    active_filter = (request.GET.get("active") or "all").lower()
    if active_filter == "active":
        queryset = queryset.filter(is_active=True)
    elif active_filter == "inactive":
        queryset = queryset.filter(is_active=False)

    return queryset


def _filter_context(request):
    return {
        "search_query": (request.GET.get("q") or request.GET.get("search") or "").strip(),
        "search_mode": (request.GET.get("search_mode") or "location").lower(),
        "country_filter": (request.GET.get("country") or "").strip().upper(),
        "active_filter": (request.GET.get("active") or "all").lower(),
    }


def _clinic_form_context(request, form, clinic=None):
    context = ui_context(request)
    context.update(
        {
            "form": form,
            "clinic": _clinic_row(clinic) if clinic else None,
            "clinic_object": clinic,
            "is_edit": clinic is not None,
            "form_countries": [
                {
                    "pk": country.pk,
                    "code": country.iso2.upper(),
                    "name": country.name,
                }
                for country in Country.objects.filter(is_active=True)
            ],
            "divisions": [
                {
                    "pk": division.pk,
                    "name": division.name,
                    "level": division.level,
                    "country_code": (
                        division.country.iso2.upper() if division.country_id else ""
                    ),
                }
                for division in AdministrativeDivision.objects.select_related(
                    "country"
                ).order_by("level", "name")
            ],
            "localities": [
                {
                    "pk": locality.pk,
                    "name": locality.name,
                    "country_code": (
                        locality.country.iso2.upper() if locality.country_id else ""
                    ),
                }
                for locality in Locality.objects.select_related("country").order_by("name")
            ],
        }
    )
    return context


def _save_clinic_form(request, form):
    """Persist a valid form, reporting model-level validation errors safely."""
    clinic = form.save(commit=False)
    if request.user.is_authenticated and clinic.created_by_id is None:
        clinic.created_by = request.user
    try:
        clinic.full_clean()
        clinic.save()
        form.save_m2m()
    except ValidationError as exc:
        message_dict = getattr(exc, "message_dict", None)
        if message_dict:
            for field, errors in message_dict.items():
                for error in errors:
                    form.add_error(field if field in form.fields else None, error)
        else:
            form.add_error(None, "; ".join(getattr(exc, "messages", [str(exc)])))
        return None
    return clinic


@login_required
def clinics_list(request):
    rows = [_clinic_row(clinic) for clinic in _filtered_clinics(request)]
    context = ui_context(request)
    context.update(
        {
            "clinics": rows,
            "clinic_count": len(rows),
            "active_count": sum(1 for row in rows if row["active"]),
        }
    )
    context.update(_filter_context(request))
    return render(request, "clinics/clinic_list.html", context)


@login_required
def clinic_check_code(request):
    """Server-side duplicate check used by the add/edit page."""
    gate = _admin_protect(request, json_response=True)
    if gate is not True:
        return gate
    code = (request.GET.get("code") or "").strip().upper()
    exclude_raw = str(request.GET.get("exclude") or "")
    exclude_pk = int(exclude_raw) if exclude_raw.isdigit() else None

    matches = _clinic_queryset().filter(code__iexact=code) if code else Clinic.objects.none()
    if exclude_pk:
        matches = matches.exclude(pk=exclude_pk)
    match = matches.first()

    if match:
        message = "A clinic with this code already exists."
    elif code:
        message = "This clinic code is available."
    else:
        message = "Enter a clinic code to check."

    return JsonResponse(
        {
            "code": code,
            "exists": match is not None,
            "available": bool(code) and match is None,
            "message": message,
            "clinic": _clinic_row(match) if match else None,
        }
    )


@login_required
def clinic_detail(request, pk):
    clinic = get_object_or_404(_clinic_queryset(), pk=pk)
    return render(
        request,
        "clinics/clinic_detail.html",
        {"clinic": _clinic_row(clinic), "clinic_object": clinic},
    )


@login_required
def clinic_add(request):
    gate = _admin_protect(request)
    if gate is not True:
        return gate
    if request.method == "POST":
        form = ClinicForm(request.POST)
        if form.is_valid():
            clinic = _save_clinic_form(request, form)
            if clinic is not None:
                messages.success(request, f"Clinic {clinic.code} was created.")
                return redirect("clinic_detail", pk=clinic.pk)
    else:
        initial = {"is_active": True}
        selected_country = get_selected_country(request)
        if selected_country:
            initial["country"] = selected_country.pk
        form = ClinicForm(initial=initial)
    return render(request, "clinics/clinic_add.html", _clinic_form_context(request, form))


@login_required
def clinic_update(request, pk):
    gate = _admin_protect(request)
    if gate is not True:
        return gate
    clinic = get_object_or_404(_clinic_queryset(), pk=pk)
    if request.method == "POST":
        form = ClinicForm(request.POST, instance=clinic)
        if form.is_valid():
            saved = _save_clinic_form(request, form)
            if saved is not None:
                messages.success(request, f"Clinic {saved.code} was updated.")
                return redirect("clinic_detail", pk=saved.pk)
    else:
        form = ClinicForm(instance=clinic)
    return render(
        request, "clinics/clinic_add.html", _clinic_form_context(request, form, clinic)
    )


@login_required
def clinic_delete(request, pk):
    gate = _admin_protect(request)
    if gate is not True:
        return gate
    clinic = get_object_or_404(Clinic, pk=pk)
    if request.method == "POST":
        code = clinic.code
        try:
            clinic.delete()
        except (ProtectedError, RestrictedError, IntegrityError):
            messages.error(
                request,
                f"Clinic {code} could not be deleted because it is linked to existing "
                "records (for example case data). Reassign or remove those records first.",
            )
        else:
            messages.success(request, f"Clinic {code} was deleted.")
        return redirect("clinics_list")
    return redirect("clinic_detail", pk=pk)


@login_required
def clinics_export(request):
    rows = [_clinic_row(clinic) for clinic in _filtered_clinics(request)]
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="clinics.csv"'
    writer = csv.writer(response)
    writer.writerow(CLINIC_EXPORT_HEADERS)
    for row in rows:
        writer.writerow(
            [
                row["code"],
                row["name"],
                row["country"],
                row["place"],
                row["date_established"],
                "Yes" if row["active"] else "No",
                row["status"],
                row["latitude"] if row["latitude"] is not None else "",
                row["longitude"] if row["longitude"] is not None else "",
                row["intended_frequency"],
                row["workplace_address"],
            ]
        )
    return response


# ---------------------------------------------------------------------------
# Reports — JSON previews and CSV downloads
# ---------------------------------------------------------------------------

# The report UI uses the legacy PWM/PWC/PWD record types. Without a schema
# change these map onto DataBatch.SourceType values.
BATCH_TYPE_SOURCE_MAP = {
    "PWM": ("api",),
    "PWC": ("csv",),
    "PWD": ("excel",),
    "EXCEL": ("excel",),
    "CSV": ("csv",),
    "API": ("api",),
    "MANUAL": ("manual",),
    "OTHER": ("other",),
}

HARMONIZATION_PENDING_FIELDS = [
    ("crop_raw", "crop_term"),
    ("diagnosis_raw", "diagnosis_term"),
    ("problem_type_raw", "problem_type_term"),
    ("symptoms_raw", "symptoms_term"),
    ("part_affected_raw", "part_affected_term"),
]


def _report_response(request, *, payload, filename, headers, rows):
    """Return JSON for previews, or a CSV attachment when ?format=csv."""
    if (request.GET.get("format") or "").lower() == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        writer = csv.writer(response)
        writer.writerow(headers)
        for row in rows:
            writer.writerow(row)
        return response
    return JsonResponse(payload)


def _parse_report_date(value):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.strptime(value, "%d-%m-%Y").date()
    except ValueError:
        return None


def _report_source_types(raw_value):
    return BATCH_TYPE_SOURCE_MAP.get((raw_value or "").strip().upper())


def _all_case_rows():
    """Deduplicated validated records plus raw records without a validated copy."""
    validated = ValidatedCase.objects.select_related(
        "clinic",
        "plant_doctor",
        "batch",
        "source_raw_case__batch",
        "diagnosis_term",
        "crop_term",
    )
    raw = RawCase.objects.filter(validated_copy__isnull=True).select_related(
        "clinic", "plant_doctor", "batch", "diagnosis_term", "crop_term"
    )
    return list(validated) + list(raw)


def _case_source_type(case):
    batch = getattr(case, "batch", None)
    if batch is None and getattr(case, "source_raw_case_id", None):
        batch = case.source_raw_case.batch
    return batch.source_type if batch is not None else ""


def _case_matches_source_types(case, source_types):
    if not source_types:
        return True
    return _case_source_type(case) in source_types


def _case_clinic_label(case):
    if case.clinic_id:
        return case.clinic.code
    return (case.clinic_code_raw or "").strip() or "(unknown)"


def _case_doctor_label(case):
    if case.plant_doctor_id:
        person = case.plant_doctor
        if person.family_names and person.given_names:
            return f"{person.family_names}, {person.given_names}"
        return person.full_name
    return (case.plant_doctor_name_raw or "").strip() or "(unknown)"


@login_required
def report_login(request):
    from_date = _parse_report_date(request.GET.get("FromDate"))
    to_date = _parse_report_date(request.GET.get("ToDate"))

    users = User.objects.all().order_by("-last_login", "username")
    if from_date:
        users = users.filter(last_login__date__gte=from_date)
    if to_date:
        users = users.filter(last_login__date__lte=to_date)

    rows = [
        {
            "username": user.username,
            "email": user.email,
            "last_login": (
                user.last_login.strftime("%d-%m-%Y %H:%M") if user.last_login else "-"
            ),
            "is_active": user.is_active,
            "date_joined": (
                user.date_joined.strftime("%d-%m-%Y") if user.date_joined else "-"
            ),
        }
        for user in users
    ]
    payload = {
        "report": "user_login",
        "from_date": from_date.strftime("%d-%m-%Y") if from_date else "",
        "to_date": to_date.strftime("%d-%m-%Y") if to_date else "",
        "count": len(rows),
        "rows": rows,
    }
    csv_headers = ["Username", "Email", "Last Activity Date", "Active", "Date Joined"]
    csv_rows = [
        [
            row["username"],
            row["email"],
            row["last_login"],
            "Yes" if row["is_active"] else "No",
            row["date_joined"],
        ]
        for row in rows
    ]
    return _report_response(
        request,
        payload=payload,
        filename="user_login_report.csv",
        headers=csv_headers,
        rows=csv_rows,
    )


@login_required
def report_upload(request):
    from_date = _parse_report_date(request.GET.get("FromDate"))
    to_date = _parse_report_date(request.GET.get("ToDate"))
    source_types = _report_source_types(
        request.GET.get("Filter") or request.GET.get("BatchType")
    )

    batches = DataBatch.objects.select_related("uploaded_by").order_by("-upload_date")
    if from_date:
        batches = batches.filter(upload_date__date__gte=from_date)
    if to_date:
        batches = batches.filter(upload_date__date__lte=to_date)
    if source_types:
        batches = batches.filter(source_type__in=source_types)

    rows = [
        {
            "batch_number": batch.batch_number,
            "username": (
                (batch.uploaded_by.email or batch.uploaded_by.username)
                if batch.uploaded_by_id
                else "-"
            ),
            "source_type": batch.get_source_type_display(),
            "total_records": batch.total_records,
            "successful_records": batch.successful_records,
            "failed_records": batch.failed_records,
            "status": batch.get_status_display(),
            "uploaded_date": (
                batch.upload_date.strftime("%d-%m-%Y %H:%M")
                if batch.upload_date
                else "-"
            ),
        }
        for batch in batches
    ]
    payload = {
        "report": "upload",
        "from_date": from_date.strftime("%d-%m-%Y") if from_date else "",
        "to_date": to_date.strftime("%d-%m-%Y") if to_date else "",
        "count": len(rows),
        "rows": rows,
    }
    csv_headers = [
        "Batch Number",
        "Username",
        "Source Type",
        "Total Rows",
        "Successful",
        "Failed",
        "Status",
        "Uploaded Date",
    ]
    csv_rows = [
        [
            row["batch_number"],
            row["username"],
            row["source_type"],
            row["total_records"],
            row["successful_records"],
            row["failed_records"],
            row["status"],
            row["uploaded_date"],
        ]
        for row in rows
    ]
    return _report_response(
        request,
        payload=payload,
        filename="upload_audit_report.csv",
        headers=csv_headers,
        rows=csv_rows,
    )


@login_required
def report_queries(request):
    try:
        year = int(request.GET.get("Year") or "")
    except (TypeError, ValueError):
        year = timezone.now().year

    view_type = request.GET.get("ReportViewType") or "ClinicCode"
    if view_type not in ("ClinicCode", "PlantDoctor"):
        view_type = "ClinicCode"
    source_types = _report_source_types(request.GET.get("BatchType"))

    matrix = {}
    for case in _all_case_rows():
        if case.date_recorded is None or case.date_recorded.year != year:
            continue
        if not _case_matches_source_types(case, source_types):
            continue
        label = (
            _case_clinic_label(case)
            if view_type == "ClinicCode"
            else _case_doctor_label(case)
        )
        months = matrix.setdefault(label, [0] * 12)
        month = case.date_recorded.month
        if 1 <= month <= 12:
            months[month - 1] += 1

    month_headers = [f"{year}-{month:02d}" for month in range(1, 13)]
    rows = [
        {"label": label, "months": matrix[label], "total": sum(matrix[label])}
        for label in sorted(matrix)
    ]
    payload = {
        "report": "submitted_queries",
        "year": year,
        "view_type": view_type,
        "batch_type": (request.GET.get("BatchType") or "").upper(),
        "month_headers": month_headers,
        "count": len(rows),
        "rows": rows,
    }
    first_column = "Clinic Code" if view_type == "ClinicCode" else "Plant Doctor"
    csv_headers = [first_column, *month_headers, "Total"]
    csv_rows = [[row["label"], *row["months"], row["total"]] for row in rows]
    return _report_response(
        request,
        payload=payload,
        filename=f"submitted_clinic_queries_{year}.csv",
        headers=csv_headers,
        rows=csv_rows,
    )


@login_required
def report_harmonization(request):
    source_types = _report_source_types(request.GET.get("BatchType"))

    raw_cases = RawCase.objects.select_related("clinic", "batch", "batch__uploaded_by")
    if source_types:
        raw_cases = raw_cases.filter(batch__source_type__in=source_types)

    groups = {}
    total_pending_fields = 0
    for case in raw_cases:
        pending = 0
        for raw_field, term_field in HARMONIZATION_PENDING_FIELDS:
            raw_value = (getattr(case, raw_field) or "").strip()
            if raw_value and getattr(case, f"{term_field}_id") is None:
                pending += 1
        if pending == 0:
            continue

        clinic_code = _case_clinic_label(case)
        record_type = (
            case.batch.get_source_type_display() if case.batch_id else "Unknown"
        )
        entry = groups.setdefault(
            (clinic_code, record_type), {"pending_records": 0, "submitters": set()}
        )
        entry["pending_records"] += pending
        if case.batch_id and case.batch.uploaded_by_id:
            uploader = case.batch.uploaded_by
            entry["submitters"].add(uploader.email or uploader.username)
        total_pending_fields += pending

    rows = [
        {
            "clinic_code": clinic_code,
            "record_type": record_type,
            "pending_records": entry["pending_records"],
            "submitted_by": ", ".join(sorted(entry["submitters"])) or "-",
        }
        for (clinic_code, record_type), entry in sorted(groups.items())
    ]

    pending_runs = HarmonizationRun.objects.filter(
        status__in=[HarmonizationRun.Status.PENDING, HarmonizationRun.Status.RUNNING]
    ).select_related("domain", "initiated_by")
    run_rows = [
        {
            "clinic_code": "-",
            "record_type": f"Harmonization run — {run.domain.name}",
            "pending_records": max(run.records_examined - run.records_updated, 0),
            "submitted_by": (
                (run.initiated_by.email or run.initiated_by.username)
                if run.initiated_by_id
                else "-"
            ),
        }
        for run in pending_runs
    ]
    rows.extend(run_rows)

    payload = {
        "report": "pending_harmonization",
        "batch_type": (request.GET.get("BatchType") or "").upper(),
        "count": len(rows),
        "rows": rows,
        "summary": {
            "raw_pending_fields": total_pending_fields,
            "pending_runs": len(run_rows),
            "changes_recorded": HarmonizationChange.objects.count(),
        },
    }
    csv_headers = ["Clinic Code", "Record Type", "Pending Records", "Submitted By"]
    csv_rows = [
        [
            row["clinic_code"],
            row["record_type"],
            row["pending_records"],
            row["submitted_by"],
        ]
        for row in rows
    ]
    return _report_response(
        request,
        payload=payload,
        filename="records_pending_harmonization.csv",
        headers=csv_headers,
        rows=csv_rows,
    )


@login_required
def report_download(request):
    from_date = _parse_report_date(request.GET.get("FromDate"))
    to_date = _parse_report_date(request.GET.get("ToDate"))

    batches = DataBatch.objects.select_related("uploaded_by").order_by("-upload_date")
    if from_date:
        batches = batches.filter(upload_date__date__gte=from_date)
    if to_date:
        batches = batches.filter(upload_date__date__lte=to_date)

    date_range = "{} to {}".format(
        from_date.strftime("%d-%m-%Y") if from_date else "-",
        to_date.strftime("%d-%m-%Y") if to_date else "-",
    )
    rows = [
        {
            "date": (
                batch.upload_date.strftime("%d-%m-%Y %H:%M")
                if batch.upload_date
                else "-"
            ),
            "username": (
                (batch.uploaded_by.email or batch.uploaded_by.username)
                if batch.uploaded_by_id
                else "-"
            ),
            "batch_number": batch.batch_number,
            "source_type": batch.get_source_type_display(),
            "records": batch.total_records,
            "status": batch.get_status_display(),
            "date_range": date_range,
        }
        for batch in batches
    ]
    payload = {
        "report": "download_audit",
        "from_date": from_date.strftime("%d-%m-%Y") if from_date else "",
        "to_date": to_date.strftime("%d-%m-%Y") if to_date else "",
        "count": len(rows),
        "rows": rows,
        "note": (
            "No dedicated download audit model exists; rows are derived from "
            "batch activity."
        ),
    }
    csv_headers = [
        "Date",
        "Username",
        "Batch Number",
        "Source Type",
        "Records",
        "Status",
        "Date Range",
    ]
    csv_rows = [
        [
            row["date"],
            row["username"],
            row["batch_number"],
            row["source_type"],
            row["records"],
            row["status"],
            row["date_range"],
        ]
        for row in rows
    ]
    return _report_response(
        request,
        payload=payload,
        filename="download_audit_report.csv",
        headers=csv_headers,
        rows=csv_rows,
    )


@login_required
def reports(request):
    return render(request, "reports/report_list.html")


