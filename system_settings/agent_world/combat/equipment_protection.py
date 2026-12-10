"""Shared market protection for equipment above its resident's current level."""


def above_resident_level(snapshot: dict | None, progression: dict | None) -> bool:
    """Treat missing or malformed levels as protected until the data is repaired."""
    if not isinstance(snapshot, dict) or not isinstance(progression, dict):
        return True
    equipment_level = snapshot.get('level')
    resident_level = progression.get('level')
    if (type(equipment_level) is not int or not 1 <= equipment_level <= 99 or
            type(resident_level) is not int or not 1 <= resident_level <= 99):
        return True
    return equipment_level > resident_level


def protected_equipment_ids(owner: str, equipment, *, require_listing_intent: bool = False) -> set[str]:
    """Evaluate a batch of existing items without a query per listing."""
    from .equipment_market import preparation_statuses
    from .models import CombatProfile

    equipment = list(equipment)
    actors = {item.actor_id for item in equipment}
    profiles = dict(CombatProfile.objects.filter(owner_id=owner, pk__in=actors)
                    .values_list('pk', 'progression'))
    statuses = preparation_statuses(actors, owner, equipment_ids=[item.pk for item in equipment])
    protected = set()
    for item in equipment:
        intents, review = statuses.get(item.actor_id, ({}, set()))
        intent = intents.get(item.pk)
        if (above_resident_level(item.snapshot, profiles.get(item.actor_id)) or item.pk in review or
                (require_listing_intent and (not intent or intent.payload.get('action') != 'list'))):
            protected.add(item.pk)
    return protected
