from system_settings.agent_role import role_text
from utils.token_usage import usage_scope
"""只选择服务端给出的合法候选，模型不能自由改写农场或余额。"""
import hashlib
import json
import logging
import uuid
from django.utils import timezone
from system_settings.models import AgentTask, AgentRunRecord, WorldAction, WorldActionRuntime, AgentExecutionLease, SystemSetting
from system_settings.agent_activity import update_work_activity
from system_settings.agent_prompts import build_agent_system_prompt
from utils.ai_service import AIService
from system_settings.agent_task_models import task_model_id, task_model_name
from .run_diagnostics import failure_detail, progress, finish_record
from .execution import WorldLeaseBusy, defer_when_world_busy, execution_lease, stamina
from .action_schedule import select_agent, take_due
from .farm_catalog import catalog_for
from .farm_models import AgentFarm, FarmOperation
from .farm_service import ensure_farms, advance_farm, commit_operation, LABELS

from .inventory_stock import inventory_items, stock_quantity
from .farm_planning import spending_context, validate_plan_budget

logger = logging.getLogger(__name__)


def candidates(farm, money):
    rules, state = catalog_for(farm.owner_id).rules, farm.state
    options = []
    def add(op, detail, cost=0):
        options.append({'id': str(len(options)), 'operation': op, 'description': detail, 'cost': str(cost)})
    # 同一次机会会连续提交多个候选。空地按作物分完，避免两种种子都指向同一批地块。
    remaining = [p['id'] for p in state['plots'] if not p['crop']]
    for kind, rule in rules['crops'].items():
        quantity = stock_quantity(farm.pk, farm.owner_id, 'seed.'+kind)
        ids = remaining[:min(4, quantity)]
        if ids:
            del remaining[:len(ids)]
            add({'kind': 'plant', 'crop': kind, 'targets': ids}, f'种植{rule["name"]}')
    growing = [p['id'] for p in state['plots'] if p['crop'] and p['crop']['grown'] < p['crop']['rules']['growth_seconds'] and p['crop'].get('quality_version') != 1 and p['watered_until'] < timezone.now().timestamp()+43200]
    ripe = [p['id'] for p in state['plots'] if p['crop'] and p['crop']['grown'] >= p['crop']['rules']['growth_seconds']]
    for ids, kind in ((growing, 'water'), (ripe, 'harvest')):
        for offset in range(0, len(ids), 4):
            add({'kind': kind, 'targets': ids[offset:offset+4]}, LABELS[kind])
    hungry = [a['id'] for a in state['animals'] if a['fed_until'] < timezone.now().timestamp()+43200]
    feed = stock_quantity(farm.pk, farm.owner_id, 'feed')
    if feed:
        hungry = hungry[:feed]
        for offset in range(0, len(hungry), 4):
            add({'kind': 'feed', 'targets': hungry[offset:offset+4]}, '喂养动物并培养好感')
    ready = [a['id'] for a in state['animals'] if a['cycle'].get('result')]
    for offset in range(0, len(ready), 4):
        add({'kind': 'collect', 'targets': ready[offset:offset+4]}, '领取已经生产的产物')
    group = len(state['plots'])//4
    if group < 4 and money >= rules['land_prices'][group-1]:
        add({'kind': 'expand'}, f'购买相邻四块耕地（{len(state["plots"])}→{len(state["plots"])+4}块，费用{rules["land_prices"][group-1]}世界币）', rules['land_prices'][group-1])
    for kind, rule in rules['buildings'].items():
        level = state['buildings'].get(kind, {}).get('level', 0)
        capacity = state['buildings'].get(kind, {}).get('capacity', 0)
        occupied = sum(a['building'] == kind for a in state['animals'])
        if level < 3 and money >= rule['prices'][level] and rule['capacities'][level] > capacity and rule['capacities'][level] >= occupied:
            add({'kind': 'upgrade' if level else 'build', 'building': kind}, f'{"升级" if level else "建造"}{rule["name"]}（费用{rule["prices"][level]}世界币）', rule['prices'][level])
    return options


def farm_inventory(farm):
    return list(inventory_items(farm.pk, farm.owner_id))


