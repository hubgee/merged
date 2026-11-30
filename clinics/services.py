"""Clinic scheduling helpers used by the analysis KPIs.

Expected sessions are derived from active ``ClinicPerson`` association windows
and each clinic's ``intended_frequency``. Null association dates are treated
as open-ended and are clamped to the analysis period, and inactive clinics or
links are excluded. Missing frequencies or unusable windows simply contribute
zero sessions instead of raising.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta

from .models import ClinicPerson

_FREQUENCY_STEP_DAYS = {"weekly": 7, "fortnightly": 14}


def _advance_month(value: date) -> date:
    year = value.year + (1 if value.month == 12 else 0)
    month = 1 if value.month == 12 else value.month + 1
    return date(year, month, min(value.day, monthrange(year, month)[1]))


def _session_dates(start: date | None, end: date | None, frequency: str) -> set[date]:
    if not start or not end or start > end or not frequency:
        return set()
    frequency = frequency.strip().lower()
    if frequency == "monthly":
        dates = set()
        current = start
        while current <= end:
            dates.add(current)
            current = _advance_month(current)
        return dates
    step = _FREQUENCY_STEP_DAYS.get(frequency)
    if not step:
        return set()
    return {
        start + timedelta(days=offset)
        for offset in range(0, (end - start).days + 1, step)
    }


def expected_sessions_for_clinics(clinics, start: date | None, end: date | None) -> int:
    """Count distinct scheduled sessions across the supplied clinics.

    ``clinics`` may contain ``Clinic`` instances or primary keys. Multiple
    active people at one clinic do not inflate the count: dates are deduplicated
    per clinic.
    """
    if not start or not end or start > end:
        return 0
    clinic_ids = {
        clinic.pk if hasattr(clinic, "pk") else clinic
        for clinic in clinics
    }
    if not clinic_ids:
        return 0

    links = ClinicPerson.objects.filter(
        clinic_id__in=clinic_ids,
        is_active=True,
        clinic__is_active=True,
        person__is_active=True,
    ).select_related("clinic")
    expected_by_clinic = {}
    for link in links:
        frequency = link.clinic.intended_frequency or ""
        if not frequency:
            continue
        window_start = max(start, link.date_associated) if link.date_associated else start
        window_end = min(end, link.date_disassociated) if link.date_disassociated else end
        if window_start > window_end:
            continue
        expected_by_clinic.setdefault(link.clinic_id, set()).update(
            _session_dates(window_start, window_end, frequency)
        )
    return sum(len(dates) for dates in expected_by_clinic.values())
