"""File ingestion for :class:`data_management.models.DataBatch`.

The importer reads the uploaded file, maps the legacy clinic-export column
labels onto :class:`plant_health.models.RawCase` fields, resolves related
lookups, creates harmonized copies where the mapping is complete, and records
problems as :class:`data_management.models.DataImportError` rows.

Excel support is optional: ``openpyxl`` is used for .xlsx/.xlsm and ``xlrd``
for .xls.  When a reader is not installed the batch fails with a clear error
record instead of crashing the import process.
"""

from __future__ import annotations

import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import io
import os
import re
import uuid

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone

from clinics.models import Clinic, Person, PersonRole
from farmers.models import Farmer
from geography.models import Country
from plant_health.models import RawCase, ValidatedCase
from recommendations.models import CaseRecommendation
from terminology.models import HarmonizedTerm, TerminologyDomain
from terminology.services import (
    HARMONIZATION_FIELD_MAP,
    clear_term_cache,
    finish_runs,
    record_change,
    record_run_activity,
    resolve_term as resolve_harmonization_term,
    start_runs,
)

from .models import DataBatch, DataImportError


class MissingReaderError(Exception):
    """Raised when an optional Excel reader dependency is unavailable."""


# Legacy export header -> RawCase/model field. Keys are normalized with
# _normalise_header so case, spacing and punctuation differences are tolerated.
COLUMN_MAP = {
    "clinic form id": "external_form_id",
    # Some exports emit the header without spaces (e.g. "ClinicFormID").
    "clinicformid": "external_form_id",
    "form number": "form_number",
    "date": "date_recorded",
    "clinic code": "clinic_code_raw",
    "plant doctor": "plant_doctor_name_raw",
    "farmer name": "farmer_name_raw",
    "farmer gender": "farmer_gender_raw",
    "farmer age": "farmer_age_raw",
    "farmer location 1": "farmer_location_1_raw",
    "farmer location 2": "farmer_location_2_raw",
    "farmer location 3": "farmer_location_3_raw",
    "farmer telephone": "farmer_telephone_raw",
    "farmer other contact details": "farmer_other_contacts_raw",
    "crop": "crop_raw",
    "variety": "variety_raw",
    "sample brought": "sample_brought",
    "development stage": "development_stage_raw",
    "part affected": "part_affected_raw",
    "year first noticed": "year_first_noticed",
    "area planted": "area_planted",
    "area planted unit": "area_planted_unit_raw",
    "percent of crop affected": "percent_crop_affected_raw",
    "symptoms": "symptoms_raw",
    "distribution": "distribution_raw",
    "description of problem": "description_of_problem",
    "problem type": "problem_type_raw",
    "diagnosis": "diagnosis_raw",
    "description of current control": "current_control_description",
    "recommendation type": "recommendation_type_raw",
    "recommendation for current problem": "recommendation_current_problem",
    "recommendation for future prevention": "recommendation_future_prevention",
    "sample sent to lab": "sample_sent_to_lab",
    "factsheet given": "factsheet_given",
    "field visit arranged": "field_visit_arranged",
    "latitude": "latitude",
    "longitude": "longitude",
    "gps accuracy": "gps_accuracy",
    "country": "country_raw",
    "iso2": "iso2_raw",
    "batch number": "batch_number_raw",
    "location source": "location_source_raw",
}

# Raw field -> (terminology domain code, RawCase term field). The canonical
# mapping lives in terminology.services so re-harmonization stays in sync.
TERM_FIELD_MAP = HARMONIZATION_FIELD_MAP

# A case is imported as validated only when every populated harmonization
# field resolves to a term. This mirrors the "accepted" bucket used by the
# analysis UI; partially harmonized records stay unvalidated for review.
VALIDATION_FIELDS = {
    "crop_raw": "crop_term",
    "diagnosis_raw": "diagnosis_term",
    "problem_type_raw": "problem_type_term",
    "symptoms_raw": "symptoms_term",
    "part_affected_raw": "part_affected_term",
}

