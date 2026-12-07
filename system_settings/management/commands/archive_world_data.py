"""Safe, staged, idempotent archive & compression command for Agent World & Token Usage data."""
import json
from django.core.management.base import BaseCommand, CommandError

from system_settings.agent_world.alchemy_models import AlchemyOperation
from system_settings.agent_world.blacksmith_models import BlacksmithGoal, BlacksmithOperation
from system_settings.agent_world.combat.analytics_models import CombatPartySettlement
from system_settings.agent_world.combat.models import (
    CombatEncounter,
    CombatFact,
    CombatRuntime,
    EquipmentInstance,
    Exploration,
)
from system_settings.agent_world.combat.party_models import (
    AdventureEvent,
    AdventureMember,
    AdventureParty,
    AdventureWave,
)
from system_settings.agent_world.cooking_models import CookingOperation
from system_settings.agent_world.farm_models import FarmOperation
from system_settings.agent_world.fishing.models import FishingEvent, FishingTrip
from system_settings.agent_world.life_models import LifeItem, LifeRevision
from system_settings.agent_world.maintenance.policy import load_policy
from system_settings.agent_world.maintenance.runner import ALL_PHASES, run_maintenance_cycle
from system_settings.agent_world.market_models import MarketBatch, MarketListing, MarketSession, MarketTransaction
from system_settings.agent_world.market_plan_models import MarketDispositionTask, MarketGoal, MarketNoBuy, MarketPlan, MarketTick
from system_settings.agent_world.models import WorldChange, WorldLedger
from system_settings.agent_world.social_models import SocialEvent, SocialInbox, SocialOpportunity
from system_settings.models import AgentActivity, AgentRunRecord, SyncEntityState, WorldAction
from system_settings.token_usage.models import AgentTokenUsage, AgentTokenUsageDaily

REPORT_MODELS = (
    ('SyncEntityState', SyncEntityState),
    ('CombatFact', CombatFact),
    ('AdventureEvent', AdventureEvent),
    ('CombatEncounter', CombatEncounter),
    ('AdventureWave', AdventureWave),
    ('Exploration', Exploration),
    ('AdventureParty', AdventureParty),
    ('AdventureMember', AdventureMember),
    ('CombatPartySettlement', CombatPartySettlement),
    ('EquipmentInstance', EquipmentInstance),
    ('AgentTokenUsage', AgentTokenUsage),
    ('AgentTokenUsageDaily', AgentTokenUsageDaily),
    ('WorldAction', WorldAction),
    ('MarketTransaction', MarketTransaction),
    ('MarketSession', MarketSession),
    ('MarketListing', MarketListing),
    ('MarketBatch', MarketBatch),
    ('MarketPlan', MarketPlan),
    ('MarketGoal', MarketGoal),
    ('MarketNoBuy', MarketNoBuy),
    ('LifeRevision', LifeRevision),
    ('LifeItem', LifeItem),
    ('WorldLedger', WorldLedger),
    ('AgentRunRecord', AgentRunRecord),
    ('FarmOperation', FarmOperation),
    ('CookingOperation', CookingOperation),
    ('AlchemyOperation', AlchemyOperation),
    ('BlacksmithOperation', BlacksmithOperation),
    ('BlacksmithGoal', BlacksmithGoal),
    ('FishingTrip', FishingTrip),
    ('FishingEvent', FishingEvent),
    ('SocialEvent', SocialEvent),
    ('SocialOpportunity', SocialOpportunity),
    ('SocialInbox', SocialInbox),
    ('WorldChange', WorldChange),
    ('AgentActivity', AgentActivity),
    ('MarketTick', MarketTick),
    ('MarketDispositionTask', MarketDispositionTask),
    ('CombatRuntime', CombatRuntime),
)


def _snapshot_counts() -> dict[str, int]:
    return {name: model.objects.count() for name, model in REPORT_MODELS}


