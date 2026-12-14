from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0002_notification_target_url'),
    ]

    operations = [
        migrations.AddField(
            model_name='notification',
            name='target_label',
            field=models.CharField(blank=True, max_length=40),
        ),
    ]
