from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('system_settings', '0118_fishing_archive_baseline')]

    operations = [
        migrations.AddField('cookingintegrity', 'archived', models.JSONField(blank=True, default=dict)),
        migrations.AddField('alchemyintegrity', 'archived', models.JSONField(blank=True, default=dict)),
        migrations.AddField('blacksmithintegrity', 'archived', models.JSONField(blank=True, default=dict)),
    ]
