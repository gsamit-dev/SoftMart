from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Notification


class MarkAllReadTests(TestCase):
    def test_marks_notifications_read_and_redirects_to_notification_list(self):
        user = get_user_model().objects.create_user(
            email='notifications@example.com',
            username='notifications-user',
            password='test-password',
        )
        notification = Notification.objects.create(user=user, message='New update')
        self.client.force_login(user)

        response = self.client.post(reverse('notifications:mark_read'))

        self.assertRedirects(response, reverse('notifications:list'))
        notification.refresh_from_db()
        self.assertTrue(notification.is_read)
