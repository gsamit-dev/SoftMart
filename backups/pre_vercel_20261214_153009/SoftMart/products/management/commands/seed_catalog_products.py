import os
import zipfile

from PIL import Image, ImageDraw, ImageFont

from django.core.management.base import BaseCommand

from accounts.models import User
from catalog.models import Category, License, Product, ProductFeature

PRODUCTS = [
    {
        'title': 'WinBoost Ultimate',
        'short_description': 'Complete Windows optimization suite for maximum performance.',
        'description': 'WinBoost Ultimate cleans junk, repairs registry, manages startup, and boosts RAM. Includes a real-time performance monitor and one-click optimization wizard.',
        'price': '1199',
        'discount_price': '899',
        'category': 'Utilities',
        'license_type': 'Lifetime',
        'duration_days': 36500,
        'version': '5.2',
        'os': 'windows',
        'stock': 50,
        'color': (255, 140, 0),
        'icon': 'WB',
        'features': ['One-click PC optimization', 'Registry cleaner & repair', 'RAM booster', 'Startup manager', 'Real-time performance monitor'],
    },
    {
        'title': 'SecureVPN Pro',
        'short_description': 'Fast & private VPN with 50+ server locations worldwide.',
        'description': 'SecureVPN Pro encrypts your internet connection and hides your IP. Choose from 50+ server locations, enjoy unlimited bandwidth, and browse safely on any network.',
        'price': '1599',
        'discount_price': '1199',
        'category': 'Security',
        'license_type': '1 Year',
        'duration_days': 365,
        'version': '3.1',
        'os': 'multi',
        'stock': 100,
        'color': (30, 100, 200),
        'icon': 'VPN',
        'features': ['50+ server locations', 'AES-256 encryption', 'No-log policy', 'Unlimited bandwidth', 'Windows, Mac & Android'],
    },
    {
        'title': 'VideoEdit Master',
        'short_description': 'Professional video editor with 4K export and effects library.',
        'description': 'VideoEdit Master is a full-featured video editing suite. Cut, trim, add transitions, apply color grading, and export in 4K. Includes 200+ effects and royalty-free music.',
        'price': '3499',
        'discount_price': '2499',
        'category': 'Design',
        'license_type': 'Lifetime',
        'duration_days': 36500,
        'version': '2.8',
        'os': 'windows',
        'stock': 30,
        'color': (160, 30, 180),
        'icon': 'VE',
        'features': ['4K video export', '200+ transitions & effects', 'Color grading tools', 'Royalty-free music library', 'Multi-track timeline'],
    },
    {
        'title': 'PDF Master Pro',
        'short_description': 'Edit, convert, merge and sign PDF files with ease.',
        'description': 'PDF Master Pro lets you edit text and images in PDFs, convert Word/Excel to PDF, merge multiple files, add digital signatures, and protect documents with passwords.',
        'price': '999',
        'discount_price': '0',
        'category': 'Productivity',
        'license_type': 'Lifetime',
        'duration_days': 36500,
        'version': '4.0',
        'os': 'windows',
        'stock': 75,
        'color': (200, 50, 50),
        'icon': 'PDF',
        'features': ['Edit PDF text & images', 'Convert Word/Excel to PDF', 'Merge & split PDFs', 'Digital signature support', 'Password protection'],
    },
    {
        'title': 'AudioPro Studio',
        'short_description': 'Multi-track audio editor and music production software.',
        'description': 'AudioPro Studio is a professional DAW for recording, mixing, and mastering audio. Supports VST plugins, MIDI, and exports in MP3, WAV, FLAC formats.',
        'price': '2799',
        'discount_price': '1999',
        'category': 'Utilities',
        'license_type': 'Lifetime',
        'duration_days': 36500,
        'version': '6.5',
        'os': 'windows',
        'stock': 40,
        'color': (20, 160, 120),
        'icon': 'AP',
        'features': ['Multi-track recording', 'VST plugin support', 'MIDI editor', 'Noise reduction tools', 'Export MP3, WAV, FLAC'],
    },
    {
        'title': 'PassKeeper Vault',
        'short_description': 'Secure password manager with auto-fill and breach alerts.',
        'description': 'PassKeeper Vault stores all your passwords in an AES-256 encrypted vault. Auto-fill logins, generate strong passwords, and get instant alerts if your accounts are breached.',
        'price': '799',
        'discount_price': '599',
        'category': 'Security',
        'license_type': '1 Year',
        'duration_days': 365,
        'version': '2.3',
        'os': 'multi',
        'stock': 200,
        'color': (50, 180, 80),
        'icon': 'PK',
        'features': ['AES-256 encrypted vault', 'Auto-fill passwords', 'Strong password generator', 'Breach alert notifications', 'Windows, Mac & browser extension'],
    },
]


