"""Resident-market intents and ownership transfer for combat equipment."""
from bisect import bisect_right
from collections.abc import Iterable

from django.db import transaction
from django.db.models import Max, Q

from .facts import append
from .models import CombatFact, CombatProfile, EquipmentInstance
from .profiles import ensure, idle
from ..market_models import MarketListing


def equipment_listing_ids(owner: str) -> set[str]:
    return {
        str((row.get('item') or {}).get('source', {}).get('equipment_id'))
        for row in MarketListing.objects.filter(owner_id=owner, status='active').values('item')
        if (row.get('item') or {}).get('source', {}).get('kind') == 'combat_equipment'
        and (row.get('item') or {}).get('source', {}).get('equipment_id')
    }


def preparation_statuses(actor_ids: Iterable[str], owner: str | None = None, *,
                         equipment_ids: Iterable[str] | None = None) -> dict[str, tuple[dict[str, CombatFact], set[str]]]:
    """Resolve intents and obsolete under-level decisions from the existing fact chain."""
    actors = set(actor_ids)
    statuses = {actor: ({}, set()) for actor in actors}
    if not actors:
        return statuses
    facts = CombatFact.objects.filter(actor_id__in=actors,
        kind__in=('gear_prepare', 'gear_trade_in')).order_by('actor_id', 'sequence')
    if equipment_ids is not None:
        identities = set(equipment_ids)
        if not identities:
            return statuses
        facts = facts.filter(payload__equipment_id__in=identities)
    if owner is not None:
        facts = facts.filter(owner_id=owner)
    for fact in facts:
        payload = fact.payload or {}
        identity, action = payload.get('equipment_id'), payload.get('action')
        if not identity:
            continue
        intents = statuses[fact.actor_id][0]
        if fact.kind == 'gear_trade_in' or action in ('keep', 'replace'):
            intents.pop(identity, None)
        elif action in ('sell', 'list'):
            intents[identity] = fact

    selected = [fact for intents, _ in statuses.values() for fact in intents.values()]
    if not selected:
        return statuses
    equipment = EquipmentInstance.objects.filter(actor_id__in=actors, sold=False,
        pk__in={fact.payload['equipment_id'] for fact in selected})
    if owner is not None:
        equipment = equipment.filter(owner_id=owner)
    snapshots = {(row['actor_id'], row['id']): row['snapshot'] for row in
                 equipment.values('actor_id', 'id', 'snapshot')}
    selected = [fact for fact in selected if (fact.actor_id, fact.payload['equipment_id']) in snapshots]
    if not selected:
        return statuses
    first, last = min(fact.sequence for fact in selected), max(fact.sequence for fact in selected)
    growth = CombatFact.objects.filter(actor_id__in=actors, sequence__lte=last).filter(
        Q(kind='checkpoint') | Q(payload__has_key='progression_after'))
    if owner is not None:
        growth = growth.filter(owner_id=owner)
    columns = ('actor_id', 'sequence', 'payload__progression_after__level', 'payload__progression__level')
    baseline_sequences = dict(growth.filter(sequence__lt=first).order_by().values('actor_id')
                              .annotate(last_sequence=Max('sequence')).values_list('actor_id', 'last_sequence'))
    baseline = growth.filter(sequence__in=baseline_sequences.values()).values_list(*columns)
    recent = growth.filter(sequence__gte=first).order_by('actor_id', 'sequence').values_list(*columns)
    levels = {actor: [] for actor in actors}
    for actor, sequence, after, checkpoint in baseline:
        if baseline_sequences.get(actor) == sequence:
            levels[actor].append((sequence, after if after is not None else checkpoint))
    for actor, sequence, after, checkpoint in recent:
        levels[actor].append((sequence, after if after is not None else checkpoint))
    from .equipment_protection import above_resident_level
    for actor, (intents, needs_review) in statuses.items():
        events = levels[actor]
        sequences = [event[0] for event in events]
        for identity, fact in list(intents.items()):
            snapshot = snapshots.get((actor, identity))
            if snapshot is None:
                continue
            index = bisect_right(sequences, fact.sequence) - 1
            level = events[index][1] if index >= 0 else None
            if above_resident_level(snapshot, {'level': level}):
                # Never execute a historical decision made before this gear could be worn.
                intents.pop(identity)
                needs_review.add(identity)
    return statuses


def preparation_intents(actor_id: str, owner: str | None = None) -> dict[str, CombatFact]:
    """A purchase starts a new holding period, including repurchases by a former seller."""
    return preparation_statuses([actor_id], owner)[actor_id][0]