def decide(task, agent, farm, options):
    stage = options[0].get('stage', 'manage') if options else 'manage'
    remaining_operations = options[0].get('remaining_operations', 6) if options else 6
    from .market_visibility import visible_farm_state
    state = visible_farm_state(farm.state)
    crop_by_plot = {}
    for plot in state.get('plots', []):
        crop = plot.get('crop')
        if not crop:
            crop_by_plot[plot.get('id')] = None
            continue
        rule = crop.get('rules') or {}
        crop_by_plot[plot.get('id')] = {
            'kind': crop.get('kind'), 'name': rule.get('name'), 'grown_seconds': crop.get('grown'),
            'growth_seconds': rule.get('growth_seconds'), 'yield': rule.get('yield'),
            'sale_price': rule.get('sale_price'), 'fertilizer': crop.get('fertilizer'),
        }
    farm_projection = {
        'plots': [{'id': row.get('id'), 'crop': crop_by_plot.get(row.get('id'))} for row in state.get('plots', [])],
    }
    if stage == 'manage':
        farm_projection['buildings'] = {
            key: {field: value[field] for field in ('level', 'capacity') if field in value}
            for key, value in (state.get('buildings') or {}).items()
        }
        farm_projection['animals'] = [
            {'id': row.get('id'), 'kind': row.get('kind'), 'fed_until': row.get('fed_until'),
             'has_collectable_product': bool((row.get('cycle') or {}).get('result'))}
            for row in state.get('animals', [])
        ]
    elif stage in ('plant', 'fertilize'):
        farm_projection['plots'] = [
            {'id': row.get('id'), 'crop': ({key: crop_by_plot[row.get('id')][key]
                                            for key in ('kind', 'name', 'grown_seconds', 'growth_seconds')
                                            if key in (crop_by_plot.get(row.get('id')) or {})}
                       if crop_by_plot.get(row.get('id')) else None)}
            for row in state.get('plots', [])
        ]
    candidate_crops = {row.get('operation', {}).get('crop') for row in options if row.get('operation', {}).get('kind') == 'plant'}
    def estimate_projection(value):
        return {key: value[key] for key in ('expected_stars', 'expected_quantity', 'expected_revenue') if key in value}
    candidates_projection = []
    for row in options:
        candidate = {key: row[key] for key in ('id', 'stage', 'description', 'cost', 'inventory_cost') if key in row}
        if row.get('expected_outcomes'):
            candidate['expected_outcomes'] = [
                {'plot_id': result.get('plot_id'),
                 'without_fertilizer': estimate_projection(result.get('without_fertilizer') or {}),
                 'with_fertilizer': estimate_projection(result.get('with_fertilizer') or {})}
                for result in row['expected_outcomes']
            ]
        candidates_projection.append(candidate)
    context = {'balance': str(agent.money), 'stamina': str(stamina(agent)),
               'remaining_operations': remaining_operations,
               'farm': farm_projection, 'candidates': candidates_projection}
    from .life_scope import CURRENT
    scope = CURRENT.get()
    preferences = (scope or {}).get('context', {}).get('preferences')
    if preferences:
        context['preferences'] = preferences
    from .farm_economics import planting_context
    if stage == 'plant' and candidate_crops:
        from .market_shop import shop_payload
        from .farm_bonus import yield_bonus
        shop = shop_payload(farm.owner_id)
        planting = planting_context(farm, catalog_for(farm.owner_id).rules, shop['supplies'], yield_bonus(agent), shop['expires_at'])
        context['planting'] = [
            {'name': row.get('name'), 'seed_sku': row.get('seed_sku'), 'seed_quantity': row.get('seed_quantity'),
             'growth_seconds': row.get('growth_seconds'), 'without_fertilizer': {
                 key: (row.get('without_fertilizer') or {})[key]
                 for key in ('expected_stars', 'expected_quantity', 'expected_revenue')
                 if key in (row.get('without_fertilizer') or {})}}
            for row in planting.get('crop_comparisons', [])
            if row.get('sku', '').removeprefix('crop.') in candidate_crops and row.get('seed_quantity', 0) > 0
        ]
    needed_skus = set()
    for row in options:
        operation = row.get('operation') or {}
        if operation.get('kind') == 'plant':
            needed_skus.add('seed.' + operation['crop'])
        elif operation.get('kind') == 'fertilize':
            needed_skus.add('fertilizer.' + operation['fertilizer'])
        elif operation.get('kind') == 'feed':
            needed_skus.add('feed')
    context['inventory'] = [
        {'name': item.name, 'quantity': item.quantity, 'sku': item.source.get('sku'),
         'stars': item.source.get('stars'), 'value': str(item.value)}
        for item in farm_inventory(farm) if item.source.get('sku') in needed_skus
    ]
    context['spending'] = spending_context(agent)
    prompt = role_text(agent, 'planning')
    from .memory.recall import memory_context
    prompt += '\n' + memory_context(agent, '农场 种植 收获 ' + task.prompt)
    prompt += '\n你在经营自己的农场。按兴趣选择最多六个不同候选，按顺序执行。优先考虑照料、收获及资金；不必花光余额。若当前没有符合预算与体力条件的操作，choices 可以为空并说明原因。需要调整生活预留时可增加 budget_allocations=[{"id":"安排ID","budget":"总预算"}] 和 budget_reason。仅输出 JSON {"choices":["候选ID"],"reason":"简短理由"}。'
    prompt += '\n按当前阶段选择操作，最多remaining_operations项，不得选择目标冲突的播种或施肥方案。施肥是可选投入，应比较实际报价、库存成本和预期净收益；可以为精品或未来挂牌投入，但不保证溢价成交。'
    prompt += '\n每个候选的cost是本次实际费用，扩地按当前地块阶段收费，不能沿用首次价格。所选候选cost之和不得超过spending.spendable；余额不等于本次可用预算。预算调整必须覆盖整份计划且保留后续预留；不足时优先选择免费种植、照料或收获，不可假定尚未发生的收入。'
    messages = [{'role': 'system', 'content': prompt}, {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)+'\n补充经营偏好：'+task.prompt}]
    from system_settings.decision.routing import complete_json
    def validate(value):
        choices = value['choices']
        if (not isinstance(choices, list) or len(choices) > remaining_operations
                or any(not isinstance(i, str) or i not in {o['id'] for o in options} for i in choices)
                or len(set(choices)) != len(choices)):
            raise ValueError('经营候选无效；有可执行候选时至少选择一项')
        if not isinstance(value.get('reason'), str) or not value['reason'].strip() or len(value['reason']) > 500:
            raise ValueError('经营理由无效')
        from .farm_plan import validate_resources
        if not choices and remaining_operations > 0 and stamina(agent) >= 2:
            # Candidates use the total balance; a life budget or inventory change
            # can make every offered operation unavailable at decision time.
            for option in options:
                try:
                    validate_resources(farm, [option['operation']])
                    validate_plan_budget(agent, options, {**value, 'choices': [option['id']]})
                except ValueError:
                    continue
                raise ValueError('经营候选无效；有可执行候选时至少选择一项')
        validate_resources(farm, [next(option['operation'] for option in options if option['id'] == identity) for identity in choices])
        if len(choices) * 2 > stamina(agent):
            raise ValueError('整份阶段计划的体力不足，每项需要两点体力')
        validate_plan_budget(agent, options, value)
        return value
    return complete_json(agent, prompt + '\n资料：' + messages[1]['content'], validate,
                         task=task, decision=True, scene='农场经营计划')


