"""Skip in-progress activity noise, fix MarketListing/AgentActivity invalidation, and release cooldown on hard revocations."""
from importlib import import_module

from django.db import migrations

revisions = import_module('system_settings.migrations.0109_resident_analytics_revisions')
scoped_migration = import_module('system_settings.migrations.0110_scope_resident_analytics')
proof_migration = import_module('system_settings.migrations.0113_resident_archive_proof_revocation')


def _extra_skip(apps, name):
    tbl = lambda model: revisions.table(apps, model)
    if name == 'MarketListing':
        return (
            "IF TG_OP = 'INSERT' THEN RETURN NULL; END IF; "
            "IF TG_OP = 'UPDATE' AND (OLD.item->'source'->>'sku') IS NOT DISTINCT FROM (NEW.item->'source'->>'sku') "
            "AND OLD.owner_id IS NOT DISTINCT FROM NEW.owner_id THEN RETURN NULL; END IF;"
        )
    if name == 'MarketSession':
        return (
            "IF TG_OP = 'INSERT' AND NEW.status = 'active' THEN RETURN NULL; END IF; "
            "IF TG_OP = 'UPDATE' AND OLD.status = 'active' AND NEW.status = 'active' "
            "AND OLD.owner_id IS NOT DISTINCT FROM NEW.owner_id AND OLD.actor_id IS NOT DISTINCT FROM NEW.actor_id "
            "THEN RETURN NULL; END IF;"
        )
    if name == 'MarketTransaction':
        sessions = tbl('MarketSession')
        return (
            f"IF TG_OP = 'INSERT' AND EXISTS (SELECT 1 FROM \"{sessions}\" s "
            "WHERE s.id = NEW.session_id AND s.status = 'active') THEN RETURN NULL; END IF;"
        )
    if name == 'WorldLedger':
        sessions = tbl('MarketSession')
        txs = tbl('MarketTransaction')
        return (
            f"IF TG_OP = 'INSERT' AND NEW.snapshot ? 'market_transaction_id' "
            f"AND EXISTS (SELECT 1 FROM \"{sessions}\" s WHERE s.actor_id = NEW.agent_id AND s.status = 'active') "
            f"AND NOT EXISTS (SELECT 1 FROM \"{txs}\" t JOIN \"{sessions}\" s ON s.id = t.session_id "
            "WHERE t.id = NEW.snapshot->>'market_transaction_id' AND s.status <> 'active') "
            "THEN RETURN NULL; END IF;"
        )
    if name == 'AgentActivity':
        return (
            "IF TG_OP = 'UPDATE' AND OLD.activity_type = 'work' AND NEW.activity_type = 'work' "
            "AND OLD.occurred_at IS NOT DISTINCT FROM NEW.occurred_at THEN RETURN NULL; END IF; "
            "IF TG_OP = 'UPDATE' AND OLD.activity_type IN ('publication', 'interaction') "
            "AND NEW.activity_type IN ('publication', 'interaction') "
            "AND OLD.status <> 'success' AND NEW.status <> 'success' "
            "AND OLD.occurred_at IS NOT DISTINCT FROM NEW.occurred_at THEN RETURN NULL; END IF;"
        )
    if name == 'AgentRunRecord':
        return (
            "IF TG_OP = 'INSERT' AND NEW.status <> 'success' THEN RETURN NULL; END IF; "
            "IF TG_OP = 'UPDATE' AND OLD.status <> 'success' AND NEW.status <> 'success' THEN RETURN NULL; END IF;"
        )
    if name == 'FishingTrip':
        return (
            "IF TG_OP = 'INSERT' AND NEW.ended_at IS NULL THEN RETURN NULL; END IF; "
            "IF TG_OP = 'UPDATE' AND OLD.ended_at IS NULL AND NEW.ended_at IS NULL "
            "AND OLD.owner_id IS NOT DISTINCT FROM NEW.owner_id AND OLD.actor_id IS NOT DISTINCT FROM NEW.actor_id "
            "THEN RETURN NULL; END IF;"
        )
    if name == 'FishingEvent':
        trips = tbl('FishingTrip')
        return (
            f"IF TG_OP IN ('INSERT', 'UPDATE') AND EXISTS (SELECT 1 FROM \"{trips}\" t "
            "WHERE t.id = NEW.trip_id AND t.ended_at IS NULL) THEN RETURN NULL; END IF; "
            f"IF TG_OP = 'DELETE' AND EXISTS (SELECT 1 FROM \"{trips}\" t "
            "WHERE t.id = OLD.trip_id AND t.ended_at IS NULL) THEN RETURN NULL; END IF;"
        )
    if name == 'TravelJourney':
        return (
            "IF TG_OP = 'INSERT' AND NEW.status <> 'completed' THEN RETURN NULL; END IF; "
            "IF TG_OP = 'UPDATE' AND OLD.status <> 'completed' AND NEW.status <> 'completed' "
            "AND OLD.owner_id IS NOT DISTINCT FROM NEW.owner_id AND OLD.actor_id IS NOT DISTINCT FROM NEW.actor_id "
            "THEN RETURN NULL; END IF;"
        )
    if name == 'Exploration':
        return (
            "IF TG_OP = 'INSERT' AND NEW.ended_at IS NULL THEN RETURN NULL; END IF; "
            "IF TG_OP = 'UPDATE' AND OLD.ended_at IS NULL AND NEW.ended_at IS NULL "
            "AND OLD.status IS NOT DISTINCT FROM NEW.status "
            "AND OLD.owner_id IS NOT DISTINCT FROM NEW.owner_id AND OLD.actor_id IS NOT DISTINCT FROM NEW.actor_id "
            "THEN RETURN NULL; END IF;"
        )
    if name == 'CombatFact':
        explorations = tbl('Exploration')
        return (
            f"IF TG_OP = 'INSERT' AND NEW.kind <> 'depart' AND NEW.exploration_id <> '' "
            f"AND EXISTS (SELECT 1 FROM \"{explorations}\" e WHERE e.id = NEW.exploration_id AND e.ended_at IS NULL) "
            "THEN RETURN NULL; END IF;"
        )
    if name == 'CombatEncounter':
        explorations = tbl('Exploration')
        return (
            f"IF TG_OP IN ('INSERT', 'UPDATE') AND NEW.exploration_id <> '' "
            "AND (TG_OP = 'INSERT' OR (OLD.owner_id IS NOT DISTINCT FROM NEW.owner_id "
            "AND OLD.actor_id IS NOT DISTINCT FROM NEW.actor_id)) "
            f"AND EXISTS (SELECT 1 FROM \"{explorations}\" e WHERE e.id = NEW.exploration_id AND e.ended_at IS NULL) "
            "THEN RETURN NULL; END IF;"
        )
    if name == 'AdventureParty':
        return (
            "IF TG_OP = 'INSERT' AND NEW.status <> 'completed' THEN RETURN NULL; END IF; "
            "IF TG_OP = 'UPDATE' AND OLD.status <> 'completed' AND NEW.status <> 'completed' "
            "AND OLD.owner_id IS NOT DISTINCT FROM NEW.owner_id THEN RETURN NULL; END IF;"
        )
    if name == 'AdventureEvent':
        parties = tbl('AdventureParty')
        return (
            f"IF TG_OP = 'INSERT' AND EXISTS (SELECT 1 FROM \"{parties}\" p "
            "WHERE p.id = NEW.party_id AND p.status <> 'completed') THEN RETURN NULL; END IF;"
        )
    return ''


