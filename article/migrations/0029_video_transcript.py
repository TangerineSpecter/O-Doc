from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('article', '0028_video_notes')]
    operations = [
        migrations.CreateModel(
            name='VideoTranscript',
            fields=[
                ('article', models.OneToOneField(on_delete=models.CASCADE, primary_key=True,
                                               related_name='video_transcript', serialize=False, to='article.article')),
                ('timeline', models.JSONField()),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
        ),
    ]