def pending_preparation_actions(owner: str, actor_id: str) -> list[dict]:
    """Return unresolved, currently executable intents for the current holding period."""
    actions = []
    listed = equipment_listing_ids(owner)
    profile = CombatProfile.objects.filter(pk=actor_id, owner_id=owner).first()
    worn = set(profile.loadout.values()) if profile else set()
    from .equipment_protection import above_resident_level
    for identity, fact in sorted(preparation_intents(actor_id, owner).items(), key=lambda pair: pair[1].sequence):
        payload = fact.payload
        action = payload['action']
        item = EquipmentInstance.objects.filter(pk=identity, owner_id=owner, actor_id=actor_id, sold=False).first()
        if (not item or item.bound or item.locked or identity in worn or identity in listed
                or above_resident_level(item.snapshot, profile.progression if profile else {})):
            continue
        operation_kind = 'sell_combat_equipment' if action == 'sell' else 'list_combat_equipment'
        if CombatFact.objects.filter(owner_id=owner, actor_id=actor_id, kind='trade',
                sequence__gt=fact.sequence, payload__arguments__kind=operation_kind,
                payload__arguments__equipment_id=identity).exists():
            # The transaction after this intent completes it, even after withdrawal.
            continue
        actions.append({'equipment_id': identity, 'action': action, 'item': item,
                        'fact_id': fact.pk, 'source': payload.get('decision_source', '')})
    return actions


@transaction.atomic
def transfer_listed_equipment(owner: str, seller, buyer, listing: MarketListing,
                              transaction_id: str) -> dict:
    """Move the same unique equipment instance and append both actor-chain facts."""
    listing = MarketListing.objects.select_for_update().get(pk=listing.pk, owner_id=owner)
    source = (listing.item or {}).get('source') or {}
    if (source.get('kind') != 'combat_equipment' or listing.status != 'active'
            or listing.seller_id != seller.pk or listing.remaining_quantity != 1):
        raise ValueError('装备挂牌状态无效')

    seller_profile = CombatProfile.objects.select_for_update().filter(pk=seller.pk, owner_id=owner).first()
    if not seller_profile:
        raise ValueError('卖家冒险档案不存在')
    buyer_profile = ensure(owner, buyer)
    seller_profile = CombatProfile.objects.select_for_update().get(pk=seller_profile.pk)
    buyer_profile = CombatProfile.objects.select_for_update().get(pk=buyer_profile.pk)
    idle(seller_profile)
    idle(buyer_profile)

    item = EquipmentInstance.objects.select_for_update().filter(
        pk=source.get('equipment_id'), owner_id=owner, actor_id=seller.pk, sold=False,
    ).first()
    if (not item or item.bound or item.locked or item.pk in seller_profile.loadout.values()
            or str(item.pk) != str(source.get('equipment_id'))):
        raise ValueError('挂牌装备已不可交易')
    from .equipment_protection import above_resident_level
    if above_resident_level(item.snapshot, seller_profile.progression):
        raise ValueError('装备等级高于卖家等级，暂不能成交')
    intents, needs_review = preparation_statuses([seller.pk], owner, equipment_ids=[item.pk])[seller.pk]
    intent = intents.get(item.pk)
    if item.pk in needs_review or not intent or intent.payload.get('action') != 'list':
        raise ValueError('装备的旧上架决定需要重新判断，请先撤回挂牌')
    if item.snapshot.get('name') != listing.item.get('name') or str(item.value) != str(listing.item.get('value')):
        raise ValueError('挂牌装备信息与当前装备不一致')

    snapshot = item.snapshot
    item.actor_id = buyer.pk
    item.retained_for_adventure = False
    item.save(update_fields=['actor_id', 'retained_for_adventure', 'updated_at'])
    shared = {'equipment_id': item.pk, 'listing_id': listing.pk,
              'transaction_id': transaction_id, 'snapshot': snapshot, 'equipment_rules': item.rules}
    append(seller_profile, transaction_id + ':gear-out', 'gear_trade_out',
           {**shared, 'buyer_id': buyer.pk})
    append(buyer_profile, transaction_id + ':gear-in', 'gear_trade_in',
           {**shared, 'seller_id': seller.pk})
    return {'equipment_id': item.pk, 'name': snapshot.get('name', ''),
            'seller_id': seller.pk, 'buyer_id': buyer.pk, 'snapshot': snapshot}