def _build_function(apps, name, dates, watched, *, owner_condition=None):
    # Override date/watched definitions for models whose end-of-activity boundaries expanded.
    if name == 'MarketSession':
        dates = 'created_at ended_at'
        watched = 'actor_id owner_id status ended_at'
    elif name == 'FishingTrip':
        dates = 'created_at departed_at ended_at'
    elif name == 'MarketListing':
        # Handled by custom SKU-only skip logic below.
        watched = ''

    function_sql, _ = revisions.statements(
        apps, name, dates, watched, owner_condition=owner_condition, replace=True,
    )

    extra_skip = _extra_skip(apps, name)
    if extra_skip:
        function_sql = function_sql.replace('BEGIN\n', f'BEGIN\n            {extra_skip}\n', 1)

    if name == 'MarketSession':
        txs = revisions.table(apps, 'MarketTransaction')
        min_tx = (
            f"(SELECT MIN((created_at AT TIME ZONE 'Asia/Shanghai')::date) "
            f"FROM \"{txs}\" WHERE session_id IN (OLD.id, NEW.id))"
        )
        max_tx = (
            f"(SELECT MAX((created_at AT TIME ZONE 'Asia/Shanghai')::date) "
            f"FROM \"{txs}\" WHERE session_id IN (OLD.id, NEW.id))"
        )
        function_sql = function_sql.replace(
            '            hard :=',
            f'            lo := LEAST(lo, {min_tx}); hi := GREATEST(hi, {max_tx});\n            hard :=',
            1,
        )
    elif name == 'AdventureParty':
        events = revisions.table(apps, 'AdventureEvent')
        members = revisions.table(apps, 'AdventureMember')
        explorations = revisions.table(apps, 'Exploration')
        facts = revisions.table(apps, 'CombatFact')
        min_ev = (
            f"(SELECT MIN((created_at AT TIME ZONE 'Asia/Shanghai')::date) "
            f"FROM \"{events}\" WHERE party_id IN (OLD.id, NEW.id))"
        )
        max_ev = (
            f"(SELECT MAX((created_at AT TIME ZONE 'Asia/Shanghai')::date) "
            f"FROM \"{events}\" WHERE party_id IN (OLD.id, NEW.id))"
        )
        min_dep = (
            f"(SELECT MIN((f.created_at AT TIME ZONE 'Asia/Shanghai')::date) "
            f"FROM \"{facts}\" f JOIN \"{members}\" m ON m.exploration_id = f.exploration_id "
            "WHERE m.party_id IN (OLD.id, NEW.id) AND f.kind = 'depart')"
        )
        max_end = (
            f"(SELECT MAX((e.ended_at AT TIME ZONE 'Asia/Shanghai')::date) "
            f"FROM \"{explorations}\" e JOIN \"{members}\" m ON m.exploration_id = e.id "
            "WHERE m.party_id IN (OLD.id, NEW.id))"
        )
        function_sql = function_sql.replace(
            '            hard :=',
            f'            lo := LEAST(lo, {min_ev}, {min_dep}); hi := GREATEST(hi, {max_ev}, {max_end});\n            hard :=',
            1,
        )

    # Hard revocations clear verified_digest and block reads, so release any 10-minute
    # refresh cooldown immediately while preserving active worker claim leases (<= 3 min).
    old_set = "verified_digest=CASE WHEN hard THEN '' ELSE verified_digest END"
    new_set = (
        "verified_digest=CASE WHEN hard THEN '' ELSE verified_digest END,\n"
        '                   "after"=CASE WHEN hard AND (NOT dirty OR "after" > CURRENT_TIMESTAMP + interval \'3 minutes\') '
        'THEN LEAST("after", CURRENT_TIMESTAMP) ELSE "after" END'
    )
    assert old_set in function_sql, f'unexpected trigger template for {name}'
    return function_sql.replace(old_set, new_set, 1)