def _has_progress(result: dict) -> bool:
    for value in result.values():
        if isinstance(value, dict):
            if _has_progress(value):
                return True
        elif isinstance(value, bool):
            continue
        elif isinstance(value, int) and value > 0:
            return True
    return False


def _extract_work_done(result: dict) -> int:
    total = 0
    for key, value in result.items():
        if isinstance(value, dict):
            total += _extract_work_done(value)
        elif isinstance(value, int) and not isinstance(value, bool):
            if any(token in key for token in ('sealed', 'deleted', 'retired', 'folded', 'removed', 'upserted', 'archived')):
                total += value
    return total


class Command(BaseCommand):
    help = '安全分阶段执行数据封账、Token 日归档、战斗深度清理、账本折叠、过程明细与 SyncEntityState 清理。'

    def add_arguments(self, parser):
        parser.add_argument(
            '--phase',
            default='all',
            help=f'执行阶段（逗号分隔或 all），可选：{", ".join(ALL_PHASES)}',
        )
        parser.add_argument('--owner', default=None, help='仅处理指定账号 owner_id（默认全部账号）')
        parser.add_argument('--batch-size', type=int, default=20000, help='每批最大处理行数（默认 20000）')
        parser.add_argument('--token-days-per-batch', type=int, default=30, help='每批最多归档的 Token 天数（默认 30）')
        parser.add_argument('--apply', action='store_true', help='实际写入并清理数据；不传则默认仅 dry-run 预览')
        parser.add_argument('--dry-run', action='store_true', help='仅预览预计影响行数，不修改任何数据')
        parser.add_argument('--drain', action='store_true', help='循环分批执行直到当前阶段无更多可归档数据（配合 --apply）')
        parser.add_argument('--max-rounds', type=int, default=100, help='--drain 最大循环轮数（默认 100）')

    def handle(self, *args, **options):
        apply_mode = bool(options['apply']) and not bool(options['dry_run'])
        dry_run = not apply_mode
        raw_phase = str(options['phase'] or 'all').strip().lower()
        if raw_phase == 'all':
            phases = ALL_PHASES
        else:
            phases = tuple(part.strip() for part in raw_phase.split(',') if part.strip())
            invalid = [p for p in phases if p not in ALL_PHASES]
            if invalid:
                raise CommandError(f'未知阶段：{", ".join(invalid)}；可选：{", ".join(ALL_PHASES)}')

        batch_size = max(100, int(options['batch_size']))
        token_days = max(1, int(options['token_days_per_batch']))
        max_rounds = max(1, int(options['max_rounds'])) if (options['drain'] and apply_mode) else 1
        policy = load_policy()

        mode_label = 'APPLY（执行归档清理）' if apply_mode else 'DRY-RUN（仅预览，不写入）'
        self.stdout.write(f'模式: {mode_label} | 阶段: {", ".join(phases)} | 策略: {policy}')
        before = _snapshot_counts()

        rounds = []
        for idx in range(1, max_rounds + 1):
            summary = run_maintenance_cycle(
                phases=phases,
                owner=options['owner'],
                policy=policy,
                dry_run=dry_run,
                batch_size=batch_size,
                token_max_days=token_days,
            )
            rounds.append(summary)
            self.stdout.write(f'[第 {idx} 轮] ' + json.dumps(summary, ensure_ascii=False))
            if dry_run or _extract_work_done(summary) == 0:
                break

        if apply_mode:
            after = _snapshot_counts()
            self.stdout.write('\n=== 表行数变化汇总 ===')
            for name, _ in REPORT_MODELS:
                b, a = before[name], after[name]
                if b != a or b > 0:
                    delta = a - b
                    sign = '+' if delta > 0 else ''
                    self.stdout.write(f'  {name:<24} {b:>10} -> {a:>10} ({sign}{delta})')
            self.stdout.write(
                '\n提示：普通 VACUUM 将多数空闲页留给 PostgreSQL 复用。请用归档前后的表与索引体积核对磁盘变化。'
            )