DATE_FORMATS = (
    "%m/%d/%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y",
    "%m-%d-%Y", "%Y/%m/%d", "%m/%d/%y", "%d-%m-%y",
)


def _normalise_header(value):
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _clean(value):
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    return str(value).strip()


def _log_error(batch, row_number, field_name, message, original_value=""):
    DataImportError.objects.create(
        batch=batch,
        row_number=int(row_number),
        field_name=_clean(field_name)[:150],
        error_message=_clean(message),
        original_value=_clean(original_value),
    )


def _decode_text(raw):
    if isinstance(raw, str):
        return raw
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _csv_rows(handle):
    text = _decode_text(handle.read())
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("The file has no header row.")
    for row in reader:
        yield row


def _xlsx_rows(handle):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise MissingReaderError(
            "Excel .xlsx/.xlsm import requires the optional 'openpyxl' package. "
            "Install it with: pip install openpyxl"
        ) from exc
    workbook = load_workbook(handle, read_only=True, data_only=True)
    if not workbook.worksheets:
        raise ValueError("The workbook has no worksheets.")
    rows = workbook.worksheets[0].iter_rows(values_only=True)
    try:
        headers = [_clean(value) or f"column_{index + 1}" for index, value in enumerate(next(rows))]
    except StopIteration as exc:
        raise ValueError("The first worksheet is empty.") from exc
    for values in rows:
        yield dict(zip(headers, values))


def _xls_rows(handle):
    try:
        import xlrd
    except ImportError as exc:
        raise MissingReaderError(
            "Excel .xls import requires the optional 'xlrd' package. "
            "Install it with: pip install xlrd"
        ) from exc
    book = xlrd.open_workbook(file_contents=handle.read())
    if book.nsheets == 0:
        raise ValueError("The workbook has no worksheets.")
    sheet = book.sheet_by_index(0)
    if sheet.nrows == 0:
        raise ValueError("The first worksheet is empty.")
    headers = [_clean(sheet.cell_value(0, col)) or f"column_{col + 1}" for col in range(sheet.ncols)]
    for row_index in range(1, sheet.nrows):
        yield dict(zip(headers, [sheet.cell_value(row_index, col) for col in range(sheet.ncols)]))


def _read_rows(batch):
    extension = os.path.splitext(batch.uploaded_file.name)[1].lower()
    handle = batch.uploaded_file.open("rb")
    try:
        if extension in (".xlsx", ".xlsm"):
            rows = _xlsx_rows(handle)
        elif extension == ".xls":
            rows = _xls_rows(handle)
        else:
            rows = _csv_rows(handle)
        # Materialize so file/reader errors are caught before batch updates.
        return list(rows)
    finally:
        handle.close()


def _map_row(row):
    """Return the normalized field map and a JSON-serializable copy of the row."""
    mapped = {}
    payload = {}
    for header, value in row.items():
        if header is None:
            continue
        key = _normalise_header(header)
        if not key:
            continue
        text = _clean(value)
        payload[key] = text
        field = COLUMN_MAP.get(key)
        if field:
            mapped[field] = text
    return mapped, payload


def _parse_date(batch, row_number, value):
    value = _clean(value)
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        pass
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    _log_error(batch, row_number, "Date", "Unrecognized date format.", value)
    return None


def _parse_int(batch, row_number, field_name, value):
    value = _clean(value)
    if not value:
        return None
    try:
        return int(Decimal(value.replace(",", "")))
    except (InvalidOperation, ValueError):
        _log_error(batch, row_number, field_name, "Expected a whole number.", value)
        return None


def _parse_decimal(batch, row_number, field_name, value):
    value = _clean(value)
    if not value:
        return None
    try:
        return Decimal(value.replace(",", "").replace("%", "").strip())
    except InvalidOperation:
        _log_error(batch, row_number, field_name, "Expected a numeric value.", value)
        return None