def make_image(path, text, bg_color):
    img = Image.new('RGB', (400, 300), color=bg_color)
    draw = ImageDraw.Draw(img)
    for i in range(100):
        alpha = int(i * 1.5)
        r = max(0, bg_color[0] - alpha // 3)
        g = max(0, bg_color[1] - alpha // 3)
        b = max(0, bg_color[2] - alpha // 3)
        draw.rectangle([(0, 200 + i), (400, 201 + i)], fill=(r, g, b))
    try:
        font_big = ImageFont.truetype('arial.ttf', 72)
        font_small = ImageFont.truetype('arial.ttf', 18)
    except Exception:
        font_big = ImageFont.load_default()
        font_small = ImageFont.load_default()
    draw.ellipse([(140, 60), (260, 180)], fill=(255, 255, 255, 40))
    bbox = draw.textbbox((0, 0), text, font=font_big)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((400 - tw) / 2, (240 - th) / 2 - 20), text, fill=(255, 255, 255), font=font_big)
    draw.rectangle([(0, 260), (400, 300)], fill=(0, 0, 0, 80))
    label = 'SoftMart'
    bbox2 = draw.textbbox((0, 0), label, font=font_small)
    draw.text(((400 - (bbox2[2] - bbox2[0])) / 2, 272), label, fill=(200, 210, 255), font=font_small)
    img.save(path, 'PNG')


class Command(BaseCommand):
    help = 'Seed demo catalog (physical) products with images and licenses'

    def handle(self, *args, **kwargs):
        seller = User.objects.filter(role='seller').first()
        if not seller:
            self.stdout.write(self.style.ERROR('No seller found. Create a seller account first.'))
            return

        img_dir = os.path.join('media', 'products')
        file_dir = os.path.join('private_media', 'products', 'files')
        os.makedirs(img_dir, exist_ok=True)
        os.makedirs(file_dir, exist_ok=True)

        for data in PRODUCTS:
            if Product.objects.filter(title=data['title']).exists():
                self.stdout.write(f"Skip: {data['title']}")
                continue

            cat, _ = Category.objects.get_or_create(
                name=data['category'],
                defaults={'slug': data['category'].lower().replace(' ', '-'), 'is_active': True},
            )

            img_name = data['title'].replace(' ', '_') + '.png'
            img_path = os.path.join(img_dir, img_name)
            make_image(img_path, data['icon'], data['color'])

            zip_name = data['title'].replace(' ', '_') + '_v' + data['version'] + '.zip'
            zip_path = os.path.join(file_dir, zip_name)
            with zipfile.ZipFile(zip_path, 'w') as zf:
                zf.writestr('README.txt', f"{data['title']} v{data['version']}\n{data['short_description']}\n\nFeatures:\n" + '\n'.join(f'- {f}' for f in data['features']))
                zf.writestr('install.txt', 'Run setup.exe to install. Requires Windows 10 or later.')
                zf.writestr('license.txt', f"Product: {data['title']}\nLicense: {data['license_type']}")

            discount = int(data['discount_price']) if data['discount_price'] != '0' else 0

            p = Product(
                seller=seller,
                title=data['title'],
                short_description=data['short_description'],
                description=data['description'],
                category=cat,
                price=data['price'],
                discount_price=discount,
                stock=data['stock'],
                license_type=data['license_type'],
                duration_days=data['duration_days'],
                version=data['version'],
                operating_system=data['os'],
                status='published',
                is_featured=True,
            )
            p.image.name = f'products/{img_name}'
            p.file.name = f'products/files/{zip_name}'
            p.save()

            for feat in data['features']:
                ProductFeature.objects.create(product=p, text=feat)

            # create license keys for each stock unit
            import hashlib, secrets
            for _ in range(data['stock']):
                raw = secrets.token_hex(16).upper()
                key = f'{raw[:8]}-{raw[8:16]}-{raw[16:24]}-{raw[24:32]}'
                License.objects.create(
                    product=p,
                    key_hash=hashlib.sha256(key.encode()).hexdigest(),
                    key_preview=key[:8] + '-****-****-****',
                    status='available',
                )

            self.stdout.write(self.style.SUCCESS(f'Created: {p.title} | BDT {p.get_price()} | {data["stock"]} licenses'))

        self.stdout.write(self.style.SUCCESS('Done! All catalog products seeded.'))