def finish(action, scheduler=None):
    ops = list(FarmOperation.objects.filter(opportunity_id=action.pk).order_by('created_at', 'id'))
    summary = action.result.get('reason', '本次农场机会结束')
    action.result = {**action.result, 'operations': [{'id': o.pk, 'operation': o.operation, 'result': o.result} for o in ops]}
    if action.record:
        record = action.record
        status = 'failed' if action.status == 'failed' else 'success'
        finish_record(record, status, summary, json.dumps(action.result, ensure_ascii=False), '农场机会结束')
        if action.agent:
            update_work_activity(record, action.agent, status=status, summary=summary, current_action='农场经营完成' if ops else '本次经营机会结束', output=record.output)
    action.effects_done = True
    action.save(update_fields=['result', 'effects_done', 'updated_at'])


def run_farm_opportunity(task, scheduler=None, *, key=None, manual=False, locked=False):
    key = key or hashlib.sha256(f'farm-manual:{uuid.uuid4()}'.encode()).hexdigest()
    if not locked:
        with execution_lease(WorldActionRuntime, {'pk': 'world'}) as token:
            if token:
                return run_farm_opportunity(task, scheduler, key=key, manual=manual, locked=token)
        if defer_when_world_busy.get():
            raise WorldLeaseBusy()
        if scheduler:
            from .action_runner import record_busy_opportunity
            return record_busy_opportunity(task, scheduler, key, manual)
        return None
    existing = WorldAction.objects.filter(pk=key).first()
    if existing:
        if existing.status != 'claimed':
            finish(existing, scheduler)
        return existing.record
    task.refresh_from_db()
    if not task.enabled:
        return None
    ensure_farms(task)
    agent = select_agent(task, cost=2)
    record = AgentRunRecord.objects.create(task=task, task_name=task.name, agent=agent, agent_name=agent.name if agent else '',
        trigger='手动执行' if manual else '系统行动', status='running', summary='正在查看农场',
        agent_runs=[{'agent': agent.pk, 'agentName': agent.name, 'agentAvatar': agent.avatar,
            'modelName': task_model_name(task, agent, default=''), 'status': 'running', 'steps': []}] if agent else [])
    action = WorldAction.objects.create(pk=key, task=task, agent=agent, actor_id=agent.pk if agent else '', record=record, snapshot={'farm': True})
    phase = '准备农场执行'
    progress(record, phase)
    try:
        if not agent:
            action.status, action.result = 'skipped', {'reason': '没有空闲且体力足够的居民'}
        else:
            with execution_lease(AgentExecutionLease, {'agent': agent}) as token:
                if not token:
                    raise ValueError('居民正在执行其他任务')
                setting = SystemSetting.objects.filter(key='system_mcp_config').first()
                if setting and not (setting.value or {}).get('enabled', True):
                    raise ValueError('系统 MCP 已关闭')
                phase = '读取农场状态'
                progress(record, phase)
                farm = advance_farm(agent.pk)
                update_work_activity(record, agent, status='running', current_action='正在决定农场经营')
                from .farm_plan import stage_options
                reasons, all_selected = [], []
                for stage in ('manage', 'plant', 'fertilize'):
                    remaining = 6 - len(all_selected)
                    if not remaining:
                        break
                    farm = advance_farm(agent.pk)
                    options = stage_options(farm, candidates(farm, agent.money), stage, remaining)
                    if not options:
                        continue
                    phase = '模型选择经营计划：' + stage
                    progress(record, phase)
                    with usage_scope(agent=agent, task=task, record=record, purpose='task', phase=phase):
                        decision = decide(task, agent, farm, options)
                    if decision.get('budget_allocations'):
                        from .life_budget import budget_tool
                        budget_tool({'allocations': decision['budget_allocations'], 'reason': decision.get('budget_reason')})
                    selected = [options[int(i)]['operation'] for i in decision['choices']]
                    reasons.append(decision['reason'])
                    action.snapshot = {'farm': True, 'plan': [*all_selected, *selected], 'reason': '；'.join(reasons), 'stage': stage}
                    action.save(update_fields=['snapshot', 'updated_at'])
                    for operation in selected:
                        phase = LABELS[operation['kind']]
                        progress(record, phase, f'第 {len(all_selected) + 1}/6 项经营操作')
                        update_work_activity(record, agent, status='running', current_action=phase)
                        commit_operation(agent.pk, key, len(all_selected), operation, decision['reason'], task, token, locked)
                        all_selected.append(operation)
                action.status = 'success' if all_selected else 'skipped'
                action.result = {'reason': '；'.join(reasons) or '暂时没有可执行的经营操作'}
        action.save()
    except Exception as exc:
        logger.exception('农场机会执行失败 action=%s', key)
        action.refresh_from_db()
        action.status, action.result = 'failed', {'reason': failure_detail(phase, exc)}
        action.save(update_fields=['status', 'result', 'updated_at'])
    finish(action, scheduler)
    # 失败路径会刷新行动并清掉关联缓存，终态写在另一份记录上。返回前同步，生活安排才能看到失败。
    record.refresh_from_db()
    if scheduler and action.status == 'success':
        scheduler._send_task_notification(task, record)
    return record


