"""Build a conservative approved-vocabulary mapping from a candidate report.

Values are grouped by domain and case-folded key, so case and whitespace
variants are canonicalized together. Semantic synonyms are intentionally not
merged automatically; that needs domain review.
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from terminology.services import normalize_value

MAPPING_COLUMNS = ["domain_code", "preferred_term", "alias", "alias_type", "source_count"]


def _all_upper(value: str) -> bool:
    letters = [char for char in value if char.isalpha()]
    return bool(letters) and all(char.isupper() for char in letters)


def _choose_preferred(values):
    """Choose the existing term, else the most frequent readable variant."""
    existing = Counter(
        row["current_term"] for row in values if row.get("current_term")
    )
    if existing:
        return existing.most_common(1)[0][0]

    ordered = sorted(
        values,
        key=lambda row: (
            -int(row.get("token_count") or 0),
            _all_upper(row["normalized_value"]),
            row["normalized_value"],
        ),
    )
    return ordered[0]["normalized_value"]


class Command(BaseCommand):
    help = "Convert an extracted candidate report into an approved mapping CSV."

    def add_arguments(self, parser):
        parser.add_argument("--candidates", required=True, help="Candidate CSV from extract_vocabulary_candidates.")
        parser.add_argument("--output", required=True, help="Approved mapping CSV to generate.")

    def handle(self, *args, **options):
        candidates = Path(options["candidates"])
        output = Path(options["output"])
        if not candidates.exists():
            raise CommandError(f"Candidate file not found: {candidates}")

        groups = defaultdict(list)
        with candidates.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            required = {"domain_code", "normalized_value", "casefold_key", "token_count", "current_term"}
            missing = required - set(reader.fieldnames or [])
            if missing:
                raise CommandError(f"Candidate CSV is missing columns: {', '.join(sorted(missing))}")
            for row in reader:
                normalized = normalize_value(row["normalized_value"])
                if not normalized:
                    continue
                key = (row["domain_code"], normalized.casefold())
                groups[key].append({**row, "normalized_value": normalized})

        output.parent.mkdir(parents=True, exist_ok=True)
        term_rows = 0
        alias_rows = 0
        with output.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=MAPPING_COLUMNS)
            writer.writeheader()
            for (domain_code, _key), values in sorted(groups.items()):
                preferred = normalize_value(_choose_preferred(values))
                source_count = sum(int(row.get("token_count") or 0) for row in values)
                writer.writerow(
                    {
                        "domain_code": domain_code,
                        "preferred_term": preferred,
                        "alias": "",
                        "alias_type": "",
                        "source_count": source_count,
                    }
                )
                term_rows += 1
                seen = {preferred.casefold()}
                for row in sorted(values, key=lambda item: -int(item.get("token_count") or 0)):
                    variant = row["normalized_value"]
                    if variant.casefold() in seen:
                        continue
                    seen.add(variant.casefold())
                    writer.writerow(
                        {
                            "domain_code": domain_code,
                            "preferred_term": preferred,
                            "alias": variant,
                            "alias_type": "alternative",
                            "source_count": row.get("token_count") or 0,
                        }
                    )
                    alias_rows += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Built {term_rows} canonical term row(s) and {alias_rows} alias row(s) "
                f"in {output}"
            )
        )