def _parse_bool(batch, row_number, field_name, value):
    value = _clean(value).lower()
    if not value:
        return None
    if value in {"yes", "y", "true", "1"}:
        return True
    if value in {"no", "n", "false", "0"}:
        return False
    _log_error(batch, row_number, field_name, "Expected Yes/No.", value)
    return None


def _split_name(value):
    parts = _clean(value).split()
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def _gender_code(value):
    value = _clean(value).lower()
    if value in {"female", "f", "woman"}:
        return Farmer.Gender.FEMALE
    if value in {"male", "m", "man"}:
        return Farmer.Gender.MALE
    if value in {"other"}:
        return Farmer.Gender.OTHER
    return Farmer.Gender.UNKNOWN


def _age_category(value):
    value = _clean(value).lower()
    for category in (Farmer.AgeCategory.CHILD, Farmer.AgeCategory.YOUTH, Farmer.AgeCategory.ADULT):
        if value == category:
            return category
    return ""


def _resolve_country(batch, row_number, mapped):
    iso2 = _clean(mapped.get("iso2_raw"))
    name = _clean(mapped.get("country_raw"))
    country = None
    if iso2:
        country = Country.objects.filter(iso2__iexact=iso2[:2]).first()
    if country is None and name:
        country = Country.objects.filter(name__iexact=name).first()
    if country is None and (iso2 or name):
        _log_error(
            batch, row_number, "Country",
            "No Country record matches the file's country/ISO2 value.",
            name or iso2,
        )
    return country


def _resolve_clinic(batch, row_number, country, code):
    code = _clean(code)
    if not code:
        return None
    clinic = Clinic.objects.filter(code__iexact=code).first()
    if clinic is None and country is not None:
        clinic = Clinic.objects.create(
            country=country,
            code=code[:50],
            name=f"Clinic {code}"[:255],
            is_active=True,
        )
    if clinic is None:
        _log_error(
            batch, row_number, "Clinic Code",
            "Clinic could not be resolved because the country is unknown.",
            code,
        )
    return clinic


def _resolve_person(batch, row_number, country, name):
    name = _clean(name)
    if not name or country is None:
        return None
    given, family = _split_name(name)
    person = Person.objects.filter(
        country=country, given_names__iexact=given, family_names__iexact=family
    ).first()
    if person is None:
        person = Person.objects.create(
            country=country,
            given_names=given[:150],
            family_names=family[:150],
            is_active=True,
        )
        role = PersonRole.objects.filter(name__iexact="Plant Doctor").first()
        if role is not None:
            person.roles.add(role)
    return person


def _resolve_farmer(batch, row_number, country, mapped):
    name = _clean(mapped.get("farmer_name_raw"))
    if not name or country is None:
        return None
    given, family = _split_name(name)
    defaults = {
        "gender": _gender_code(mapped.get("farmer_gender_raw")),
        "age_category": _age_category(mapped.get("farmer_age_raw")),
        "telephone": _clean(mapped.get("farmer_telephone_raw"))[:40],
        "other_contact_details": _clean(mapped.get("farmer_other_contacts_raw")),
        "is_active": True,
    }
    farmer, _ = Farmer.objects.get_or_create(
        country=country,
        given_names=given[:150],
        family_names=family[:150],
        defaults=defaults,
    )
    return farmer


def _resolve_term(domain_code, value):
    """Resolve a raw value via the shared preferred-term/alias resolver."""
    return resolve_harmonization_term(domain_code, value).term


def _harmonize(batch, row_number, mapped, runs=None):
    """Resolve term fields and collect standardizations for change tracking.

    Returns ``(terms, changes)`` where each change is
    ``(domain_code, raw_field, value, resolution)``.
    """
    terms = {}
    changes = []
    for raw_field, (domain_code, term_field) in TERM_FIELD_MAP.items():
        value = _clean(mapped.get(raw_field))
        if not value:
            continue
        resolution = resolve_harmonization_term(domain_code, value)
        record_run_activity((runs or {}).get(domain_code), examined=True)
        if resolution.term is None:
            _log_error(
                batch, row_number, raw_field,
                f"No active HarmonizedTerm or TermAlias found in the '{domain_code}' domain.",
                value,
            )
            continue
        terms[term_field] = resolution.term
        record_run_activity((runs or {}).get(domain_code), updated=True)
        changes.append((domain_code, raw_field, value, resolution))
    return terms, changes


