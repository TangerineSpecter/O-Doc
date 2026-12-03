"""Persistent per-day work and verified reads for the resident report."""
from datetime import date, timedelta
from hashlib import sha256
from django.db import connection, transaction
from django.db.models import F, Min, OuterRef, Subquery
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from system_settings.sync_state import canonical_hash
from ..life_time import local_time
from .consistency import analytics_snapshot
from .day_report import combine
from .models import ARCHIVE_VERSION as VERSION, ResidentAnalyticsDay, ResidentAnalyticsWork

REFRESH_INTERVAL = timedelta(minutes=10)
DEFAULT_SEAL_CUTOFF_DAYS = 2


def days_between(first, last):
    return [first + timedelta(days=i) for i in range((last-first).days + 1)]


def identity(owner, day):
    return sha256(f'{owner}:{day.isoformat()}'.encode()).hexdigest()


def is_valid_day_digest(row: ResidentAnalyticsDay) -> bool:
    if row.version != VERSION or not isinstance(row.contribution, dict):
        return False
    expected = canonical_hash([row.version, row.owner_id, row.day.isoformat(), row.contribution])
    return row.digest == expected


def sealed_days_for(owner: str, days: set[date]) -> set[date]:
    if not owner or not days:
        return set()
    rows = ResidentAnalyticsDay.objects.filter(
        owner_id=owner, day__in=days, version=VERSION, sealed=True,
    )
    return {row.day for row in rows if is_valid_day_digest(row)}


def _earliest_open_day_by_owner(owner: str | None = None) -> dict[str, date]:
    from ..combat.models import Exploration
    from ..combat.party_models import AdventureParty
    from ..fishing.models import FishingTrip
    from ..lottery_models import LotteryRound
    from ..market_models import MarketSession
    from ..travel_models import TravelJourney

    queries = (
        (Exploration.objects.filter(status__in=['preparing', 'active', 'paused', 'settling']), 'created_at'),
        (AdventureParty.objects.exclude(status='completed'), 'created_at'),
        (MarketSession.objects.filter(status='active'), 'created_at'),
        (FishingTrip.objects.filter(ended_at__isnull=True), 'created_at'),
        (TravelJourney.objects.filter(status='active'), 'created_at'),
        (LotteryRound.objects.filter(settled_at__isnull=True), 'opens_at'),
    )
    earliest: dict[str, date] = {}
    for qs, field in queries:
        if owner is not None:
            qs = qs.filter(owner_id=owner)
        for owner_id, first_at in qs.values('owner_id').annotate(first=Min(field)).values_list('owner_id', 'first'):
            if not owner_id or not first_at:
                continue
            day = local_time(first_at).date()
            prev = earliest.get(owner_id)
            if prev is None or day < prev:
                earliest[owner_id] = day
    return earliest


def seal_eligible_days(*, owner: str | None = None, cutoff_days: int = DEFAULT_SEAL_CUTOFF_DAYS,
                       limit: int = 60, dry_run: bool = False, now=None) -> dict:
    """Seal verified historical days so subsequent raw-detail pruning never invalidates analytics."""
    current_now = now or timezone.now()
    cutoff_day = local_time(current_now).date() - timedelta(days=max(1, int(cutoff_days)))
    open_days = _earliest_open_day_by_owner(owner)

    qs = ResidentAnalyticsWork.objects.filter(
        sealed=False, dirty=False, error='', day__lte=cutoff_day,
    ).exclude(verified_digest='')
    if owner is not None:
        qs = qs.filter(owner_id=owner)
    candidates = list(qs.order_by('day', 'pk')[:limit])
    if not candidates:
        return {'sealed': 0, 'skipped_open': 0, 'skipped_invalid': 0, 'cutoff_day': cutoff_day.isoformat()}

    day_map = ResidentAnalyticsDay.objects.filter(
        pk__in=[row.pk for row in candidates], version=VERSION,
    ).in_bulk()

    sealed_count = 0
    skipped_open = 0
    skipped_invalid = 0
    from ..farm_gate import farm_gate

    for work in candidates:
        open_day = open_days.get(work.owner_id)
        if open_day is not None and work.day >= open_day:
            skipped_open += 1
            continue
        day_row = day_map.get(work.pk)
        if (day_row is None or day_row.owner_id != work.owner_id or day_row.day != work.day
                or day_row.digest != work.verified_digest or not is_valid_day_digest(day_row)):
            skipped_invalid += 1
            continue
        if dry_run:
            sealed_count += 1
            continue
        with farm_gate(), transaction.atomic():
            locked_work = ResidentAnalyticsWork.objects.select_for_update().filter(
                pk=work.pk, sealed=False, dirty=False, error='', verified_digest=work.verified_digest,
            ).first()
            if not locked_work:
                continue
            locked_day = ResidentAnalyticsDay.objects.select_for_update().filter(
                pk=work.pk, owner_id=work.owner_id, day=work.day,
                version=VERSION, digest=locked_work.verified_digest,
            ).first()
            if not locked_day or not is_valid_day_digest(locked_day):
                skipped_invalid += 1
                continue
            if not locked_day.sealed:
                locked_day.sealed = True
                locked_day.sealed_at = current_now
                locked_day.save(update_fields=['sealed', 'sealed_at'])
            locked_work.sealed = True
            locked_work.save(update_fields=['sealed'])
            sealed_count += 1

    return {
        'sealed': sealed_count,
        'skipped_open': skipped_open,
        'skipped_invalid': skipped_invalid,
        'cutoff_day': cutoff_day.isoformat(),
    }


