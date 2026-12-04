"""Archive closed trips, keeping the latest complete report per resident."""
from collections import defaultdict

from django.db import transaction

from utils.sync_datetime import serialize_queryset
from utils.sync_policy import SyncError
from ..combat.migration_guard import is_protected
from ..farm_gate import guarded
from ..maintenance.sync_state_prune import delete_with_sync_state
from ..travel_models import AgentInventoryItem
from .analytics_models import FishingTripCoverage, FishingTripDay
from .archive_projection import extend, point
from .daily import project_trip
from .models import FishingEvent, FishingIntegrity, FishingRuntime, FishingTrip
from .sync import checkpoint_all, database_data, validate_source


def _archive_candidates(owner: str | None, max_trips: int) -> list[tuple[list[str], str, str]]:
    trips = FishingTrip.objects.filter(ended_at__isnull=False, status__in=('completed', 'cancelled'))
    if owner is not None:
        trips = trips.filter(owner_id=owner)
    by_actor = defaultdict(list)
    for pk, account, actor, ended in trips.values_list('pk', 'owner_id', 'actor_id', 'ended_at').iterator(chunk_size=1000):
        by_actor[(account, actor)].append(point(ended, pk))
    # Keep the last completed trip even when a new one is currently in progress.
    # Give each resident with a backlog a slot before taking another trip
    # from the same resident. A referenced prefix can pause its archive.
    candidates = [(index, boundary, account, actor) for (account, actor), boundaries in by_actor.items()
                  for index, boundary in enumerate(sorted(boundaries)[:-1])]
    return [(boundary, account, actor) for _, boundary, account, actor in sorted(candidates)[:max_trips]]


@guarded
@transaction.atomic
def archive_fishing_history(*, owner: str | None = None, max_trips: int = 100, dry_run: bool = False) -> dict:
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

    validate_source(database_data(), check_digest=False)
    for account in sorted(changed_accounts):
        FishingIntegrity.objects.update_or_create(pk=account, defaults={'archived': by_account[account]})
    delete_with_sync_state(FishingTripDay, FishingTripDay.objects.filter(trip_id__in=archived_ids).values_list('pk', flat=True))
    delete_with_sync_state(FishingTripCoverage, archived_ids)
    delete_with_sync_state(FishingEvent, [row['pk'] for pk in archived_ids for row in events[pk]])
    delete_with_sync_state(FishingTrip, archived_ids)
    FishingRuntime.objects.filter(pk__in=archived_ids).delete()
    checkpoint_all()
    return counts