def _create_recommendations(batch, row_number, mapped, case):
    content_type = ContentType.objects.get_for_model(type(case))
    tokens = [
        token.strip()[:255]
        for token in re.split(r"[;,]", _clean(mapped.get("recommendation_type_raw")))
        if token.strip()
    ]
    stages = (
        (CaseRecommendation.Stage.CURRENT, "recommendation_current_problem"),
        (CaseRecommendation.Stage.PREVENTION, "recommendation_future_prevention"),
    )
    for stage, field_name in stages:
        description = _clean(mapped.get(field_name))
        if not description:
            continue
        if not tokens:
            _log_error(
                batch, row_number, "Recommendation Type",
                "Recommendation text has no recommendation type.",
                description[:255],
            )
            continue
        for token in tokens:
            term = _resolve_term("recommendation_type", token)
            if term is None:
                domain = TerminologyDomain.objects.filter(
                    code="recommendation_type", is_active=True
                ).first()
                if domain is None:
                    _log_error(
                        batch, row_number, "Recommendation Type",
                        "No active 'recommendation_type' terminology domain.",
                        token,
                    )
                    continue
                term, _ = HarmonizedTerm.objects.get_or_create(
                    domain=domain, preferred_term=token
                )
                clear_term_cache("recommendation_type")
            CaseRecommendation.objects.create(
                case_content_type=content_type,
                case_object_id=case.pk,
                recommendation_type=term,
                stage=stage,
                description=description,
            )


