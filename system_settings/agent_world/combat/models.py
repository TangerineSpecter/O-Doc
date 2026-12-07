"""Business records sync; execution permissions and leases remain device-local."""
import uuid
from django.db import models
from django.utils import timezone
from ..life_models import LifeTimedModel


MIN_DAILY_EXPLORATION_MINUTES = 30
MAX_DAILY_EXPLORATION_MINUTES = 24 * 60


def identity():
    return uuid.uuid4().hex


class CombatCatalog(LifeTimedModel):
    id = models.CharField(primary_key=True, max_length=64)
    digest = models.CharField(max_length=64)
    tables = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=timezone.now)


class CombatConfig(LifeTimedModel):
    id = models.CharField(primary_key=True, max_length=40)
    daily_minutes = models.PositiveIntegerField(default=120)
    requests = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)


class CombatProfile(LifeTimedModel):
    id = models.CharField(primary_key=True, max_length=40)
    owner_id = models.CharField(max_length=40, db_index=True)
    actor_name = models.CharField(max_length=50)
    catalog_id = models.CharField(max_length=64)
    progression = models.JSONField(default=dict)
    loadout = models.JSONField(default=dict)
    hp = models.PositiveIntegerField(default=104)
    mp = models.PositiveIntegerField(default=62)
    recovered_at = models.DateTimeField(default=timezone.now)
    rest_until = models.DateTimeField(null=True)
    loot_progress = models.JSONField(default=dict)
    discoveries = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['rest_until'], name='combat_profile_rest_until'),
        ]


class EquipmentInstance(LifeTimedModel):
    id = models.CharField(primary_key=True, max_length=64, default=identity)
    owner_id = models.CharField(max_length=40, db_index=True)
    actor_id = models.CharField(max_length=40, db_index=True)
    catalog_id = models.CharField(max_length=64)
    template_id = models.CharField(max_length=64)
    snapshot = models.JSONField(default=dict)
    rules = models.JSONField(default=dict)
    value = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    bound = models.BooleanField(default=False)
    locked = models.BooleanField(default=False)
    sold = models.BooleanField(default=False)
    retained_for_adventure = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if self._state.adding and not self.rules:
            from .equipment_snapshot import rules_for
            from .store import current
            self.rules = rules_for(current(self.catalog_id), self.template_id, self.snapshot, bound=self.bound)
        super().save(*args, **kwargs)


class Exploration(LifeTimedModel):
    id = models.CharField(primary_key=True, max_length=64)
    owner_id = models.CharField(max_length=40, db_index=True)
    actor_id = models.CharField(max_length=40, db_index=True)
    actor_name = models.CharField(max_length=50)
    catalog_id = models.CharField(max_length=64)
    life_item_id = models.CharField(max_length=64, blank=True)
    record_id = models.CharField(max_length=40, blank=True)
    status = models.CharField(max_length=24, default='preparing', db_index=True)
    phase = models.CharField(max_length=24, default='preparing')
    reason = models.CharField(max_length=500, blank=True)
    duration_seconds = models.PositiveIntegerField(default=1800)
    elapsed_seconds = models.PositiveIntegerField(default=0)
    revision = models.PositiveIntegerField(default=0)
    snapshot = models.JSONField(default=dict)
    state = models.JSONField(default=dict)
    result = models.JSONField(default=dict)
    next_tick_at = models.DateTimeField(null=True, db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    ended_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['actor_id'], condition=models.Q(status__in=['preparing', 'active', 'paused', 'settling']), name='combat_single_open_actor')]
        indexes = [
            models.Index(fields=['owner_id', 'status', 'updated_at'], name='combat_exp_owner_stat_upd'),
        ]


class CombatEncounter(LifeTimedModel):
    id = models.CharField(primary_key=True, max_length=100)
    exploration_id = models.CharField(max_length=64, db_index=True)
    owner_id = models.CharField(max_length=40, db_index=True)
    actor_id = models.CharField(max_length=40, db_index=True)
    number = models.PositiveIntegerField()
    monster = models.JSONField(default=dict)
    result = models.JSONField(default=dict)
    started_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True)


class CombatFact(LifeTimedModel):
    """Append-only actor chain, also records round, growth, supply and reward provenance."""
    id = models.CharField(primary_key=True, max_length=140)
    owner_id = models.CharField(max_length=40, db_index=True)
    actor_id = models.CharField(max_length=40, db_index=True)
    exploration_id = models.CharField(max_length=64, blank=True, db_index=True)
    sequence = models.PositiveBigIntegerField()
    kind = models.CharField(max_length=24)
    elapsed_seconds = models.PositiveIntegerField(default=0)
    payload = models.JSONField(default=dict)
    previous_hash = models.CharField(max_length=64, blank=True)
    digest = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['actor_id', 'sequence'], name='combat_actor_fact_sequence')]
        ordering = ['sequence']
        indexes = [
            models.Index(fields=['owner_id', 'actor_id', 'kind'], name='combat_fact_owner_act_kind'),
        ]


class CombatIntegrity(models.Model):
    id = models.CharField(primary_key=True, max_length=40)
    owner_id = models.CharField(max_length=40, db_index=True)
    head = models.PositiveBigIntegerField(default=0)
    digest = models.CharField(max_length=64, blank=True)
    frame = models.CharField(max_length=64, blank=True)
    # 归档只发生在检查点边界：sequence <= archive_sequence 的事实已删除，
    # 链从 archive_digest 继续校验，archive_stock 保存被删事实的物资净变化。
    archive_sequence = models.PositiveBigIntegerField(default=0)
    archive_digest = models.CharField(max_length=64, blank=True, default='')
    archive_stock = models.JSONField(default=dict, blank=True)
    # 暂存未封账日期已归档探索的战斗日汇总（随每日封账自动裁剪），使战斗结束即可归档而不依赖每日封账。
    archive_days = models.JSONField(default=dict, blank=True)


class CombatRuntime(models.Model):
    id = models.CharField(primary_key=True, max_length=64)
    owner_id = models.CharField(max_length=40, blank=True)
    authorized = models.BooleanField(default=False)
    auto_enabled = models.BooleanField(default=False)  # Legacy local setting; scheduling now uses task and world-runner enablement.
    requests = models.JSONField(default=dict)
    promotion_pending = models.BooleanField(default=False)
    token = models.CharField(max_length=64, blank=True)
    until = models.DateTimeField(null=True)
