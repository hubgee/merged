"""Extract vocabulary candidates from a legacy clinic export.

This command is read-only: it does not create or change terminology records.
It reads the first worksheet of an .xls/.xlsx file, applies the existing import
header map, counts distinct normalized raw values for terminology-backed fields,
and writes a review CSV with provisional term/alias suggestions.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter, defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from data_management.services import _map_row
from terminology.services import (
    HARMONIZATION_FIELD_MAP,
    clear_term_cache,
    normalize_value,
    resolve_term,
)

try:
    import xlrd
except ImportError:  # pragma: no cover - depends on optional dependency
    xlrd = None


# HARMONIZATION_FIELD_MAP drives case validation. The extra fields are useful
# to review even though they currently do not gate ValidatedCase creation.
EXTRA_FIELDS = {
    "recommendation_type_raw": ("recommendation_type", "recommendation_type_term"),
    "area_planted_unit_raw": ("area_unit", "area_planted_unit_term"),
}
FIELD_MAP = {**HARMONIZATION_FIELD_MAP, **EXTRA_FIELDS}

SPLIT_PATTERN = re.compile(r"[;,]")

CSV_COLUMNS = [
    "domain_code",
    "raw_field",
    "raw_value",
    "normalized_value",
    "casefold_key",
    "token_count",
    "row_count",
    "review_status",
    "current_term",
    "current_via",
    "suggested_preferred_term",
    "suggested_alias",
    "suggested_alias_type",
]


def _read_csv(path: Path):
    text = None
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = path.read_text(encoding=encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise CommandError(f"Could not decode CSV file: {path}")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise CommandError("The CSV file has no header row.")
    for row in reader:
        yield row


def _read_excel(path: Path, sheet_index: int):
    """Return rows as header -> cell value dictionaries."""
    if xlrd is None:
        raise CommandError(
            "Excel .xls extraction requires the optional 'xlrd' package. "
            "Install it with: pip install xlrd"
        )
    try:
        book = xlrd.open_workbook(str(path))
    except Exception as exc:  # xlrd raises several exception types
        raise CommandError(f"Could not open {path}: {exc}") from exc
    if book.nsheets == 0:
        raise CommandError("The workbook has no worksheets.")
    if sheet_index < 0 or sheet_index >= book.nsheets:
        raise CommandError(
            f"Sheet index {sheet_index} is out of range; workbook has {book.nsheets} sheet(s)."
        )

    sheet = book.sheet_by_index(sheet_index)
    if sheet.nrows == 0:
        raise CommandError("The first worksheet is empty.")

    headers = [
        str(sheet.cell_value(0, column)).strip()
        for column in range(sheet.ncols)
    ]
    for row_index in range(1, sheet.nrows):
        yield {
            headers[column]: sheet.cell_value(row_index, column)
            for column in range(sheet.ncols)
            if headers[column]
        }


def _read_rows(path: Path, sheet_index: int):
    suffix = path.suffix.lower()
    if suffix == ".csv":
        yield from _read_csv(path)
    elif suffix in (".xls", ".xlsx", ".xlsm"):
        yield from _read_excel(path, sheet_index)
    else:
        raise CommandError(f"Unsupported export file type: {suffix or '(none)'}")


class Command(BaseCommand):
    help = "Extract terminology candidates from a legacy export without changing data."

    def add_arguments(self, parser):
        parser.add_argument(
            "--file",
            required=True,
            help="Path to the legacy export (.csv, .xls, .xlsx or .xlsm).",
        )
        parser.add_argument(
            "--output",
            required=True,
            help="Path for the review CSV to generate.",
        )
        parser.add_argument(
            "--sheet",
            type=int,
            default=0,
            help="Worksheet index to read (default: 0).",
        )

    def handle(self, *args, **options):
        source = Path(options["file"])
        output = Path(options["output"])
        if not source.exists():
            raise CommandError(f"File not found: {source}")

        clear_term_cache()

        token_counts = Counter()
        row_values = defaultdict(set)
        raw_examples = {}
        total_rows = 0

        for row_number, row in enumerate(_read_rows(source, options["sheet"]), start=2):
            total_rows += 1
            mapped, _payload = _map_row(row)
            for raw_field, (domain_code, _term_field) in FIELD_MAP.items():
                value = mapped.get(raw_field, "")
                if not value:
                    continue
                for part in SPLIT_PATTERN.split(value):
                    normalized = normalize_value(part)
                    if not normalized:
                        continue
                    key = (domain_code, normalized)
                    token_counts[key] += 1
                    row_values[key].add(row_number)
                    raw_examples.setdefault(key, part.strip())

        output.parent.mkdir(parents=True, exist_ok=True)
        summary = Counter()
        with output.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
            writer.writeheader()

            def sort_key(key):
                domain_code, normalized = key
                return (domain_code, normalized.casefold(), -token_counts[key])

            keys = sorted(token_counts, key=sort_key)
            for domain_code, normalized in keys:
                count = token_counts[(domain_code, normalized)]
                rows = len(row_values[(domain_code, normalized)])
                resolution = resolve_term(domain_code, normalized)
                current_term = (
                    resolution.term.preferred_term if resolution.term is not None else ""
                )
                resolved = bool(current_term)
                summary[(domain_code, "values")] += 1
                summary[(domain_code, "resolved" if resolved else "unresolved")] += 1
                summary[(domain_code, "tokens")] += count

                writer.writerow(
                    {
                        "domain_code": domain_code,
                        "raw_field": next(
                            field
                            for field, (code, _term) in FIELD_MAP.items()
                            if code == domain_code
                        ),
                        "raw_value": raw_examples[(domain_code, normalized)],
                        "normalized_value": normalized,
                        "casefold_key": normalized.casefold(),
                        "token_count": count,
                        "row_count": rows,
                        "review_status": "resolved" if resolved else "unresolved",
                        "current_term": current_term,
                        "current_via": resolution.via,
                        # Provisional only: leave preferred blank for unresolved
                        # values so a reviewer chooses the canonical term.
                        "suggested_preferred_term": current_term,
                        "suggested_alias": "" if resolved else normalized,
                        "suggested_alias_type": (
                            "alternative" if not resolved else resolution.via
                        ),
                    }
                )

        self.stdout.write(
            self.style.SUCCESS(
                f"Extracted {sum(summary[(code, 'values')] for code, _ in FIELD_MAP.values())} "
                f"distinct values from {total_rows:,} rows into {output}"
            )
        )
        for domain_code in sorted({code for code, _term in FIELD_MAP.values()}):
            self.stdout.write(
                f"  {domain_code}: {summary[(domain_code, 'values')]} distinct, "
                f"{summary[(domain_code, 'resolved')]} resolved, "
                f"{summary[(domain_code, 'unresolved')]} unresolved, "
                f"{summary[(domain_code, 'tokens')]} tokens"
            )
