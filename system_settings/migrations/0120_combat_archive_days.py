from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('system_settings', '0119_workshop_archive_baselines')]

    operations = [
        migrations.AddField('combatintegrity', 'archive_days', models.JSONField(blank=True, default=dict)),
    ]
