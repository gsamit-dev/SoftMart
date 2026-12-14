from django.urls import path
from .views import mark_all_read, notification_count, notification_list

app_name = 'notifications'

urlpatterns = [
    path('notifications/', notification_list, name='list'),
    path('notifications/count/', notification_count, name='count'),
    path('notifications/mark-read/', mark_all_read, name='mark_read'),
]
