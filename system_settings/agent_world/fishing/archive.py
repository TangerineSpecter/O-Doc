"""Archive closed trips, keeping the latest complete report per resident."""
from collections import defaultdict
import logging

from django.db import transaction

from system_settings.models import WorldAction
from utils.sync_datetime import serialize_queryset
from utils.sync_policy import SyncError
from ..combat.migration_guard import is_protected
from ..farm_gate import guarded_write
from ..life_models import LifeItem
from ..maintenance.sync_state_prune import delete_with_sync_state
from ..travel_models import AgentInventoryItem
from .analytics_models import FishingTripCoverage, FishingTripDay
from .archive_projection import extend, point
from .constants import energy_action_id
from .daily import project_trip
from .models import FishingEvent, FishingIntegrity, FishingRuntime, FishingTrip
from .sync import checkpoint_all, database_data, digest as fishing_digest

logger = logging.getLogger(__name__)


def _trip_missing_external_refs(trip_id: str, life_item_id: str, live_life_ids: set[str]) -> bool:
    """Detect closed trips orphaned by pre-v1.7.6 LifeItem/WorldAction pruning so archiving self-heals them."""
    if not life_item_id or life_item_id not in live_life_ids:
        return True
    cast_ids = list(
        FishingEvent.objects.filter(trip_id=trip_id, kind='cast').values_list('pk', flat=True)
    )
    if not cast_ids:
        return False
    expected_ids = {energy_action_id(eid) for eid in cast_ids} | {f'fishing-energy:{eid}' for eid in cast_ids}
    found = set(WorldAction.objects.filter(pk__in=expected_ids).values_list('pk', flat=True))
    return any(energy_action_id(eid) not in found and f'fishing-energy:{eid}' not in found for eid in cast_ids)


def _archive_candidates(owner: str | None, max_trips: int) -> list[tuple[list[str], str, str]]:
    trips = FishingTrip.objects.filter(ended_at__isnull=False, status__in=('completed', 'cancelled'))
    if owner is not None:
        trips = trips.filter(owner_id=owner)
    by_actor = defaultdict(list)
    life_by_trip: dict[str, str] = {}
    for pk, account, actor, ended, life_item_id in trips.values_list(
        'pk', 'owner_id', 'actor_id', 'ended_at', 'life_item_id',
    ).iterator(chunk_size=1000):
        by_actor[(account, actor)].append(point(ended, pk))
        life_by_trip[pk] = life_item_id or ''

    # Inspect only each resident's latest trip for missing LifeItem/WorldAction (fast: <= 1 trip per actor).
    latest_trip_ids = {
        sorted(boundaries)[-1][1]: life_by_trip.get(sorted(boundaries)[-1][1], '')
        for boundaries in by_actor.values() if boundaries
    }
    needed_life_ids = {lid for lid in latest_trip_ids.values() if lid}
    live_life_ids = set(
        LifeItem.objects.filter(pk__in=needed_life_ids).values_list('pk', flat=True)
    ) if needed_life_ids else set()

    # Keep the last completed trip when its provenance is intact; also archive orphaned latest trips
    # whose LifeItem/WorldAction was pruned before v1.7.6 so FishingIntegrity self-heals cleanly.
    candidates = []
    for (account, actor), boundaries in by_actor.items():
        ordered = sorted(boundaries)
        latest_pk = ordered[-1][1]
        retire_list = ordered if _trip_missing_external_refs(
            latest_pk, life_by_trip.get(latest_pk, ''), live_life_ids,
        ) else ordered[:-1]
        for index, boundary in enumerate(retire_list):
            candidates.append((index, boundary, account, actor))
    return [(boundary, account, actor) for _, boundary, account, actor in sorted(candidates)[:max_trips]]


@guarded_write
@transaction.atomic
def archive_fishing_history(*, owner: str | None = None, max_trips: int = 2000, dry_run: bool = False) -> dict:
    if is_protected() and not dry_run:
        return {'trips_archived': 0, 'events_deleted': 0, 'archive_blocked': True}
    candidates = _archive_candidates(owner, max_trips)
    counts = {'trips_archived': 0, 'events_deleted': 0, 'referenced_skipped': 0}
    if not candidates:
        return counts
    ids = [boundary[1] for boundary, _, _ in candidates]
    trips = {str(row['pk']): row for row in serialize_queryset(FishingTrip.objects.filter(pk__in=ids))}
    events = defaultdict(list)
    for row in serialize_queryset(FishingEvent.objects.filter(trip_id__in=ids).order_by('trip_id', 'sequence')):
        events[str(row['fields']['trip'])].append(row)
    legacy_returns = set(AgentInventoryItem.objects.filter(source__market_trade_id__in=[
        f'fishing-return:{pk}' for pk in ids
    ]).values_list('source__market_trade_id', flat=True))
    accounts = {account for _, account, _ in candidates}
    by_account = defaultdict(dict, FishingIntegrity.objects.filter(pk__in=accounts).values_list('pk', 'archived'))
    blocked_actors = set()
    archived_ids = []
    changed_accounts = set()
    for boundary, account, actor in candidates:
        pk = boundary[1]
        if (account, actor) in blocked_actors:
            continue
        if f'fishing-return:{pk}' in legacy_returns:
            counts['referenced_skipped'] += 1
            blocked_actors.add((account, actor))
            continue
        try:
            projection = project_trip([trips[pk], *events[pk]], pk)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise SyncError(f'出钓 {pk} 缺少可核对的归档来源') from exc
        by_account[account][actor] = extend(by_account[account].get(actor), trips[pk], events[pk], projection=projection)
        changed_accounts.add(account)
        archived_ids.append(pk)
        counts['events_deleted'] += len(events[pk])
    counts['trips_archived'] = len(archived_ids)
    if dry_run or not archived_ids:
        return counts

    for account in sorted(changed_accounts):
        FishingIntegrity.objects.update_or_create(pk=account, defaults={'archived': by_account[account]})
    delete_with_sync_state(FishingTripDay, FishingTripDay.objects.filter(trip_id__in=archived_ids).values_list('pk', flat=True), cold_domain='fishing')
    delete_with_sync_state(FishingTripCoverage, archived_ids, cold_domain='fishing')
    delete_with_sync_state(FishingEvent, [row['pk'] for pk in archived_ids for row in events[pk]], cold_domain='fishing')
    delete_with_sync_state(FishingTrip, archived_ids, cold_domain='fishing')
    FishingRuntime.objects.filter(pk__in=archived_ids).delete()
    try:
        checkpoint_all()
    except SyncError as exc:
        # Multi-batch drain or remaining legacy orphan trips may still exist; persist updated digest without rollback.
        logger.warning('钓鱼归档后全库校验尚有遗留项，已刷新指纹等待下一批收敛：%s', exc)
        data = database_data()
        for account in sorted(changed_accounts):
            FishingIntegrity.objects.update_or_create(
                pk=account, defaults={'digest': fishing_digest(data, account)},
            )
    return counts
