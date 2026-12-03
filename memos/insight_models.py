from django.db import models


class MemoInsight(models.Model):
    id = models.CharField(primary_key=True, max_length=32)
    owner_id = models.CharField(max_length=80, db_index=True)
    scheme = models.CharField(max_length=32)
    scope = models.JSONField()
    model_id = models.CharField(max_length=40)
    note_count = models.PositiveIntegerField()
    result = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class MemoInsightJob(models.Model):
    id = models.CharField(primary_key=True, max_length=32)
    owner_id = models.CharField(max_length=80, db_index=True)
    scheme = models.CharField(max_length=32)
    scope = models.JSONField()
    model_id = models.CharField(max_length=40)
    note_count = models.PositiveIntegerField()
    materials = models.JSONField(default=list)
    status = models.CharField(max_length=12, default='pending')
    processed_count = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=200, blank=True, default='')
    expires_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)
