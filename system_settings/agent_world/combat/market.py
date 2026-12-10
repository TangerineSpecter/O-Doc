"""Combat NPC trades are ordinary market-session transactions."""
from decimal import Decimal
from .models import EquipmentInstance, CombatProfile
from .profiles import idle
from .store import current
from .facts import append
from ..inventory_stock import add_stock


def transact(owner,agent,key,operation,change_money,at,*,protect_goals=False,retention_free_rows=None,protect_future=True):
    profile=CombatProfile.objects.select_for_update().filter(pk=agent.pk,owner_id=owner).first()
    if not profile:
        from .profiles import ensure
        profile=ensure(owner,agent)
    catalog=current(profile.catalog_id)
    kind=operation['kind']
    count=operation.get('quantity',1)
    from ..market_service import quantity
    count = quantity(count)
    if kind=='buy_potion':
        if count>20:raise ValueError('单次药剂采购最多 20 瓶')
        row=catalog.row('potions',operation.get('potion_id'))
        if row['enabled']!='1' or int(row['required_level'])>profile.progression['level']:raise ValueError('药剂未开放')
        amount=Decimal(row['purchase_price'])*count
        change_money(agent,-amount,key,at)
        item=add_stock(agent.pk,owner,agent.name,'combat.'+row['id'],count,row['name'],'combat_potion',row['purchase_price'],key)
        return {'name':row['name'],'quantity':count,'total':str(amount),'item_id':item.pk,'deltas':[{'actor_id':agent.pk,'amount':str(-amount)}]}
    idle(profile)
    if kind=='sell_combat_material':
        row=catalog.row('materials',operation.get('material_id'))
        from ..crafting_materials import available_pool
        from ..alchemy_materials import allocate, consume, material_pool
        if retention_free_rows is None:
            pool = available_pool(owner, agent.pk, protect_goals=protect_goals)
        else:
            pool = material_pool(agent.pk, owner)
            for item in pool:
                item['quantity'] = min(item['quantity'], retention_free_rows.get(item['inventory_id'], 0))
        materials = allocate(pool, [{'sku': 'combat.' + row['id'], 'quantity': count}])
        consume(agent.pk,owner,materials)
        amount=Decimal(row['sale_price'])*count
        result={'name':row['name'],'quantity':count,'total':str(amount)}
    elif kind=='sell_combat_equipment':
        item=EquipmentInstance.objects.select_for_update().filter(pk=operation.get('equipment_id'),owner_id=owner,actor_id=agent.pk,sold=False).first()
        if not item or item.bound or item.locked or item.pk in profile.loadout.values():raise ValueError('装备不可出售：已穿戴、收藏或绑定')
        from .equipment_protection import above_resident_level
        if protect_future and above_resident_level(item.snapshot, profile.progression):
            raise ValueError('装备等级高于角色等级，暂不能出售')
        from ..market_models import MarketListing
        if MarketListing.objects.filter(owner_id=owner, status='active',
                item__source__kind='combat_equipment', item__source__equipment_id=item.pk).exists():
            raise ValueError('装备正在居民集市挂牌，请先撤回')
        if count!=1:raise ValueError('装备只能单件出售')
        amount=item.value;item.sold=True;item.retained_for_adventure=False;item.save()
        from ..market_no_buy import clear_equipment
        clear_equipment(item.pk)
        result={'name':item.snapshot['name'],'quantity':1,'total':str(amount)}
    else:raise ValueError('未知战斗商店操作')
    change_money(agent,amount,key,at)
    return {**result,'deltas':[{'actor_id':agent.pk,'amount':str(amount)}]}


def record(agent,key,operation,result):
    if (operation['kind'] in ('buy_potion','sell_combat_material','sell_combat_equipment','list_combat_equipment')
            or (operation['kind'] == 'buy_listing' and result.get('equipment_id'))):
        append(CombatProfile.objects.get(pk=agent.pk),key+':combat','trade',{'arguments':operation,'transaction_id':key,'result':result})
