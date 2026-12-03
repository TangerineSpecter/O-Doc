from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('system_settings', '0116_data_archive_foundations')]

    operations = [
        migrations.AddField(
            model_name='agenttokenusagedaily',
            name='request_facts',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
