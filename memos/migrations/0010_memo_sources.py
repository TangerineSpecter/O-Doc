from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('memos', '0009_diaryentry_image_asset_ids'),
    ]

    operations = [
        migrations.AddField(
            model_name='memo',
            name='sources',
            field=models.JSONField(blank=True, db_comment='关联的外部参考链接或站内笔记来源快照', default=list, verbose_name='关联来源'),
        ),
    ]