def _farm_needs_advance(state: dict, now_ts: float, *, min_checkpoint_seconds: float = 300) -> bool:
    if not isinstance(state, dict):
        return True
    if 'inventory_snapshot' in state:
        return True
    for plot in state.get('plots') or ():
        crop = plot.get('crop') if isinstance(plot, dict) else None
        if not crop or crop.get('grown', 0) >= (crop.get('rules') or {}).get('growth_seconds', 0):
            continue
        checked = crop.get('checked_at', 0)
        if now_ts <= checked:
            continue
        remaining = crop['rules']['growth_seconds'] - crop['grown']
        if (now_ts - checked) >= remaining or (now_ts - checked) >= min_checkpoint_seconds:
            return True
    for animal in state.get('animals') or ():
        cycle = animal.get('cycle') if isinstance(animal, dict) else None
        if not cycle or cycle.get('result'):
            continue
        checked = cycle.get('checked_at', 0)
        if now_ts <= checked:
            continue
        needed = cycle['rules']['period_seconds'] - cycle['grown']
        elapsed = max(0, min(now_ts, animal.get('fed_until', 0)) - checked)
        if elapsed >= needed or (now_ts - checked) >= min_checkpoint_seconds:
            return True
    return False


def tick_farms(scheduler, token, enabled):
    from datetime import timedelta
    stale = timezone.now() - timedelta(minutes=15)
    for action in WorldAction.objects.filter(snapshot__farm=True, status='claimed', updated_at__lt=stale).select_related('record', 'agent')[:20]:
        action.status, action.result = 'failed', {'reason': '经营中断，已提交操作保留，剩余操作停止'}
        action.save(update_fields=['status', 'result', 'updated_at'])
        finish(action, scheduler)
    for action in WorldAction.objects.filter(snapshot__farm=True, status__in=['success', 'failed', 'skipped'], effects_done=False).select_related('record', 'agent')[:20]:
        finish(action, scheduler)
    if not enabled:
        return
    # 即使任务暂停，也继续已承诺的自然生长；仅在到期成熟/产出或达到检查点间隔时落库，避免每 30s 重写整份 state JSON。
    now_ts = timezone.now().timestamp()
    for farm_id, state in AgentFarm.objects.values_list('pk', 'state'):
        if _farm_needs_advance(state, now_ts):
            advance_farm(farm_id)
    from .farm_automation import tick_automation
    tick_automation(token)
    return
