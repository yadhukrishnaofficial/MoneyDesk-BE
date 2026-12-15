from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from accounts.views import GUEST_IDLE_DAYS


class Command(BaseCommand):
    help = "Deletes guest users (and all their data) who have not opened the app for a while. Run it daily."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=GUEST_IDLE_DAYS, help=f"Idle days before removal (default {GUEST_IDLE_DAYS}).")
        parser.add_argument("--dry-run", action="store_true", help="Only report how many would be deleted.")

    def handle(self, *args, days, dry_run, **options):
        cutoff = timezone.now() - timedelta(days=days)
        stale = User.objects.filter(is_guest=True).filter(Q(last_login__lt=cutoff) | Q(last_login__isnull=True, date_joined__lt=cutoff))
        count = stale.count()
        if dry_run:
            self.stdout.write(f"{count} guest(s) idle for more than {days} days would be deleted.")
            return
        for user in stale.iterator():
            user.delete()
        self.stdout.write(self.style.SUCCESS(f"Deleted {count} guest(s) idle for more than {days} days."))
