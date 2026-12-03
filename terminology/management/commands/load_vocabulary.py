"""Load an approved terminology mapping into HarmonizedTerm/TermAlias.

The command is idempotent and safe to rerun. It never deletes existing terms
or aliases; it only creates missing canonical terms and upserts aliases.
"""

from __future__ import annotations

import csv
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from terminology.models import HarmonizedTerm, TermAlias, TerminologyDomain
from terminology.services import clear_term_cache, normalize_value

REQUIRED_COLUMNS = {"domain_code", "preferred_term", "alias", "alias_type"}


class Command(BaseCommand):
    help = "Bulk-load canonical terms and aliases from an approved mapping CSV."

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="Approved mapping CSV.")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate the file and report what would be loaded without writing.",
        )
        parser.add_argument(
            "--created-by",
            help="Optional username recorded as creator of new terms.",
        )

    def handle(self, *args, **options):
        path = Path(options["file"])
        if not path.exists():
            raise CommandError(f"Mapping file not found: {path}")

        user = None
        if options["created_by"]:
            user_model = get_user_model()
            try:
                user = user_model.objects.get(username=options["created_by"])
            except user_model.DoesNotExist as exc:
                raise CommandError(
                    f"User not found: {options['created_by']}"
                ) from exc

        domains = {domain.code: domain for domain in TerminologyDomain.objects.filter(is_active=True)}
        valid_alias_types = {value for value, _label in TermAlias.AliasType.choices}

        counts = {
            "term_rows": 0,
            "terms_created": 0,
            "aliases_created": 0,
            "aliases_updated": 0,
            "aliases_skipped": 0,
        }

        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
            if missing:
                raise CommandError(f"Mapping CSV is missing columns: {', '.join(sorted(missing))}")

            rows = []
            for line_number, row in enumerate(reader, start=2):
                domain_code = (row.get("domain_code") or "").strip()
                preferred = normalize_value(row.get("preferred_term"))
                alias = normalize_value(row.get("alias"))
                alias_type = (row.get("alias_type") or "").strip() or TermAlias.AliasType.ALTERNATIVE

                if domain_code not in domains:
                    raise CommandError(f"Line {line_number}: unknown inactive domain '{domain_code}'.")
                if not preferred:
                    raise CommandError(f"Line {line_number}: preferred_term is required.")
                if alias_type not in valid_alias_types:
                    raise CommandError(f"Line {line_number}: invalid alias_type '{alias_type}'.")
                if alias and alias.casefold() == preferred.casefold():
                    counts["aliases_skipped"] += 1
                    continue
                rows.append((line_number, domains[domain_code], preferred, alias, alias_type))

        if options["dry_run"]:
            self.stdout.write(
                self.style.WARNING(
                    f"Dry run: {len(rows)} valid row(s); no changes written."
                )
            )
            return

        with transaction.atomic():
            for _line_number, domain, preferred, alias, alias_type in rows:
                term, created = HarmonizedTerm.objects.get_or_create(
                    domain=domain,
                    preferred_term=preferred,
                    defaults={"created_by": user} if user else {},
                )
                counts["term_rows"] += 1
                if created:
                    counts["terms_created"] += 1
                if not alias:
                    continue
                alias_obj, alias_created = TermAlias.objects.update_or_create(
                    domain=domain,
                    alias__iexact=alias,
                    defaults={
                        "alias": alias,
                        "term": term,
                        "alias_type": alias_type,
                        "is_active": True,
                    },
                )
                if alias_created:
                    counts["aliases_created"] += 1
                else:
                    counts["aliases_updated"] += 1

        clear_term_cache()
        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded {counts['term_rows']} term row(s): "
                f"{counts['terms_created']} created, {counts['aliases_created']} aliases created, "
                f"{counts['aliases_updated']} aliases updated, "
                f"{counts['aliases_skipped']} aliases skipped."
            )
        )
