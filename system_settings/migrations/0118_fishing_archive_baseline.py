from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('system_settings', '0117_token_daily_request_facts')]

    operations = [
        migrations.AddField('fishingintegrity', 'archived', models.JSONField(blank=True, default=dict)),
    ]
