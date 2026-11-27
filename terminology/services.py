"""Shared terminology resolution and harmonization tracking.

Raw values are matched case-insensitively after whitespace normalization,
first against active ``HarmonizedTerm.preferred_term`` values and then against
active ``TermAlias`` values in the same ``TerminologyDomain``.  A small
per-process index keeps bulk ingestion from issuing one query per cell; call
:func:`clear_term_cache` after changing terminology data in the same process.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from .models import (
    HarmonizedTerm,
    HarmonizationChange,
    HarmonizationRun,
    TermAlias,
    TerminologyDomain,
)


# Raw model field -> (terminology domain code, term FK field). Kept here so both
# ingestion and the reusable harmonizer use one definition.
HARMONIZATION_FIELD_MAP = {
    "crop_raw": ("crop", "crop_term"),
    "variety_raw": ("variety", "variety_term"),
    "development_stage_raw": ("development_stage", "development_stage_term"),
    "part_affected_raw": ("plant_part", "part_affected_term"),
    "symptoms_raw": ("symptom", "symptoms_term"),
    "distribution_raw": ("distribution", "distribution_term"),
    "problem_type_raw": ("problem_type", "problem_type_term"),
    "diagnosis_raw": ("diagnosis", "diagnosis_term"),
}

_CACHE: dict[str, dict] = {}


def normalize_value(value) -> str:
    """Collapse all whitespace runs and trim; never lose case here."""
    if value is None:
        return ""
    return " ".join(str(value).split())


def _key(value) -> str:
    return normalize_value(value).casefold()


@dataclass(frozen=True)
class TermResolution:
    term: HarmonizedTerm | None
    matched_value: str
    via: str  # "preferred", "alias" or "none"
    alias: TermAlias | None = None


def _domain_index(domain_code: str) -> dict:
    if domain_code in _CACHE:
        return _CACHE[domain_code]
    domain = TerminologyDomain.objects.filter(code=domain_code, is_active=True).first()
    index = {"domain": domain, "preferred": {}, "aliases": {}}
    if domain is not None:
        for term in HarmonizedTerm.objects.filter(domain=domain, is_active=True):
            index["preferred"].setdefault(_key(term.preferred_term), term)
        for alias in TermAlias.objects.filter(
            domain=domain, is_active=True
        ).select_related("term"):
            if alias.term.is_active:
                index["aliases"].setdefault(_key(alias.alias), alias)
    _CACHE[domain_code] = index
    return index


def clear_term_cache(domain_code: str | None = None) -> None:
    """Drop cached terminology lookups after terminology data changes."""
    if domain_code is None:
        _CACHE.clear()
    else:
        _CACHE.pop(domain_code, None)


def resolve_term(domain_code: str, value, *, split: bool = True) -> TermResolution:
    """Resolve a raw value to a term in ``domain_code``.

    Matching is case-insensitive and whitespace-normalized.  Active aliases
    are consulted after preferred terms.  Multi-select values (``;`` or ``,``
    separated, as used by the legacy export) are tried part by part.
    """
    original = normalize_value(value)
    if not original:
        return TermResolution(None, "", "none")

    index = _domain_index(domain_code)
    candidates = [original]
    if split:
        candidates.extend(part.strip() for part in original.replace("\n", " ").split(";") if part.strip())
        candidates.extend(part.strip() for part in original.split(",") if part.strip())

    seen = set()
    for candidate in candidates:
        key = _key(candidate)
        if not key or key in seen:
            continue
        seen.add(key)
        term = index["preferred"].get(key)
        if term is not None:
            return TermResolution(term, candidate, "preferred")
        alias = index["aliases"].get(key)
        if alias is not None:
            return TermResolution(alias.term, candidate, "alias", alias)
    return TermResolution(None, original, "none")


def is_recordable_change(raw_value, resolution: TermResolution) -> bool:
    """Only record genuine standardizations, not exact preferred matches."""
    if resolution.term is None:
        return False
    if resolution.via == "alias":
        return True
    # Case/whitespace-only differences are still standardizations worth logging.
    return normalize_value(raw_value) != normalize_value(resolution.term.preferred_term)


def start_runs(batch, domain_codes, initiated_by=None) -> dict[str, HarmonizationRun]:
    """Create one RUNNING HarmonizationRun per available domain."""
    runs = {}
    for code in sorted(set(domain_codes)):
        domain = TerminologyDomain.objects.filter(code=code, is_active=True).first()
        if domain is None:
            continue
        runs[code] = HarmonizationRun.objects.create(
            domain=domain,
            initiated_by=initiated_by or getattr(batch, "uploaded_by", None),
            status=HarmonizationRun.Status.RUNNING,
            started_at=timezone.now(),
        )
    return runs


def finish_runs(runs, *, failed_message: str = "") -> None:
    """Close harmonization runs, preserving their counters."""
    status = (
        HarmonizationRun.Status.FAILED
        if failed_message
        else HarmonizationRun.Status.COMPLETED
    )
    for run in (runs or {}).values():
        run.status = status
        run.completed_at = timezone.now()
        run.error_message = failed_message
        run.save(update_fields=[
            "status", "completed_at", "error_message",
            "records_examined", "records_updated",
        ])


def record_run_activity(run, *, examined: bool = False, updated: bool = False) -> None:
    if run is None:
        return
    if examined:
        run.records_examined += 1
    if updated:
        run.records_updated += 1


def record_change(
    *,
    run: HarmonizationRun | None,
    case,
    field_name: str,
    original_value: str,
    resolution: TermResolution,
    previous_term: HarmonizedTerm | None = None,
):
    """Persist a HarmonizationChange when a run and a real change exist."""
    if run is None or not is_recordable_change(original_value, resolution):
        return None
    return HarmonizationChange.objects.create(
        run=run,
        content_type=ContentType.objects.get_for_model(type(case)),
        object_id=case.pk,
        field_name=field_name,
        original_value=normalize_value(original_value),
        previous_term=previous_term,
        standardized_term=resolution.term,
    )


def harmonize_case(raw_case, *, runs: dict[str, HarmonizationRun] | None = None):
    """Re-resolve all harmonization fields on a RawCase and save updates.

    Returns ``(assignments, changes)``; existing term assignments are kept
    when a value no longer resolves, so this never clears a good term.
    """
    if runs is None:
        runs = start_runs(
            None,
            [code for code, _ in HARMONIZATION_FIELD_MAP.values()],
            initiated_by=None,
        )
    assignments = 0
    changes = 0
    update_fields = []
    for raw_field, (domain_code, term_field) in HARMONIZATION_FIELD_MAP.items():
        value = getattr(raw_case, raw_field, "") or ""
        if not value:
            continue
        resolution = resolve_term(domain_code, value)
        record_run_activity(runs.get(domain_code), examined=True)
        if resolution.term is None:
            continue
        previous = getattr(raw_case, term_field)
        if previous is not None and previous.pk == resolution.term.pk:
            continue
        setattr(raw_case, term_field, resolution.term)
        update_fields.append(term_field)
        assignments += 1
        record_run_activity(runs.get(domain_code), updated=True)
        created = record_change(
            run=runs.get(domain_code),
            case=raw_case,
            field_name=raw_field,
            original_value=value,
            resolution=resolution,
            previous_term=previous,
        )
        if created is not None:
            changes += 1
    if update_fields:
        raw_case.save(update_fields=update_fields)
    finish_runs(runs)
    return assignments, changes
