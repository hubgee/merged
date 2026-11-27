from django.core.management.base import BaseCommand, CommandError

from data_management.models import DataBatch
from data_management.services import import_batch


class Command(BaseCommand):
    help = "Import DataBatch.uploaded_file into RawCase/ValidatedCase records."

    def add_arguments(self, parser):
        parser.add_argument(
            "batch_number",
            nargs="*",
            help="One or more DataBatch batch numbers to import.",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            dest="import_all",
            help="Import all batches that have an uploaded file.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Re-run a batch that already has imported cases (no duplicate rows are created).",
        )

    def handle(self, *args, **options):
        if options["import_all"]:
            batches = DataBatch.objects.exclude(uploaded_file="").order_by("-upload_date")
        elif options["batch_number"]:
            batches = DataBatch.objects.filter(batch_number__in=options["batch_number"])
            if batches.count() != len(set(options["batch_number"])):
                raise CommandError("One or more batch numbers were not found.")
        else:
            raise CommandError("Provide a batch number or use --all.")

        if not batches.exists():
            self.stdout.write("No batches to import.")
            return

        for batch in batches:
            result = import_batch(batch, force=bool(options.get("force")))
            if result["skipped"]:
                self.stdout.write(self.style.WARNING(f"{batch.batch_number}: {result['message']}"))
            elif result["status"] == DataBatch.Status.FAILED:
                self.stderr.write(self.style.ERROR(f"{batch.batch_number}: {result['message']}"))
            else:
                self.stdout.write(self.style.SUCCESS(
                    f"{batch.batch_number}: {result['message']}"
                ))