def enqueue(owner, days):
    if not days:
        return
    work = ResidentAnalyticsWork.objects.filter(owner_id=owner, day__in=days)
    missing = set(days) - set(work.values_list('day', flat=True))
    if not missing:
        return
    with transaction.atomic():
        if connection.vendor == 'postgresql':
            # Even a trigger UPDATE matching zero rows holds ROW EXCLUSIVE to
            # commit. Finish those writers before making a new day claimable.
            table = connection.ops.quote_name(ResidentAnalyticsWork._meta.db_table)
            with connection.cursor() as cursor:
                cursor.execute(f'LOCK TABLE {table} IN SHARE ROW EXCLUSIVE MODE')
        ResidentAnalyticsWork.objects.bulk_create(
            [ResidentAnalyticsWork(pk=identity(owner, day), owner_id=owner, day=day) for day in sorted(missing)],
            ignore_conflicts=True)


def read_report(owner, first, last, actor):
    days = days_between(first, last)
    sealed_rows = {}
    for row in ResidentAnalyticsDay.objects.filter(
        owner_id=owner, day__range=(first, last), version=VERSION, sealed=True,
    ):
        if is_valid_day_digest(row):
            sealed_rows[row.day] = row.contribution

    unsealed_days = [day for day in days if day not in sealed_rows]
    if not unsealed_days:
        ordered = [(day, sealed_rows[day]) for day in days]
        return complete_report(owner, ordered, first, last, actor, False)

    enqueue(owner, unsealed_days)
    work = ResidentAnalyticsWork.objects.filter(owner_id=owner, day__in=unsealed_days)
    with analytics_snapshot():
        errors = set(work.filter(sealed=False).exclude(error='').values_list('error', flat=True))
        if errors:
            return {'archiveError': sorted(errors)[0]}
        verified = work.filter(pk=OuterRef('pk'), day=OuterRef('day'))
        ready = (ResidentAnalyticsDay.objects.filter(owner_id=owner, day__in=unsealed_days, version=VERSION)
                 .alias(proof=Subquery(verified.values('verified_digest')[:1])).filter(digest=F('proof')))
        ready_unsealed = dict(ready.values_list('day', 'contribution'))
        ready_count = len(sealed_rows) + len(ready_unsealed)
        if ready_count == len(days):
            combined_rows = sorted(
                [*sealed_rows.items(), *ready_unsealed.items()],
                key=lambda item: item[0],
            )
            return complete_report(owner, combined_rows, first, last, actor,
                                   work.filter(dirty=True, sealed=False).exists())
    # A missing/replaced synchronized summary can coexist with a clean local
    # queue entry. Re-enqueue only if it is still missing after the snapshot.
    from django.db.models import Exists
    matching = ResidentAnalyticsDay.objects.filter(pk=OuterRef('pk'), owner_id=owner, day=OuterRef('day'),
                                                   version=VERSION, digest=OuterRef('verified_digest'))
    work.filter(dirty=False, sealed=False).filter(~Exists(matching)).update(
        dirty=True, verified_digest='', after=timezone.now())
    return {'archivePending': True, 'readyDays': ready_count, 'totalDays': len(days)}


def complete_report(owner, rows, first, last, actor, updating):
    from .combat_daily import pending_daily_parties
    from .combat_statistics import current_jobs
    residents = {}
    for _, contribution in rows:
        residents.update(contribution['residents'])
    if actor and actor not in residents:
        raise PermissionDenied('无法查看该居民的数据。')
    for _, contribution in rows:
        errors = contribution.get('errors', {})
        if actor in errors:
            return {'archiveError': errors[actor]}
        if not actor and errors:
            return {'archiveError': sorted(errors.values())[0]}
    report = combine(rows, first, last, residents, actor)
    jobs = current_jobs([row['id'] for row in report['combatComparison']])
    for row in report['combatComparison']:
        row.update(jobs.get(row['id'], {}))
    total, pending = pending_daily_parties(owner)
    if pending:
        report['notes'].append(f'战斗历史统计已生成 {total-pending}/{total} 场；其余已结束场次仍会计入，加载可能较慢。')
    if updating:
        report['notes'].append('有新的活动正在汇总，当前显示最近一次已完成的统计。')
    return report


def publish(work, data):
    digest = canonical_hash([VERSION, work.owner_id, work.day.isoformat(), data])
    from ..farm_gate import farm_gate
    with farm_gate(), transaction.atomic():
        current = ResidentAnalyticsWork.objects.select_for_update().filter(pk=work.pk, after=work.after).first()
        if not current or current.sealed:
            return
        if current.scope_generation != work.scope_generation:
            current.after = timezone.now()
            current.save(update_fields=['after'])
            return
        if not ResidentAnalyticsDay.objects.filter(pk=work.pk, digest=digest, version=VERSION).exists():
            ResidentAnalyticsDay.objects.update_or_create(pk=work.pk, defaults={
                'owner_id': work.owner_id, 'day': work.day, 'version': VERSION,
                'digest': digest, 'contribution': data})
        current.verified_digest = digest
        current.dirty = current.generation != work.generation
        current.error = ''
        current.after = timezone.now() + REFRESH_INTERVAL
        current.save(update_fields=['verified_digest', 'dirty', 'error', 'after'])
