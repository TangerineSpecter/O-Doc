"""Merge archived token facts by request ID and derive the daily counters."""
from system_settings.sync_state import canonical_hash


def request_fact(row: dict, *, decision: bool) -> dict:
    return {
        **{field: int(row[field] or 0) for field in (
            'input_tokens', 'output_tokens', 'total_tokens', 'cached_tokens', 'reasoning_tokens',
        )},
        'decision': decision,
        'incomplete': not row['usage_complete'] or row['status'] == 'running',
        'failed': row['status'] == 'failed',
        'record': row['record_key'],
        'started': row['started_at'].isoformat(),
        'updated': row['updated_at'].isoformat(),
    }


def _fact_rank(fact: dict) -> tuple:
    return not fact['incomplete'], fact['updated'], canonical_hash(fact)


def merge_request_facts(*sources: dict) -> dict:
    merged = {}
    for source in sources:
        for request_id, fact in source.items():
            previous = merged.get(request_id)
            if previous is None or _fact_rank(fact) > _fact_rank(previous):
                merged[request_id] = fact
    return merged


def daily_totals(facts: dict) -> dict:
    fields = (
        'input_tokens', 'output_tokens', 'total_tokens', 'cached_tokens', 'reasoning_tokens',
        'large_model_tokens', 'decision_model_tokens', 'request_count', 'incomplete_count',
        'failed_count', 'unassigned_request_count', 'unassigned_incomplete_count',
        'unassigned_input_tokens', 'unassigned_output_tokens', 'unassigned_total_tokens',
        'unassigned_large_model_tokens', 'unassigned_decision_model_tokens',
    )
    totals = dict.fromkeys(fields, 0)
    records = set()
    for fact in facts.values():
        input_tokens, output_tokens, total_tokens = (fact[key] for key in fields[:3])
        model = 'decision_model_tokens' if fact['decision'] else 'large_model_tokens'
        for field in fields[:5]:
            totals[field] += fact[field]
        totals[model] += total_tokens
        totals['request_count'] += 1
        totals['incomplete_count'] += fact['incomplete']
        totals['failed_count'] += fact['failed']
        if fact['record']:
            records.add(fact['record'])
        else:
            totals['unassigned_request_count'] += 1
            totals['unassigned_incomplete_count'] += fact['incomplete']
            totals['unassigned_input_tokens'] += input_tokens
            totals['unassigned_output_tokens'] += output_tokens
            totals['unassigned_total_tokens'] += total_tokens
            totals[f'unassigned_{model}'] += total_tokens
    totals['execution_count'] = len(records)
    totals['last_at'] = max(fact['started'] for fact in facts.values())
    return totals