def _create_case(batch, row_number, mapped, payload, runs=None):
    external_form_id = _clean(mapped.get("external_form_id"))
    form_number = _clean(mapped.get("form_number"))
    if not external_form_id and not form_number:
        _log_error(
            batch, row_number, "ClinicFormID",
            "Row has neither ClinicFormID nor Form Number and cannot be imported.",
        )
        return None, None
    if external_form_id and not _is_uuid(external_form_id):
        _log_error(
            batch, row_number, "ClinicFormID",
            "ClinicFormID is not a UUID; it was kept as a plain form identifier.",
            external_form_id,
        )

    country = _resolve_country(batch, row_number, mapped)
    clinic = _resolve_clinic(batch, row_number, country, mapped.get("clinic_code_raw"))
    person = _resolve_person(batch, row_number, country, mapped.get("plant_doctor_name_raw"))
    farmer = _resolve_farmer(batch, row_number, country, mapped)
    terms, harmonization_changes = _harmonize(batch, row_number, mapped, runs=runs)

    raw = RawCase.objects.create(
        source_record_id=uuid.uuid4(),
        external_form_id=external_form_id[:120],
        form_number=form_number[:120],
        date_recorded=_parse_date(batch, row_number, mapped.get("date_recorded")),
        clinic=clinic,
        clinic_code_raw=_clean(mapped.get("clinic_code_raw")),
        plant_doctor=person,
        plant_doctor_name_raw=_clean(mapped.get("plant_doctor_name_raw")),
        farmer=farmer,
        farmer_name_raw=_clean(mapped.get("farmer_name_raw")),
        farmer_gender_raw=_clean(mapped.get("farmer_gender_raw")),
        farmer_age_raw=_clean(mapped.get("farmer_age_raw")),
        farmer_telephone_raw=_clean(mapped.get("farmer_telephone_raw")),
        farmer_other_contacts_raw=_clean(mapped.get("farmer_other_contacts_raw")),
        farmer_location_1_raw=_clean(mapped.get("farmer_location_1_raw")),
        farmer_location_2_raw=_clean(mapped.get("farmer_location_2_raw")),
        farmer_location_3_raw=_clean(mapped.get("farmer_location_3_raw")),
        crop_raw=_clean(mapped.get("crop_raw")),
        crop_term=terms.get("crop_term"),
        variety_raw=_clean(mapped.get("variety_raw")),
        variety_term=terms.get("variety_term"),
        sample_brought=_parse_bool(batch, row_number, "Sample Brought", mapped.get("sample_brought")),
        development_stage_raw=_clean(mapped.get("development_stage_raw")),
        development_stage_term=terms.get("development_stage_term"),
        part_affected_raw=_clean(mapped.get("part_affected_raw")),
        part_affected_term=terms.get("part_affected_term"),
        year_first_noticed=_parse_int(batch, row_number, "Year First Noticed", mapped.get("year_first_noticed")),
        area_planted=_parse_decimal(batch, row_number, "Area Planted", mapped.get("area_planted")),
        area_planted_unit_raw=_clean(mapped.get("area_planted_unit_raw")),
        percent_crop_affected_raw=_clean(mapped.get("percent_crop_affected_raw")),
        symptoms_raw=_clean(mapped.get("symptoms_raw")),
        symptoms_term=terms.get("symptoms_term"),
        distribution_raw=_clean(mapped.get("distribution_raw")),
        distribution_term=terms.get("distribution_term"),
        description_of_problem=_clean(mapped.get("description_of_problem")),
        problem_type_raw=_clean(mapped.get("problem_type_raw")),
        problem_type_term=terms.get("problem_type_term"),
        diagnosis_raw=_clean(mapped.get("diagnosis_raw")),
        diagnosis_term=terms.get("diagnosis_term"),
        current_control_description=_clean(mapped.get("current_control_description")),
        recommendation_type_raw=_clean(mapped.get("recommendation_type_raw")),
        recommendation_current_problem=_clean(mapped.get("recommendation_current_problem")),
        recommendation_future_prevention=_clean(mapped.get("recommendation_future_prevention")),
        sample_sent_to_lab=_parse_bool(batch, row_number, "Sample Sent To Lab", mapped.get("sample_sent_to_lab")),
        factsheet_given=_parse_bool(batch, row_number, "Factsheet Given", mapped.get("factsheet_given")),
        field_visit_arranged=_parse_bool(batch, row_number, "Field Visit Arranged", mapped.get("field_visit_arranged")),
        country=country,
        latitude=_parse_decimal(batch, row_number, "Latitude", mapped.get("latitude")),
        longitude=_parse_decimal(batch, row_number, "Longitude", mapped.get("longitude")),
        gps_accuracy=_parse_decimal(batch, row_number, "GPS Accuracy", mapped.get("gps_accuracy")),
        location_source_raw=_clean(mapped.get("location_source_raw")),
        batch=batch,
        original_payload=payload,
    )

    for domain_code, raw_field, value, resolution in harmonization_changes:
        record_change(
            run=(runs or {}).get(domain_code),
            case=raw,
            field_name=raw_field,
            original_value=value,
            resolution=resolution,
        )

    validated = None
    if all(
        not _clean(mapped.get(raw_field))
        or terms.get(term_field) is not None
        for raw_field, term_field in VALIDATION_FIELDS.items()
    ):
        copy_fields = [
            field.name
            for field in RawCase._meta.fields
            if field.name not in {"id", "created_at", "updated_at"}
        ]
        validated = ValidatedCase(
            **{field_name: getattr(raw, field_name) for field_name in copy_fields}
        )
        validated.source_raw_case = raw
        validated.imported_by = batch.uploaded_by
        validated.save()

    _create_recommendations(batch, row_number, mapped, validated or raw)
    return raw, validated