def _install_proof_functions(apps, editor, *, release_cooldown):
    work_table = editor.quote_name(apps.get_model('system_settings', 'ResidentAnalyticsWork')._meta.db_table)
    after_clause = (
        ', "after"=CASE WHEN NOT dirty OR "after" > CURRENT_TIMESTAMP + interval \'3 minutes\' '
        'THEN LEAST("after", CURRENT_TIMESTAMP) ELSE "after" END'
        if release_cooldown else ''
    )
    for function, owners in (
        ('odoc_stats_activity_identity', "OLD.metadata->>'owner_id', NEW.metadata->>'owner_id'"),
        ('odoc_stats_completed_party_fingerprint', 'OLD.owner_id, NEW.owner_id'),
    ):
        editor.execute(f"""
            CREATE OR REPLACE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                UPDATE {work_table}
                   SET dirty=TRUE, generation=txid_current(), scope_generation=txid_current(),
                       verified_digest='', error=''{after_clause}
                 WHERE owner_id IN ({owners}) AND scope_generation <> txid_current();
                RETURN NULL;
            END $$""")


def install(apps, editor):
    if editor.connection.vendor != 'postgresql':
        return
    private = scoped_migration.PRIVATE | {'MarketListing'}
    by_parent = scoped_migration.BY_PARENT
    task_model = apps.get_model('system_settings', 'AgentTask')
    task_configs = [field.name for field in task_model._meta.fields if field.name.endswith('_config')]

    for name, (dates, watched) in revisions.SOURCES.items():
        condition = None
        if name == 'AgentTask':
            watched = ' '.join(['agent_id', 'agent_ids', 'task_kind', 'world_state', *task_configs])
        elif name in private:
            condition = 'owner_id IN (OLD.owner_id, NEW.owner_id)'
            if watched and name != 'CombatIntegrity':
                watched += ' owner_id'
        elif name in by_parent:
            parent, fk = by_parent[name]
            parent_table = revisions.table(apps, parent)
            condition = f'owner_id IN (SELECT p.owner_id FROM {parent_table} p WHERE p.id IN (OLD.{fk}_id, NEW.{fk}_id))'
        editor.execute(_build_function(apps, name, dates, watched, owner_condition=condition))

    _install_proof_functions(apps, editor, release_cooldown=True)

    # Keep verified historical days intact; only release cooldown for already-blocked days
    # and softly refresh the most recent two days under the completed-activity scope.
    work_table = editor.quote_name(apps.get_model('system_settings', 'ResidentAnalyticsWork')._meta.db_table)
    editor.execute(f"""
        UPDATE {work_table}
           SET "after"=LEAST("after", CURRENT_TIMESTAMP)
         WHERE verified_digest='' AND error='' AND "after" > CURRENT_TIMESTAMP + interval '3 minutes'
    """)
    editor.execute(f"""
        UPDATE {work_table}
           SET dirty=TRUE
         WHERE day >= (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Shanghai')::date - 1
    """)


def restore(apps, editor):
    if editor.connection.vendor != 'postgresql':
        return
    for name, (dates, watched) in revisions.SOURCES.items():
        function, _ = revisions.statements(apps, name, dates, watched, replace=True)
        editor.execute(function)
    scoped_migration.configure(apps, editor, True)
    _install_proof_functions(apps, editor, release_cooldown=False)


class Migration(migrations.Migration):
    dependencies = [('system_settings', '0113_resident_archive_proof_revocation')]
    operations = [migrations.RunPython(install, restore)]
