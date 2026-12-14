from datetime import timedelta
from decimal import Decimal
import hashlib

from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from catalog.models import Category, License, Product
from dashboard.models import AdminActivityLog, RefundRequest, SellerPayout, SupportTicket
from notifications.models import Notification
from orders.models import FraudAssessment, Order, OrderItem, Review
from otp.models import OTP
from payments.models import Payment
from products.models import LicenseActivation, SoftProduct, SoftProductPurchase, SoftProductReview
from sellers.models import SellerProfile


class Command(BaseCommand):
    help = 'Create clearly labelled, repeat-safe sample data for every Admin Dashboard section.'

    @transaction.atomic
    def handle(self, *args, **options):
        admin = User.objects.filter(role=User.ROLE_ADMIN, is_staff=True).order_by('id').first()
        if not admin:
            self.stderr.write(self.style.ERROR('Create a staff admin account before seeding demo data.'))
            return

        def demo_user(email, name, role, status='active'):
            user, _ = User.objects.get_or_create(
                email=email,
                defaults={
                    'username': email.split('@')[0],
                    'full_name': name,
                    'role': role,
                    'account_status': status,
                    'is_active': status == 'active',
                    'is_email_verified': True,
                },
            )
            return user

        seller = demo_user('demo.seller@softmart.local', 'Demo Software Seller', User.ROLE_SELLER)
        pending_seller = demo_user('demo.pending.seller@softmart.local', 'Demo Pending Seller', User.ROLE_SELLER, 'pending')
        buyer = demo_user('demo.buyer@softmart.local', 'Demo Buyer', User.ROLE_CUSTOMER)
        second_buyer = demo_user('demo.buyer2@softmart.local', 'Demo Returning Buyer', User.ROLE_CUSTOMER)
        for user in (seller, pending_seller, buyer, second_buyer):
            user.set_unusable_password()
            user.save(update_fields=['password'])

        SellerProfile.objects.get_or_create(
            user=seller,
            defaults={'business_name': 'Demo Software Studio', 'store_name': 'Demo Store', 'description': 'Sample seller profile for dashboard preview.'},
        )
        SellerProfile.objects.get_or_create(
            user=pending_seller,
            defaults={'business_name': 'Pending Demo Studio', 'store_name': 'Pending Demo Store'},
        )

        root, _ = Category.objects.get_or_create(
            slug='demo-category',
            defaults={'name': 'Demo Category', 'description': 'Sample category for Admin Dashboard preview.', 'icon': 'bi-stars'},
        )
        child, _ = Category.objects.get_or_create(
            slug='demo-utilities',
            defaults={'name': 'Demo Utilities', 'parent': root, 'description': 'Sample subcategory.'},
        )

        catalog_products = {}
        for key, title, status, price in [
            ('paid', 'Demo Order - Paid', 'published', Decimal('890.00')),
            ('pending', 'Demo Order - Pending', 'published', Decimal('1290.00')),
            ('failed', 'Demo Order - Cancelled', 'published', Decimal('590.00')),
            ('approval', 'Demo Product - Pending Approval', 'pending', Decimal('1490.00')),
            ('archive', 'Demo Product - Archived', 'archived', Decimal('390.00')),
        ]:
            product, _ = Product.objects.get_or_create(
                slug=f'demo-{key}-admin-product',
                defaults={
                    'title': title,
                    'short_description': 'Clearly labelled sample product for the Admin Dashboard.',
                    'description': 'This is seeded demonstration content. It is not a live seller submission.',
                    'category': child,
                    'seller': pending_seller if key == 'approval' else seller,
                    'brand': 'SoftMart Demo',
                    'license_type': 'Demo license',
                    'duration_days': 365,
                    'price': price,
                    'discount_price': Decimal('0.00'),
                    'stock': 20,
                    'status': status,
                },
            )
            catalog_products[key] = product

        soft_source = SoftProduct.objects.order_by('id').first()
        if soft_source:
            soft_products = {}
            for key, title, status, price in [
                ('published', 'Demo Software - Published', 'published', Decimal('790.00')),
                ('pending', 'Demo Software - Pending Approval', 'pending', Decimal('990.00')),
                ('archived', 'Demo Software - Archived', 'archived', Decimal('490.00')),
            ]:
                item, _ = SoftProduct.objects.get_or_create(
                    slug=f'demo-admin-{key}-software',
                    defaults={
                        'seller': pending_seller if key == 'pending' else seller,
                        'title': title,
                        'short_description': 'Sample software for the Admin Dashboard preview.',
                        'description': 'Clearly labelled seeded demo data. This record is not a live listing.',
                        'price': price,
                        'version': 'DEMO-1.0',
                        'license_type': 'Demo license',
                        'duration_days': 365,
                        'operating_system': 'multi',
                        'category': child,
                        'image': soft_source.image.name if soft_source.image else '',
                        'file': soft_source.file.name,
                        'status': status,
                    },
                )
                soft_products[key] = item
        else:
            soft_products = {}

        def sample_order(key, product, status, payment_status, days_ago):
            order = Order.objects.filter(user=buyer, items__product=product).distinct().first()
            created = order is None
            if created:
                order = Order.objects.create(user=buyer, total_amount=product.get_price(), status=status)
                OrderItem.objects.create(
                    order=order,
                    product=product,
                    quantity=1,
                    unit_price=product.get_price(),
                    license_type=product.license_type,
                )
                Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(days=days_ago))
            payment, _ = Payment.objects.get_or_create(
                order=order,
                defaults={
                    'user': buyer,
                    'amount': order.total_amount,
                    'provider': 'demo',
                    'gateway_reference': f'DEMO-ORDER-{key.upper()}',
                    'status': payment_status,
                },
            )
            Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(days=days_ago))
            risk = {'paid': ('low', 5), 'pending': ('review', 42), 'failed': ('high', 86)}[key]
            FraudAssessment.objects.get_or_create(
                order=order,
                defaults={
                    'score': risk[1],
                    'risk_level': risk[0],
                    'reasons': ['Demo assessment for Admin Dashboard preview.'],
                    'reviewed': key != 'pending',
                    'staff_note': f'demo-seed:{key}',
                },
            )
            return order, payment

        paid_order, paid_payment = sample_order('paid', catalog_products['paid'], 'paid', 'paid', 2)
        pending_order, _ = sample_order('pending', catalog_products['pending'], 'pending', 'pending', 1)
        failed_order, failed_payment = sample_order('failed', catalog_products['failed'], 'cancelled', 'failed', 8)

        paid_license, _ = License.objects.get_or_create(
            order=paid_order,
            product=catalog_products['paid'],
            defaults={
                'key_hash': make_password('DEMO-ONLY-KEY-DO-NOT-USE'),
                'key_preview': 'DEMO-••••-PAID',
                'status': 'assigned',
                'owner': buyer,
                'expires_at': timezone.now() + timedelta(days=365),
            },
        )
        License.objects.get_or_create(
            product=catalog_products['pending'],
            order=pending_order,
            defaults={
                'key_hash': make_password('DEMO-ONLY-RESERVED-KEY'),
                'key_preview': 'DEMO-••••-WAIT',
                'status': 'reserved',
            },
        )
        for index in range(12):
            License.objects.get_or_create(
                product=catalog_products['paid'],
                key_preview=f'DEMO-AVAIL-{index + 1:02d}',
                defaults={'key_hash': make_password(f'DEMO-AVAILABLE-{index + 1:02d}'), 'status': 'available'},
            )

        if soft_products:
            paid_soft_purchase, _ = SoftProductPurchase.objects.get_or_create(
                buyer=buyer,
                product=soft_products['published'],
                defaults={'amount_paid': soft_products['published'].price, 'is_paid': True, 'risk_level': 'low'},
            )
            SoftProductPurchase.objects.filter(pk=paid_soft_purchase.pk).update(created_at=timezone.now() - timedelta(days=5))
            pending_soft_purchase, _ = SoftProductPurchase.objects.get_or_create(
                buyer=second_buyer,
                product=soft_products['published'],
                defaults={'amount_paid': soft_products['published'].price, 'is_paid': False, 'risk_level': 'review'},
            )
            activation, _ = LicenseActivation.objects.get_or_create(
                purchase=paid_soft_purchase,
                defaults={
                    'device_fingerprint_hash': hashlib.sha256(b'softmart-demo-device-fingerprint').hexdigest(),
                    'activated_at': timezone.now() - timedelta(days=5),
                    'expires_at': timezone.now() + timedelta(days=360),
                    'is_blocked': False,
                },
            )
            activation_otp_exists = OTP.objects.filter(activation=activation, purpose='device_activation').exists()
            if not activation_otp_exists:
                OTP.objects.create(
                    user=buyer,
                    activation=activation,
                    purpose='device_activation',
                    code=make_password('000000'),
                    expires_at=timezone.now() - timedelta(minutes=1),
                    attempts=1,
                    is_used=True,
                )
            if not SoftProductReview.objects.filter(user=buyer, product=soft_products['published']).exists():
                SoftProductReview.objects.create(
                    user=buyer,
                    product=soft_products['published'],
                    rating=5,
                    comment='Demo review: clear interface and smooth setup.',
                )

        if not Review.objects.filter(user=buyer, product=catalog_products['paid']).exists():
            Review.objects.create(
                user=buyer,
                product=catalog_products['paid'],
                rating=5,
                comment='Demo review: purchase and license details were easy to follow.',
            )
        reported_review, _ = Review.objects.get_or_create(
            user=second_buyer,
            product=catalog_products['paid'],
            defaults={
                'rating': 2,
                'comment': 'Demo reported review for moderation preview.',
                'is_reported': True,
                'report_reason': 'Demo report: sample moderation queue item.',
            },
        )

        ticket_data = [
            (buyer, 'Demo: order delivery question', 'Sample customer complaint for support queue preview.', 'open'),
            (seller, 'Demo: seller listing review', 'Sample seller support question about product approval.', 'in_progress'),
            (second_buyer, 'Demo: resolved license issue', 'Sample resolved complaint for status-filter preview.', 'resolved'),
        ]
        tickets = []
        for user, subject, message, status in ticket_data:
            ticket = SupportTicket.objects.filter(subject=subject, user=user).first()
            if not ticket:
                ticket = SupportTicket.objects.create(
                    user=user,
                    subject=subject,
                    message=message,
                    admin_reply='Demo admin reply: our team has reviewed this sample ticket.' if status == 'resolved' else '',
                    status=status,
                )
            tickets.append(ticket)

        refund = RefundRequest.objects.filter(payment=paid_payment).first()
        if not refund:
            refund = RefundRequest.objects.create(
                payment=paid_payment,
                reason='Demo refund request for the Admin Dashboard preview.',
                status='pending',
            )
        if not RefundRequest.objects.filter(payment=failed_payment).exists():
            RefundRequest.objects.create(
                payment=failed_payment,
                reason='Demo rejected refund request sample.',
                status='rejected',
                admin_note='Demo-only sample record.',
            )

        if not SellerPayout.objects.filter(seller=seller, reference='DEMO-PAYOUT-001').exists():
            SellerPayout.objects.create(
                seller=seller,
                amount=Decimal('50.00'),
                status='paid',
                reference='DEMO-PAYOUT-001',
                note='Demo payout record; no transfer was made.',
                recorded_by=admin,
            )
        if not SellerPayout.objects.filter(seller=seller, reference='DEMO-PAYOUT-002').exists():
            SellerPayout.objects.create(
                seller=seller,
                amount=Decimal('25.00'),
                status='pending',
                reference='DEMO-PAYOUT-002',
                note='Demo pending payout record; no transfer was made.',
                recorded_by=admin,
            )

        for action, target, detail in [
            ('seller_approve', seller.email, 'Demo seller approval history.'),
            ('seller_reject', pending_seller.email, 'Demo pending seller review history.'),
            ('product_approve', catalog_products['paid'].title, 'Demo product approval history.'),
            ('product_reject', catalog_products['approval'].title, 'Demo product moderation history.'),
            ('user_suspend', second_buyer.email, 'Demo account status history; account is not suspended.'),
            ('order_status', f'Order #{paid_order.id}', 'Demo order status history.'),
            ('refund_status', str(refund.pk), 'Demo refund review history.'),
            ('ticket_status', str(tickets[0].pk), 'Demo support ticket history.'),
            ('license_block', paid_license.key_preview, 'Demo license monitoring history; license remains active.'),
            ('payout_record', seller.email, 'Demo payout history; no transfer was made.'),
        ]:
            AdminActivityLog.objects.get_or_create(
                admin=admin,
                action=action,
                target=f'DEMO: {target}',
                defaults={'detail': detail},
            )

        Notification.objects.get_or_create(
            user=buyer,
            message='DEMO: Sample notification for the customer notification panel.',
        )
        Notification.objects.get_or_create(
            user=seller,
            message='DEMO: Sample notification for the seller notification panel.',
        )

        self.stdout.write(self.style.SUCCESS(
            'Admin Dashboard demo data is ready: demo customers/sellers, catalog and software listings, '
            'orders/payments, licenses/activation/OTP, reviews, refunds, tickets, payouts, notifications and audit logs.'
        ))