def _is_uuid(value):
    try:
        uuid.UUID(_clean(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


def _finalize(batch, summary, status):
    batch.status = status
    batch.total_records = summary["total"]
    batch.successful_records = summary["successful"]
    batch.failed_records = summary["failed"]
    batch.completed_at = timezone.now()
    suffix = (
        f"Imported {summary['successful']} case(s) from "
        f"{summary['filename']}; {summary['failed']} row(s) failed."
    )
    batch.notes = f"{_clean(batch.notes)}\n{suffix}".strip()
    batch.save(
        update_fields=[
            "status", "total_records", "successful_records", "failed_records",
            "completed_at", "notes",
        ]
    )
    summary["status"] = status


def import_batch(batch, *, force=False):
    """Import one DataBatch's uploaded file.

    Returns a summary dict. The operation is idempotent: a batch that already
    has imported cases is skipped unless ``force=True``.
    """
    summary = {
        "batch": batch.batch_number,
        "filename": os.path.basename(batch.uploaded_file.name) if batch.uploaded_file else "",
        "status": batch.status,
        "total": 0,
        "successful": 0,
        "failed": 0,
        "skipped": False,
        "message": "",
    }
    clear_term_cache()

    if RawCase.objects.filter(batch=batch).exists():
        if not force:
            summary.update(
                skipped=True,
                message="Batch already has imported cases; skipping to avoid duplicates.",
            )
            return summary
        _log_error(
            batch, 0, "batch",
            "Forced re-import requested; existing case records were left untouched.",
        )

    if not batch.uploaded_file:
        _log_error(batch, 0, "uploaded_file", "This batch has no uploaded file.")
        _finalize(batch, summary, DataBatch.Status.FAILED)
        summary["message"] = "No uploaded file."
        return summary

    batch.status = DataBatch.Status.PROCESSING
    batch.save(update_fields=["status"])

    try:
        rows = _read_rows(batch)
    except MissingReaderError as exc:
        _log_error(batch, 0, "uploaded_file", str(exc), summary["filename"])
        _finalize(batch, summary, DataBatch.Status.FAILED)
        summary["message"] = str(exc)
        return summary
    except Exception as exc:
        _log_error(batch, 0, "uploaded_file", f"Could not read the uploaded file: {exc}", summary["filename"])
        _finalize(batch, summary, DataBatch.Status.FAILED)
        summary["message"] = f"Could not read the uploaded file: {exc}"
        return summary

    runs = start_runs(
        batch,
        [domain_code for domain_code, _ in TERM_FIELD_MAP.values()],
        initiated_by=batch.uploaded_by,
    )

    seen = set()
    for row_number, row in enumerate(rows, start=2):
        summary["total"] += 1
        try:
            mapped, payload = _map_row(row)
            if not any(_clean(value) for value in mapped.values()):
                _log_error(batch, row_number, "row", "Row is empty and was skipped.")
                summary["failed"] += 1
                continue
            key = (
                _clean(mapped.get("external_form_id")),
                _clean(mapped.get("form_number")),
            )
            if key == ("", ""):
                _log_error(
                    batch, row_number, "ClinicFormID",
                    "Row has neither ClinicFormID nor Form Number and cannot be imported.",
                )
                summary["failed"] += 1
                continue
            if key in seen:
                _log_error(
                    batch, row_number, "ClinicFormID",
                    "Duplicate form identifier in this file; row was skipped.",
                    " / ".join(key),
                )
                summary["failed"] += 1
                continue
            seen.add(key)
            with transaction.atomic():
                raw, _validated = _create_case(batch, row_number, mapped, payload, runs=runs)
            if raw is None:
                summary["failed"] += 1
            else:
                summary["successful"] += 1
        except Exception as exc:
            _log_error(
                batch, row_number, "row",
                f"Row import failed: {type(exc).__name__}: {exc}",
            )
            summary["failed"] += 1

    finish_runs(runs)
    _finalize(batch, summary, DataBatch.Status.COMPLETED)
    summary["message"] = (
        f"Imported {summary['successful']} case(s); {summary['failed']} row(s) failed."
    )
    return summary
