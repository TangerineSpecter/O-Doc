from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('memos', '0010_memo_sources')]

    operations = [
        migrations.CreateModel(
            name='MemoInsight',
            fields=[
                ('id', models.CharField(max_length=32, primary_key=True, serialize=False)),
                ('owner_id', models.CharField(db_index=True, max_length=80)),
                ('scheme', models.CharField(max_length=32)),
                ('scope', models.JSONField()),
                ('model_id', models.CharField(max_length=40)),
                ('note_count', models.PositiveIntegerField()),
                ('result', models.JSONField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name='MemoInsightJob',
            fields=[
                ('id', models.CharField(max_length=32, primary_key=True, serialize=False)),
                ('owner_id', models.CharField(db_index=True, max_length=80)),
                ('scheme', models.CharField(max_length=32)),
                ('scope', models.JSONField()),
                ('model_id', models.CharField(max_length=40)),
                ('note_count', models.PositiveIntegerField()),
                ('materials', models.JSONField(default=list)),
                ('status', models.CharField(default='pending', max_length=12)),
                ('processed_count', models.PositiveIntegerField(default=0)),
                ('error', models.CharField(blank=True, default='', max_length=200)),
                ('expires_at', models.DateTimeField(null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
        ),
    ]
