"""
Daily installment job. Schedule it once a day, e.g. with cron:

    5 6 * * *  cd /path/to/seminary && venv/bin/python manage.py process_installments

It sends reminder emails before each due date and a notice on the due date.
Portal access is checked live on every request, so locking and unlocking do not
depend on this job running. Safe to run more than once a day.
"""
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from home.installments import reconcile_unapplied_payments, run_daily


class Command(BaseCommand):
    help = "Send installment reminders and due-date notices; re-apply any confirmed plan payment not yet applied."

    def add_arguments(self, parser):
        parser.add_argument("--date", help="Run as if today were YYYY-MM-DD (testing only).")
        parser.add_argument("--dry-run", action="store_true", help="List what would be sent without sending.")

    def handle(self, *args, **opts):
        today = None
        if opts.get("date"):
            try:
                today = date.fromisoformat(opts["date"])
            except ValueError:
                raise CommandError("--date must be YYYY-MM-DD")
        if not opts["dry_run"]:
            fixed = reconcile_unapplied_payments()
            if fixed:
                self.stdout.write(f"Applied {fixed} confirmed plan payment(s) that had not been applied.")
        result = run_daily(today=today, dry_run=opts["dry_run"], stdout=self.stdout)
        self.stdout.write(self.style.SUCCESS(
            f"Upcoming reminders: {result['upcoming']}, due-date notices: {result['due']}, failed: {result['failed']}"
        ))
