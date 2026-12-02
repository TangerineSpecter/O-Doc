"""One-second independent polling; no offline catch-up or world-slot ownership while waiting."""
import atexit
import logging
import os
import sys
import threading
from django.db.models import Q
from django.db import close_old_connections
from .models import Exploration, CombatRuntime
from .explorations import tick, finish
from ..execution import execution_lease
from ..life_time import storage_time, local_time
from ..farm_gate import farm_gate

_thread=None
_stop=threading.Event()
_preparations={}
logger=logging.getLogger(__name__)


def recover_stopped_process():
    """A hard stop may skip atexit. Revoke permits before a new process advances."""
    requests = CombatRuntime.objects.filter(pk='combat-worker').values_list('requests', flat=True).first()
    pid = requests.get('process_id') if isinstance(requests, dict) else None
    if not pid or pid == os.getpid():
        return
    with farm_gate():
        runtime=CombatRuntime.objects.filter(pk='combat-worker').first()
        pid=runtime.requests.get('process_id') if runtime else None
        if not pid or pid==os.getpid():return
        try:os.kill(pid,0)
        except ProcessLookupError:
            from .sync import revoke
            from django.db import transaction
            with transaction.atomic():
                revoke(disable_auto=False)
                runtime.requests={};runtime.save(update_fields=['requests'])
        except PermissionError:return


def prepare_one(identity):
    try:
        close_old_connections()
        with execution_lease(CombatRuntime,{'pk':identity}) as token:
            if token:
                from .preparation import prepare
                prepare(identity)
    except Exception:
        logger.exception('探索准备失败 run=%s',identity)
    finally:close_old_connections()


def promote_one(identity):
    try:
        close_old_connections()
        from .preparation import promotion
        promotion(identity,require_permit=True)
    except Exception:
        logger.exception('探索转职判断失败，档案保留可转职分支 run=%s',identity)
    finally:
        with farm_gate():
            runtime=CombatRuntime.objects.filter(pk=identity).first()
            if runtime:
                runtime.requests.pop('promotion_allowed',None);runtime.save(update_fields=['requests'])
        close_old_connections()


def advance():
    recover_stopped_process()
    for key, worker in list(_preparations.items()):
        if not worker.is_alive():
            _preparations.pop(key, None)
    from .models import CombatProfile
    from .party_models import AdventureParty
    from .reservation_models import AdventureReservation
    now_storage = storage_time(local_time())
    has_open_runs = Exploration.objects.filter(status__in=('preparing', 'active', 'paused', 'settling')).exists()
    has_active_party = AdventureParty.objects.filter(status='active').exists()
    has_reservations = AdventureReservation.objects.filter(status__in=('reserved', 'preparing', 'active')).exists()
    has_promotions = CombatRuntime.objects.filter(promotion_pending=True).exists()
    has_due_rests = CombatProfile.objects.filter(rest_until__isnull=False, rest_until__lte=now_storage).exists()
    if not (has_open_runs or has_active_party or has_reservations or has_promotions or has_due_rests):
        return
    if has_open_runs:
        from ..life_activity_recovery import reconcile
        reconcile(domain='exploration')
    with execution_lease(CombatRuntime,{'pk':'combat-worker'}) as token:
        if not token:return
        pid = os.getpid()
        current_requests = CombatRuntime.objects.filter(pk='combat-worker', token=token).values_list('requests', flat=True).first()
        if not isinstance(current_requests, dict) or current_requests.get('process_id') != pid:
            CombatRuntime.objects.filter(pk='combat-worker',token=token).update(requests={'process_id':pid})
        if has_reservations:
            from ..life_models import LifeConfig
            from .reservation_execution import tick as tick_reservations
            for life_config in LifeConfig.objects.all():
                tick_reservations(life_config)
        if has_open_runs:
            from .recovery import recover
            recover()
        if has_due_rests:
            recover_expired_rests()
        if has_open_runs:
            for row in Exploration.objects.filter(status='active',next_tick_at__lte=storage_time(local_time())).exclude(snapshot__has_key='party_id').values('id','revision'):
                tick(row['id'],row['revision'])
        if has_active_party:
            from .party_tick import tick as party_tick
            for row in AdventureParty.objects.filter(status='active').values('id', 'revision'):
                party_tick(row['id'], row['revision'])
        if has_open_runs:
            for pending in Exploration.objects.filter(status='preparing').exclude(phase__in=('waiting_party', 'waiting_reservation')).filter(id__in=CombatRuntime.objects.filter(authorized=True).values('id')):
                from datetime import datetime
                retry = pending.snapshot.get('preparation_retry_at')
                if retry and local_time(datetime.fromisoformat(retry)) > local_time():
                    continue
                identity = pending.pk
                existing=_preparations.get(identity)
                if existing and existing.is_alive():continue
                worker=threading.Thread(target=prepare_one,args=(identity,),name='combat-prepare',daemon=True)
                _preparations[identity]=worker;worker.start()
        if has_promotions:
            from .facts import append
            from django.db import transaction
            promotable=Exploration.objects.filter(
                (Q(ended_at__isnull=False)|Q(status='paused')),
                id__in=CombatRuntime.objects.filter(promotion_pending=True).values('id'))
            for run in promotable:
                with farm_gate(),transaction.atomic():
                    runtime=CombatRuntime.objects.select_for_update().filter(pk=run.pk).first()
                    if not runtime or not runtime.promotion_pending or runtime.requests.get('promotion_allowed'):
                        continue
                    append(CombatProfile.objects.get(pk=run.actor_id),run.pk+':promotion_attempt','promotion_attempt',{},run)
                    runtime.promotion_pending=False
                    runtime.requests={**runtime.requests,'promotion_allowed':True};runtime.save(update_fields=['promotion_pending','requests'])
                threading.Thread(target=promote_one,args=(run.pk,),name='combat-promotion',daemon=True).start()


def recover_expired_rests(now=None):
    """Periodically self-heal fallen residents even when nobody opens the UI."""
    from django.db import transaction
    from .models import CombatProfile
    from .profiles import recover_expired_rest
    point=local_time(now)
    identities=CombatProfile.objects.filter(rest_until__isnull=False,rest_until__lte=storage_time(point)).values_list('pk',flat=True)
    for identity in identities:
        try:
            with farm_gate(),transaction.atomic():
                profile=CombatProfile.objects.select_for_update().filter(pk=identity).first()
                if profile:recover_expired_rest(profile,point)
        except Exception:
            logger.exception('倒地休息到期恢复失败 actor=%s',identity)


def loop():
    from .store import install
    installed = False
    while not _stop.is_set():
        try:
            close_old_connections()
            if not installed:
                install()
                installed = True
            advance()
        except Exception:logger.exception('探索推进暂不可用，将重试')
        finally:close_old_connections()
        _stop.wait(1)


def start():
    global _thread
    from system_settings.sync_scheduler import _is_server_process
    if os.getenv('ODOC_DISABLE_COMBAT_WORKER')=='1' or not (_is_server_process() or ('runserver' in sys.argv and '--noreload' in sys.argv)) or (_thread and _thread.is_alive()):return
    _stop.clear();_thread=threading.Thread(target=loop,name='combat-ticks',daemon=True);_thread.start()


def stop():
    _stop.set()
    if _thread and _thread.is_alive():_thread.join(timeout=2)
    if not _thread:return
    try:
        from .sync import revoke
        with farm_gate():revoke(disable_auto=False)
    except Exception:logger.exception('关闭探索授权失败')


atexit.register(stop)
