import hashlib
import secrets

from django.core.management.base import BaseCommand

from accounts.models import User
from catalog.models import Category, License, Product, ProductFeature

PRODUCTS = [
    {
        'title': 'Windows 11 Pro License Key',
        'short_description': 'Genuine Windows 11 Pro activation key. Lifetime license.',
        'description': 'Activate your Windows 11 Pro with this genuine digital license key. Supports clean install and upgrade. One key for one PC. Lifetime validity.',
        'price': 1499, 'discount_price': 999, 'stock': 50,
        'license_type': 'Lifetime', 'duration_days': 36500, 'version': '11',
        'features': ['Genuine Microsoft license', 'Lifetime activation', 'One PC activation', 'Supports clean install', 'Instant key delivery'],
    },
    {
        'title': 'Microsoft Office 2024 Home & Business',
        'short_description': 'Word, Excel, PowerPoint, Outlook — lifetime license key.',
        'description': 'Get the full Microsoft Office 2024 Home & Business suite with a genuine license key. Includes Word, Excel, PowerPoint, and Outlook. One-time purchase, no subscription.',
        'price': 2999, 'discount_price': 1999, 'stock': 40,
        'license_type': 'Lifetime', 'duration_days': 36500, 'version': '2024',
        'features': ['Word, Excel, PowerPoint, Outlook', 'Lifetime license — no subscription', 'One PC activation', 'Windows 10/11 compatible', 'Instant key delivery'],
    },
    {
        'title': 'Kaspersky Total Security — 1 Year',
        'short_description': 'Full protection for 1 device. Antivirus, VPN & password manager.',
        'description': 'Kaspersky Total Security provides complete protection against viruses, ransomware, phishing, and online threats. Includes VPN and password manager.',
        'price': 1299, 'discount_price': 899, 'stock': 100,
        'license_type': '1 Year', 'duration_days': 365, 'version': '2024',
        'features': ['Real-time antivirus protection', 'Ransomware & phishing shield', 'Built-in VPN', 'Password manager included', '1 device, 1 year license'],
    },
    {
        'title': 'Adobe Acrobat Pro DC — 1 Year',
        'short_description': 'Edit, convert, sign and protect PDF files professionally.',
        'description': 'Adobe Acrobat Pro DC lets you create, edit, convert, and sign PDFs with ease. Includes OCR, form creation, and cloud storage. 1 year subscription key.',
        'price': 3499, 'discount_price': 2499, 'stock': 30,
        'license_type': '1 Year', 'duration_days': 365, 'version': 'DC 2024',
        'features': ['Edit PDF text & images', 'Convert PDF to Word/Excel', 'Electronic signature', 'OCR text recognition', 'Adobe cloud storage included'],
    },
    {
        'title': 'Windows 10 Pro License Key',
        'short_description': 'Genuine Windows 10 Pro activation key. Lifetime license.',
        'description': 'Activate your Windows 10 Pro with this genuine digital license key. Supports both upgrade and clean install. Lifetime validity for one PC.',
        'price': 999, 'discount_price': 699, 'stock': 75,
        'license_type': 'Lifetime', 'duration_days': 36500, 'version': '10',
        'features': ['Genuine Microsoft license', 'Lifetime activation', 'One PC activation', 'Upgrade or clean install', 'Instant key delivery'],
    },
]


class Command(BaseCommand):
    help = 'Seed License Keys category with demo products'

    def handle(self, *args, **kwargs):
        seller = User.objects.filter(role='seller').first()
        if not seller:
            self.stdout.write(self.style.ERROR('No seller found.'))
            return

        cat, _ = Category.objects.get_or_create(
            slug='license-keys',
            defaults={
                'name': 'License Keys',
                'description': 'Genuine software license keys for Windows, Office, Antivirus and more.',
                'icon': '🔑',
                'is_active': True,
            }
        )

        for data in PRODUCTS:
            if Product.objects.filter(title=data['title']).exists():
                self.stdout.write(f"Skip: {data['title']}")
                continue

            p = Product.objects.create(
                seller=seller,
                category=cat,
                title=data['title'],
                short_description=data['short_description'],
                description=data['description'],
                price=data['price'],
                discount_price=data['discount_price'],
                stock=data['stock'],
                license_type=data['license_type'],
                duration_days=data['duration_days'],
                version=data['version'],
                operating_system='windows',
                status='published',
                is_featured=True,
            )

            for feat in data['features']:
                ProductFeature.objects.create(product=p, text=feat)

            for _ in range(data['stock']):
                raw = secrets.token_hex(16).upper()
                key = f'{raw[:8]}-{raw[8:16]}-{raw[16:24]}-{raw[24:32]}'
                License.objects.create(
                    product=p,
                    key_hash=hashlib.sha256(key.encode()).hexdigest(),
                    key_preview=key,  # full key stored in preview for delivery
                    status='available',
                )

            self.stdout.write(self.style.SUCCESS(
                f'Created: {p.title} | BDT {p.get_price()} | {data["stock"]} keys'
            ))

        self.stdout.write(self.style.SUCCESS('Done!'))
