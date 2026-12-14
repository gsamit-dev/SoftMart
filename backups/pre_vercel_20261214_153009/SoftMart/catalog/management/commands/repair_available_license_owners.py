from django.core.management.base import BaseCommand
from django.db import transaction

from catalog.models import License


class Command(BaseCommand):
    help = (
        'Clear stale owner/assignment metadata from available catalog licenses. '
        'Use --apply to write changes; the default is a dry run.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply', action='store_true',
            help='Apply the repair after reviewing the dry-run count.',
        )

    def handle(self, *args, **options):
        candidates = License.objects.filter(
            status='available', owner__isnull=False, order__isnull=True,
            soft_purchase__isnull=True, assigned_at__isnull=True,
            valid_from__isnull=True, expires_at__isnull=True,
        )
        count = candidates.count()
        if not options['apply']:
            self.stdout.write(f'Dry run: {count} available licenses have stale owner metadata; no rows changed.')
            return

        with transaction.atomic():
            locked = list(candidates.select_for_update().order_by('pk'))
            repaired = 0
            for license_item in locked:
                # Recheck after acquiring the row lock so a concurrently assigned key is untouched.
                if (
                    license_item.status == 'available' and license_item.owner_id
                    and not license_item.order_id and not license_item.soft_purchase_id
                    and not license_item.assigned_at and not license_item.valid_from
                    and not license_item.expires_at
                ):
                    license_item.owner = None
                    license_item.save(update_fields=['owner', 'updated_at'])
                    repaired += 1
        self.stdout.write(self.style.SUCCESS(f'Repaired {repaired} available licenses; no license keys or purchase records were deleted.'))
