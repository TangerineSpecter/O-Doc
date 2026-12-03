"""Add sealed analytics markers, combat discoveries, token daily rollup, and sealed-day PG triggers."""
from importlib import import_module

from django.db import migrations, models
from django.utils import timezone

revisions = import_module('system_settings.migrations.0109_resident_analytics_revisions')
scoped_migration = import_module('system_settings.migrations.0110_scope_resident_analytics')
optimized = import_module('system_settings.migrations.0114_optimize_resident_analytics_triggers')


def _build_sealed_function(apps, name, dates, watched, *, owner_condition=None):
    sql = optimized._build_function(apps, name, dates, watched, owner_condition=owner_condition)
    if name == 'WorldLedger':
        opening_skip = (
            "IF (TG_OP IN ('INSERT', 'UPDATE') AND NEW.kind = 'opening') "
            "OR (TG_OP = 'DELETE' AND OLD.kind = 'opening') THEN RETURN NULL; END IF;"
        )
        sql = sql.replace('BEGIN\n', f'BEGIN\n            {opening_skip}\n', 1)
    anchor = "AND (generation <> txid_current() OR (hard AND scope_generation <> txid_current()));"
    assert anchor in sql, f'unexpected trigger WHERE clause for {name}'
    return sql.replace(anchor, f"AND NOT sealed\n               {anchor}", 1)


def _install_sealed_proof_functions(apps, editor):
    work_table = editor.quote_name(apps.get_model('system_settings', 'ResidentAnalyticsWork')._meta.db_table)
    after_clause = (
        ', "after"=CASE WHEN NOT dirty OR "after" > CURRENT_TIMESTAMP + interval \'3 minutes\' '
        'THEN LEAST("after", CURRENT_TIMESTAMP) ELSE "after" END'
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
                 WHERE owner_id IN ({owners}) AND NOT sealed AND scope_generation <> txid_current();
                RETURN NULL;
            END $$""")


def install_sealed_triggers(apps, editor):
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
        editor.execute(_build_sealed_function(apps, name, dates, watched, owner_condition=condition))

    _install_sealed_proof_functions(apps, editor)


def restore_unsealed_triggers(apps, editor):
    if editor.connection.vendor != 'postgresql':
        return
    optimized.install(apps, editor)


class Migration(migrations.Migration):

    dependencies = [
        ('system_settings', '0115_agent_world_performance_indexes'),
    ]

    operations = [
        migrations.AddField(
            model_name='residentanalyticsday',
            name='sealed',
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AddField(
            model_name='residentanalyticsday',
            name='sealed_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='residentanalyticswork',
            name='sealed',
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AddField(
            model_name='combatprofile',
            name='discoveries',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.CreateModel(
            name='AgentTokenUsageDaily',
            fields=[
                ('id', models.CharField(max_length=64, primary_key=True, serialize=False)),
                ('owner_key', models.CharField(blank=True, db_index=True, default='', max_length=100)),
                ('day', models.DateField(db_index=True)),
                ('agent_key', models.CharField(blank=True, default='', max_length=40)),
                ('agent_name', models.CharField(blank=True, default='系统规划', max_length=100)),
                ('task_key', models.CharField(blank=True, default='', max_length=40)),
                ('task_name', models.CharField(blank=True, default='', max_length=100)),
                ('purpose', models.CharField(default='task', max_length=40)),
                ('input_tokens', models.PositiveBigIntegerField(default=0)),
                ('output_tokens', models.PositiveBigIntegerField(default=0)),
                ('total_tokens', models.PositiveBigIntegerField(default=0)),
                ('cached_tokens', models.PositiveBigIntegerField(default=0)),
                ('reasoning_tokens', models.PositiveBigIntegerField(default=0)),
                ('large_model_tokens', models.PositiveBigIntegerField(default=0)),
                ('decision_model_tokens', models.PositiveBigIntegerField(default=0)),
                ('request_count', models.PositiveIntegerField(default=0)),
                ('incomplete_count', models.PositiveIntegerField(default=0)),
                ('failed_count', models.PositiveIntegerField(default=0)),
                ('execution_count', models.PositiveIntegerField(default=0)),
                ('unassigned_request_count', models.PositiveIntegerField(default=0)),
                ('unassigned_incomplete_count', models.PositiveIntegerField(default=0)),
                ('unassigned_input_tokens', models.PositiveBigIntegerField(default=0)),
                ('unassigned_output_tokens', models.PositiveBigIntegerField(default=0)),
                ('unassigned_total_tokens', models.PositiveBigIntegerField(default=0)),
                ('unassigned_large_model_tokens', models.PositiveBigIntegerField(default=0)),
                ('unassigned_decision_model_tokens', models.PositiveBigIntegerField(default=0)),
                ('last_at', models.DateTimeField(default=timezone.now)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'db_table': 'sys_agent_token_usage_daily',
                'indexes': [
                    models.Index(fields=['owner_key', 'day'], name='token_daily_owner_day'),
                    models.Index(fields=['agent_key', 'day'], name='token_daily_agent_day'),
                    models.Index(fields=['task_key', 'day'], name='token_daily_task_day'),
                ],
            },
        ),
        migrations.RunPython(install_sealed_triggers, reverse_code=restore_unsealed_triggers),
    ]
