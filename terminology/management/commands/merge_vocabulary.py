"""Merge high-confidence duplicate terminology values into canonical terms.

Rules live in terminology/data/vocabulary_merge_rules.csv. Each matching source
term is repointed to the canonical term, converted into an alias, and deleted.
The command is idempotent: canonical terms are skipped, so it is safe to rerun.
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from pathlib import Path

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from terminology.models import HarmonizedTerm, TermAlias, TerminologyDomain
from terminology.services import clear_term_cache, normalize_value

DEFAULT_RULES = (
    Path(__file__).resolve().parents[2] / "data" / "vocabulary_merge_rules.csv"
)
REQUIRED_COLUMNS = {"domain_code", "canonical_term", "match_type", "pattern"}
VALID_MATCH_TYPES = {"exact", "contains"}


def _load_rules(path: Path):
    rules = defaultdict(lambda: {"exact": [], "contains": []})
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise CommandError(f"Rules CSV is missing columns: {', '.join(sorted(missing))}")
        for line_number, row in enumerate(reader, start=2):
            domain_code = (row.get("domain_code") or "").strip()
            canonical = normalize_value(row.get("canonical_term"))
            pattern = normalize_value(row.get("pattern"))
            match_type = (row.get("match_type") or "").strip().lower()
            alias_type = (
                (row.get("alias_type") or "").strip()
                or TermAlias.AliasType.ALTERNATIVE
            )
            if match_type not in VALID_MATCH_TYPES:
                raise CommandError(f"Line {line_number}: invalid match_type '{match_type}'.")
            if not domain_code or not canonical or not pattern:
                raise CommandError(f"Line {line_number}: domain, canonical term and pattern are required.")
            rules[domain_code][match_type].append(
                {
                    "canonical": canonical,
                    "pattern": pattern,
                    "alias_type": alias_type,
                }
            )
    for domain_code in rules:
        rules[domain_code]["contains"].sort(
            key=lambda row: len(row["pattern"]), reverse=True
        )
    return rules


def _match_rule(term, rule_set):
    normalized = normalize_value(term.preferred_term)
    folded = normalized.casefold()
    for rule in rule_set["exact"]:
        if folded == rule["pattern"].casefold():
            return rule
    for rule in rule_set["contains"]:
        if rule["pattern"].casefold() in folded:
            return rule
    return None


def _find_target(domain, canonical_name, user, *, create):
    target = (
        HarmonizedTerm.objects.filter(
            domain=domain,
            preferred_term__iexact=canonical_name,
        )
        .order_by("id")
        .first()
    )
    if target is None and create:
        target = HarmonizedTerm.objects.create(
            domain=domain,
            preferred_term=canonical_name,
            created_by=user,
        )
        return target, True
    return target, False


class Command(BaseCommand):
    help = "Merge high-confidence duplicate terminology values into canonical terms."

    def add_arguments(self, parser):
        parser.add_argument(
            "--rules",
            default=str(DEFAULT_RULES),
            help="Merge-rules CSV (default: terminology/data/vocabulary_merge_rules.csv).",
        )
        parser.add_argument("--domain", help="Only process this domain code.")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report planned merges without changing the database.",
        )
        parser.add_argument("--created-by", help="Optional username for newly created canonical terms.")

    def handle(self, *args, **options):
        rules_path = Path(options["rules"])
        if not rules_path.exists():
            raise CommandError(f"Rules file not found: {rules_path}")

        user = None
        if options["created_by"]:
            user_model = get_user_model()
            try:
                user = user_model.objects.get(username=options["created_by"])
            except user_model.DoesNotExist as exc:
                raise CommandError(f"User not found: {options['created_by']}") from exc

        rules = _load_rules(rules_path)
        domains = {
            domain.code: domain
            for domain in TerminologyDomain.objects.filter(is_active=True)
        }
        selected = [options["domain"]] if options["domain"] else sorted(rules)
        for code in selected:
            if code not in domains:
                raise CommandError(f"Unknown or inactive domain: {code}")

        merged = Counter()
        aliases_created = 0
        aliases_updated = 0
        aliases_removed = 0
        targets_created = 0
        samples = []

        def merge(source, target, alias_type):
            nonlocal aliases_created, aliases_updated, aliases_removed
            if source.pk == target.pk:
                return
            source_name = normalize_value(source.preferred_term)
            target_name = normalize_value(target.preferred_term)
            if source_name.casefold() != target_name.casefold():
                _alias, created = TermAlias.objects.update_or_create(
                    domain=target.domain,
                    alias__iexact=source_name,
                    defaults={
                        "alias": source_name,
                        "term": target,
                        "alias_type": alias_type,
                        "is_active": True,
                    },
                )
                if created:
                    aliases_created += 1
                else:
                    aliases_updated += 1

            for alias in list(TermAlias.objects.filter(term=source)):
                conflict = (
                    TermAlias.objects.filter(
                        domain=alias.domain,
                        alias__iexact=alias.alias,
                    )
                    .exclude(pk=alias.pk)
                    .exists()
                )
                if conflict or alias.alias.casefold() == target_name.casefold():
                    alias.delete()
                    aliases_removed += 1
                else:
                    alias.term = target
                    alias.save(update_fields=["term"])

            for model in apps.get_models():
                if model is TermAlias:
                    continue
                for field in model._meta.concrete_fields:
                    if (
                        getattr(field, "many_to_one", False)
                        and field.remote_field
                        and field.remote_field.model is HarmonizedTerm
                    ):
                        model.objects.filter(**{field.name: source}).update(
                            **{field.name: target}
                        )
            source.delete()

        def plan():
            for domain_code in selected:
                domain = domains[domain_code]
                for term in list(
                    HarmonizedTerm.objects.filter(domain=domain).order_by("id")
                ):
                    rule = _match_rule(term, rules[domain_code])
                    if rule is None:
                        continue
                    target, created = _find_target(
                        domain, rule["canonical"], user, create=False
                    )
                    if created or target is not None and target.pk == term.pk:
                        continue
                    yield domain_code, term, target, rule, created

        if options["dry_run"]:
            for domain_code, term, _target, rule, _created in plan():
                merged[domain_code] += 1
                if len(samples) < 30:
                    samples.append(
                        f"{domain_code}: {term.preferred_term!r} -> {rule['canonical']!r}"
                    )
            self.stdout.write(
                self.style.WARNING(
                    f"Dry run: would merge {sum(merged.values())} term(s); no changes written."
                )
            )
            for domain_code in selected:
                self.stdout.write(f"  {domain_code}: {merged[domain_code]}")
            for sample in samples:
                self.stdout.write(f"  {sample}")
            return

        with transaction.atomic():
            for domain_code, term, _planned_target, rule, _created in plan():
                target, created = _find_target(
                    domains[domain_code], rule["canonical"], user, create=True
                )
                if target is None or target.pk == term.pk:
                    continue
                if created:
                    targets_created += 1
                merge(term, target, rule["alias_type"])
                merged[domain_code] += 1

        clear_term_cache()
        self.stdout.write(
            self.style.SUCCESS(
                f"Merged {sum(merged.values())} term(s); "
                f"{aliases_created} alias(es) created, {aliases_updated} updated, "
                f"{aliases_removed} removed, {targets_created} canonical term(s) created."
            )
        )
        for domain_code in selected:
            self.stdout.write(f"  {domain_code}: {merged[domain_code]}")
