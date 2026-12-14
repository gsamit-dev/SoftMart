from django.core.management.base import BaseCommand

from orders.services import expire_unpaid_orders


class Command(BaseCommand):
    help = 'Release inventory reserved by old catalog orders without submitted payments.'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=500)

    def handle(self, *args, **options):
        count = expire_unpaid_orders(limit=options['limit'])
        self.stdout.write(self.style.SUCCESS(f'Expired {count} unpaid order(s).'))
