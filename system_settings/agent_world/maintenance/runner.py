"""Orchestrates safe, ordered data sealing, archiving, rolling pruning, and SyncEntityState cleanup."""
import logging
from django.utils import timezone

from system_settings.token_usage import details as token_details
from system_settings.token_usage.archive import archive_token_usage_batch
from utils.sync_policy import SyncError
from ..analytics.archive import seal_eligible_days
from ..combat.deep_archive import archive_combat_history
from ..fishing.archive import archive_fishing_history
from .detail_archive import (
    archive_farm_operations,
    archive_life_details,
    archive_market_details,
    archive_run_records,
    archive_work_activities,
    archive_world_actions,
)
from .ledger_archive import archive_world_ledger
from .local_cleanup import cleanup_local_tables
from .policy import ArchivePolicy, load_policy
from .social_archive import archive_social_history, archive_world_changes
from .sync_state_prune import prune_sync_entity_states
from .workshop_archive import (
    archive_alchemy_operations,
    archive_blacksmith_operations,
    archive_cooking_operations,
)

logger = logging.getLogger(__name__)

ALL_PHASES = ('seal', 'token', 'combat', 'fishing', 'ledger', 'details', 'local', 'sync-state')


def run_maintenance_cycle(*, phases: tuple[str, ...] | list[str] | None = None,
                          owner: str | None = None,
                          policy: ArchivePolicy | None = None,
                          dry_run: bool = False,
                          batch_size: int = 20000,
                          token_max_days: int = 7,
                          now=None) -> dict:
    """Execute requested archive phases in strict safety order."""
    cfg = policy or load_policy()
    selected = tuple(phases) if phases else ALL_PHASES
    current_now = now or timezone.now()
    results: dict[str, dict] = {}

    if 'seal' in selected:
        results['seal'] = seal_eligible_days(
            owner=owner,
            cutoff_days=cfg.seal_cutoff_days,
            limit=max(60, min(500, batch_size)),
            dry_run=dry_run,
            now=current_now,
        )

    if 'token' in selected:
        results['token'] = archive_token_usage_batch(
            owner=owner,
            retention_days=cfg.token_detail_days,
            max_days=token_max_days,
            dry_run=dry_run,
            now=current_now,
        )

    farm_result = None
    life_result = None
    if 'details' in selected:
        # Prune aged planting_plans/FarmOperations and terminal LifeItems first so stale plan/debit_keys
        # unlock old MarketTransactions, MarketSessions, WorldActions, and WorldLedgers in the same cycle.
        farm_result = archive_farm_operations(
            owner=owner, retention_days=cfg.world_detail_days,
            max_rows=batch_size, dry_run=dry_run, now=current_now,
        )
        life_result = archive_life_details(
            owner=owner, retention_days=cfg.world_detail_days,
            max_rows=batch_size, dry_run=dry_run, now=current_now,
        )

    if 'combat' in selected:
        results['combat'] = archive_combat_history(
            owner=owner,
            keep_battles=cfg.combat_keep_battles,
            seal_cutoff_days=cfg.seal_cutoff_days,
            max_actors=100,
            max_parties=max(1000, min(5000, batch_size)),
            market_retention_days=cfg.world_detail_days,
            dry_run=dry_run,
            now=current_now,
        )

    if 'fishing' in selected:
        try:
            results['fishing'] = archive_fishing_history(owner=owner, max_trips=min(2000, batch_size), dry_run=dry_run)
        except (SyncError, ValueError) as exc:
            logger.warning('钓鱼归档校验失败，已保留明细：%s', exc)
            results['fishing'] = {'archive_blocked': True, 'reason': str(exc)}

    cooking_result = None
    alchemy_result = None
    blacksmith_result = None
    market_result = None
    if 'details' in selected:
        # Archive workshop operations right after combat so retired forge CombatFacts unlock Blacksmith rows.
        cooking_result = archive_cooking_operations(
            owner=owner, retention_days=cfg.world_detail_days,
            max_rows=batch_size, dry_run=dry_run, now=current_now,
        )
        alchemy_result = archive_alchemy_operations(
            owner=owner, retention_days=cfg.world_detail_days,
            max_rows=batch_size, dry_run=dry_run, now=current_now,
        )
        blacksmith_result = archive_blacksmith_operations(
            owner=owner, retention_days=cfg.world_detail_days,
            max_rows=batch_size, dry_run=dry_run, now=current_now,
        )
        # Run market pruning after combat & fishing so retired facts unlock equipment, shop, batch, and fishing trades.
        market_result = archive_market_details(
            owner=owner, retention_days=cfg.world_detail_days,
            max_rows=batch_size, dry_run=dry_run, now=current_now,
        )

    if 'ledger' in selected:
        results['ledger'] = archive_world_ledger(
            owner=owner,
            retention_days=cfg.world_detail_days,
            dry_run=dry_run,
            now=current_now,
        )

    if 'details' in selected:
        results['details'] = {
            'farm': farm_result,
            'life': life_result,
            'cooking': cooking_result,
            'alchemy': alchemy_result,
            'blacksmith': blacksmith_result,
            'market': market_result,
            'social': archive_social_history(
                owner=owner, retention_days=cfg.world_detail_days,
                max_rows=batch_size, dry_run=dry_run, now=current_now,
            ),
            'world_change': archive_world_changes(
                owner=owner, max_rows=batch_size, dry_run=dry_run, now=current_now,
            ),
            'world_action': archive_world_actions(
                owner=owner, retention_days=cfg.world_action_days,
                max_rows=batch_size, dry_run=dry_run, now=current_now,
            ),
            'run_records': archive_run_records(
                owner=owner, retention_days=cfg.world_detail_days,
                max_rows=batch_size, dry_run=dry_run, now=current_now,
            ),
            'work_activities': archive_work_activities(
                owner=owner, retention_days=cfg.activity_work_days,
                max_rows=batch_size, dry_run=dry_run, now=current_now,
            ),
        }

    if 'local' in selected and owner is None:
        results['local'] = cleanup_local_tables(
            retention_days=cfg.local_table_days,
            max_rows=batch_size,
            dry_run=dry_run,
            now=current_now,
        )
        if not dry_run:
            token_details.maintain()

    if 'sync-state' in selected and owner is None:
        results['sync-state'] = prune_sync_entity_states(
            tombstone_days=cfg.sync_tombstone_days,
            max_rows=max(batch_size, 50000),
            dry_run=dry_run,
            now=current_now,
        )

    return results
