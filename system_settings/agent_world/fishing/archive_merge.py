"""Normalize an older snapshot before merging a verified fishing archive."""
from collections import defaultdict

from system_settings.sync_state import canonical_hash
from utils.sync_merge import revision_key
from utils.sync_policy import SyncError
from .archive_projection import extend, point
from .daily import EVENT, TRIP
from .daily_sync import COVERAGE, DAY
from .sync import INTEGRITY, digest, metadata, normalize


def _baselines(snapshot):
    return {(str(row['pk']), actor): entry for row in (snapshot.get('data') or []) if row['model'] == INTEGRITY
            for actor, entry in row['fields'].get('archived', {}).items()}


def _covered(snapshot, baselines):
    trips = defaultdict(list)
    for row in snapshot.get('data') or []:
        if row['model'] != TRIP or not row['fields']['ended_at']:
            continue
        fields = row['fields']
        key = (fields['owner_id'], fields['actor_id'])
        if key in baselines and point(fields['ended_at'], row['pk']) <= baselines[key]['through']:
            trips[key].append(row)
    ids = {str(row['pk']) for rows in trips.values() for row in rows}
    events = defaultdict(list)
    for row in snapshot.get('data') or []:
        if row['model'] == EVENT and str(row['fields']['trip']) in ids:
            events[str(row['fields']['trip'])].append(row)
    return trips, events, ids


def _source_rows(trips, events):
    return {revision_key(row['model'], str(row['pk'])): normalize(row['fields'])
            for trip in trips for row in [trip, *events[str(trip['pk'])]]}


def reconcile_archives(base, local_data, local_revisions, remote):
    local = {'data': local_data, 'revisions': local_revisions}
    base_snapshot = base or {'data': [], 'revisions': {}}
    snapshots = (base_snapshot, local, remote)
    known = [_baselines(snapshot) for snapshot in snapshots]
    if not any(known):
        return base, local_data, local_revisions, remote
    selected = {}
    for indexes in known:
        for key, entry in indexes.items():
            earlier = selected.get(key)
            if earlier and earlier['through'] == entry['through'] and earlier != entry:
                raise SyncError('两端同一钓鱼归档范围的结算不同，请核对来源')
            if not earlier or entry['through'] > earlier['through']:
                selected[key] = entry

    covered = [_covered(snapshot, selected) for snapshot in snapshots]
    for index in (1, 2):
        trips, events, _ = covered[index]
        actors = {(row['fields']['owner_id'], str(row['pk'])) for row in snapshots[index].get('data') or []
                  if row['model'] == 'system_settings.fishingprofile'}
        for key, latest in selected.items():
            old = known[index].get(key)
            if old == latest and not trips[key]:
                continue
            if key not in actors and old is None and not trips[key]:
                continue  # A fresh device has no history to discard.
            if (base and old == known[0].get(key) and
                    _source_rows(trips[key], events) == _source_rows(covered[0][0][key], covered[0][1])):
                continue  # This side never changed the covered prefix after the common snapshot.
            accrued = old
            try:
                for row in sorted(trips[key], key=lambda row: point(row['fields']['ended_at'], row['pk'])):
                    accrued = extend(accrued, row, events[str(row['pk'])])
            except (TypeError, KeyError, ValueError) as exc:
                raise SyncError('钓鱼归档无法核对旧明细，已保留两端来源') from exc
            if accrued != latest:
                raise SyncError('钓鱼归档与另一端历史分叉，已保留两端来源')

    removed = set()
    filtered = []
    for snapshot, (_, _, ids) in zip(snapshots, covered):
        data = []
        for row in snapshot.get('data') or []:
            label, pk, fields = row['model'], str(row['pk']), row['fields']
            if label == 'system_settings.agentinventoryitem':
                ref = (fields.get('source') or {}).get('market_trade_id')
                if isinstance(ref, str) and ref.startswith('fishing-return:') and ref.removeprefix('fishing-return:') in ids:
                    raise SyncError('另一端保留了钓鱼返还库存，暂不能清理其历史来源')
            if ((label in (TRIP, COVERAGE) and pk in ids) or (label == EVENT and str(fields['trip']) in ids)
                    or (label == DAY and str(fields['trip_id']) in ids)):
                removed.add(revision_key(label, pk))
                continue
            if label == INTEGRITY:
                archived = {actor: entry for (owner, actor), entry in selected.items() if owner == pk}
                row = {**row, 'fields': {**fields, 'archived': archived}}
            data.append(row)
        filtered.append(data)

    result = []
    for snapshot, data in zip(snapshots, filtered):
        revisions = {key: value for key, value in snapshot.get('revisions', {}).items() if key not in removed}
        for row in data:
            if row['model'] != INTEGRITY:
                continue
            row['fields']['digest'] = digest(data, str(row['pk']))
            key = revision_key(INTEGRITY, str(row['pk']))
            if key in revisions:
                revisions[key] = {**revisions[key], 'hash': canonical_hash(row['fields'])}
        result.append({**snapshot, 'data': data, 'revisions': revisions,
                       'meta': {**(snapshot.get('meta') or {}), **metadata(data)}})
    return (result[0] if base else None), result[1]['data'], result[1]['revisions'], result[2]
