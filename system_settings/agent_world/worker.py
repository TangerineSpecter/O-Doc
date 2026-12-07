"""月榜与市场维护独立于 Agent 任务开关，不触发居民自主行动；恢复本机已授权的人工配图。"""
import atexit
import os
import sys
import logging
import threading
import time
from django.db import OperationalError, ProgrammingError, close_old_connections
from system_settings.sync_scheduler import _is_server_process, get_scheduler_initial_delay_seconds
from .settlement import recover_months

_last_attempt = 0.0
_combat_maintenance_day = None
_combat_backfill_retry_at = 0.0
_combat_backfill_cursor = ''
_combat_backfill_failed_in_cycle = False
_fishing_backfill_retry_at = 0.0
_fishing_backfill_cursor = ''
_fishing_backfill_failed_in_cycle = False
_lock = threading.Lock()
_start_lock = threading.Lock()
_thread = None
_daily_thread = None
_analytics_thread = None
_archive_thread = None
_stop = threading.Event()
_archive_cond = threading.Condition()
_archive_pending_phases: set[str] = set()
_WORKER_RETRY_SECONDS = 60
_ARCHIVE_INTERVAL_SECONDS = 1800
_ARCHIVE_DEBOUNCE_SECONDS = 3
logger = logging.getLogger(__name__)


def request_archive_wake(phases: tuple[str, ...] = ('combat', 'fishing')) -> None:
    """Wake the background archive thread after a battle or fishing trip settles (debounced, non-blocking)."""
    if not (_archive_thread and _archive_thread.is_alive()):
        return
    valid = {p for p in phases if p in ('combat', 'fishing')}
    if not valid:
        return
    with _archive_cond:
        _archive_pending_phases.update(valid)
        _archive_cond.notify()


def advance_world_months() -> None:
    global _last_attempt
    if not _lock.acquire(blocking=False):
        return
    try:
        from .social_media_worker import start_manual_image_worker
        start_manual_image_worker()
        from .social_theatre_worker import start_manual_theatre_worker
        start_manual_theatre_worker()
        now = time.monotonic()
        if now-_last_attempt >= 60:
            _last_attempt = now
            recover_months()
        from .market_models import MarketConfig
        from .market_shop import current_batch
        from .market_sessions import cleanup
        cleanup(restart=True)
        from .investment_worker import tick_values
        try:
            tick_values()
        except (OperationalError, ProgrammingError):
            logger.debug('投资估值表暂不可用，将重试', exc_info=True)
        except Exception:
            logger.exception('投资估值维护失败，将重试；继续市场维护')
        for owner in MarketConfig.objects.values_list('pk', flat=True):
            current_batch(owner)
        maintain_combat_history()
        maintain_combat_daily_backfill()
        maintain_fishing_daily_backfill()
    except (OperationalError, ProgrammingError):
        logger.debug('Agent 世界表暂不可用，将重试', exc_info=True)
    except Exception:
        logger.exception('Agent 世界维护失败，将自动重试')
    finally:
        _lock.release()


def maintain_combat_history() -> None:
    """The legacy deletion path is retired even when an old setting remains."""
    global _combat_maintenance_day
    from .combat.migration_guard import is_protected
    if is_protected():
        return
    try:
        retention = int(os.getenv('ODOC_COMBAT_ARCHIVE_DAYS', '0'))
    except ValueError:
        retention = 0
    if retention <= 0:
        return
    from .life_time import local_time
    today = local_time().date()
    if _combat_maintenance_day == today:
        return
    logger.warning('旧战斗归档已停用，ODOC_COMBAT_ARCHIVE_DAYS=%s 不影响后台回合清理', retention)
    _combat_maintenance_day = today


def maintain_combat_daily_backfill() -> None:
    """Optionally process a small party page while the migration gate is active."""
    global _combat_backfill_retry_at, _combat_backfill_cursor, _combat_backfill_failed_in_cycle
    if os.getenv('ODOC_COMBAT_DAILY_BACKFILL', '').strip().lower() not in ('1', 'true', 'yes', 'on'):
        return
    from .combat.migration_guard import is_protected
    if not is_protected() or time.monotonic() < _combat_backfill_retry_at:
        return
    from .combat.party_daily_backfill import backfill_batch
    try:
        result = backfill_batch(after=_combat_backfill_cursor, limit=3, max_seconds=10)
        _combat_backfill_failed_in_cycle |= bool(result['failures'])
        _combat_backfill_cursor = result['next_after'] if result['has_more'] else ''
        delay = 1800 if not result['has_more'] and _combat_backfill_failed_in_cycle else 60
        _combat_backfill_retry_at = time.monotonic() + delay
        if not result['has_more']:
            _combat_backfill_failed_in_cycle = False
        if result['created']:
            logger.info('已回填 %s 场组队冒险每日贡献，原始回合未删除', result['created'])
        for item in result['failures']:
            logger.warning('组队每日贡献回填受阻 party=%s：%s', item['party_id'], item['reason'])
    except Exception:
        _combat_backfill_retry_at = time.monotonic() + 1800
        logger.exception('组队每日贡献回填失败，将自动重试')


def maintain_fishing_daily_backfill() -> None:
    """Optionally process a small fishing page while migration is protected."""
    global _fishing_backfill_retry_at, _fishing_backfill_cursor, _fishing_backfill_failed_in_cycle
    if os.getenv('ODOC_FISHING_DAILY_BACKFILL', '').strip().lower() not in ('1', 'true', 'yes', 'on'):
        return
    from .combat.migration_guard import is_protected
    if not is_protected() or time.monotonic() < _fishing_backfill_retry_at:
        return
    from .fishing.daily_backfill import backfill_batch
    try:
        result = backfill_batch(after=_fishing_backfill_cursor, limit=5, max_seconds=10)
        _fishing_backfill_failed_in_cycle |= bool(result['failures'])
        _fishing_backfill_cursor = result['next_after'] if result['has_more'] else ''
        delay = 1800 if not result['has_more'] and _fishing_backfill_failed_in_cycle else 60
        _fishing_backfill_retry_at = time.monotonic() + delay
        if not result['has_more']:
            _fishing_backfill_failed_in_cycle = False
        if result['created']:
            logger.info('已回填 %s 场出钓每日贡献，原始事件未删除', result['created'])
        for item in result['failures']:
            logger.warning('钓鱼每日贡献回填受阻 trip=%s：%s', item['trip_id'], item['reason'])
    except Exception:
        _fishing_backfill_retry_at = time.monotonic() + 1800
        logger.exception('钓鱼每日贡献回填失败，将自动重试')


def _loop() -> None:
    _stop.wait(get_scheduler_initial_delay_seconds())
    while not _stop.is_set():
        close_old_connections()
        advance_world_months()
        close_old_connections()
        # Align maintenance to wall-clock minutes, including each Shanghai hour boundary.
        _stop.wait(max(0.1, 60 - time.time() % 60))


def _daily_loop() -> None:
    from .combat.party_daily_automatic import run_loop
    if not _stop.wait(get_scheduler_initial_delay_seconds()):
        run_loop(_stop)


def _archive_loop() -> None:
    from .maintenance.policy import archive_enabled
    from .maintenance.runner import run_maintenance_cycle

    if _stop.wait(max(30, get_scheduler_initial_delay_seconds())):
        return
    next_full_at = time.monotonic()
    while not _stop.is_set():
        now = time.monotonic()
        pending: tuple[str, ...] = ()
        run_full = now >= next_full_at
        if not run_full:
            with _archive_cond:
                if not _archive_pending_phases and not _stop.is_set():
                    wait_seconds = max(0.1, next_full_at - time.monotonic())
                    _archive_cond.wait(timeout=wait_seconds)
                if _stop.is_set():
                    return
                if _archive_pending_phases:
                    pending = tuple(sorted(_archive_pending_phases))
                    _archive_pending_phases.clear()
            if pending and not _stop.is_set():
                # Brief debounce coalesces simultaneous party-member completions into one pass.
                if _stop.wait(_ARCHIVE_DEBOUNCE_SECONDS):
                    return
                with _archive_cond:
                    if _archive_pending_phases:
                        pending = tuple(sorted(set(pending) | _archive_pending_phases))
                        _archive_pending_phases.clear()
            if time.monotonic() >= next_full_at:
                run_full = True
        if not run_full and not pending:
            continue

        close_old_connections()
        try:
            if archive_enabled():
                if run_full:
                    with _archive_cond:
                        _archive_pending_phases.clear()
                    summary = run_maintenance_cycle(batch_size=10000, token_max_days=5)
                    logger.info('后台数据归档维护完成: %s', summary)
                    next_full_at = time.monotonic() + _ARCHIVE_INTERVAL_SECONDS
                else:
                    summary = run_maintenance_cycle(phases=pending, batch_size=5000)
                    logger.info('活动结束即时归档完成(%s): %s', ','.join(pending), summary)
            elif run_full:
                next_full_at = time.monotonic() + _ARCHIVE_INTERVAL_SECONDS
        except (OperationalError, ProgrammingError):
            logger.debug('归档维护暂不可用，将重试', exc_info=True)
            if run_full:
                next_full_at = time.monotonic() + _ARCHIVE_INTERVAL_SECONDS
        except Exception:
            logger.exception('后台数据归档维护失败，将在下个周期重试')
            if run_full:
                next_full_at = time.monotonic() + _ARCHIVE_INTERVAL_SECONDS
        finally:
            close_old_connections()


def _supervise_loop(target, label: str) -> None:
    """Restart a loop after unexpected exceptions or returns, unless stopping."""
    while not _stop.is_set():
        try:
            target()
        except Exception:
            logger.exception('%s线程异常退出，将在 %s 秒后重试', label, _WORKER_RETRY_SECONDS)
        else:
            if _stop.is_set():
                return
            logger.warning('%s线程意外结束，将在 %s 秒后重试', label, _WORKER_RETRY_SECONDS)
        if _stop.wait(_WORKER_RETRY_SECONDS):
            return


def start_world_worker() -> None:
    global _thread, _daily_thread, _analytics_thread, _archive_thread
    server = _is_server_process() or ('runserver' in sys.argv and '--noreload' in sys.argv)
    if not server:
        return
    with _start_lock:
        months_alive = bool(_thread and _thread.is_alive())
        daily_alive = bool(_daily_thread and _daily_thread.is_alive())
        # A stopping worker may still be releasing resources; do not revive it.
        analytics_alive = bool(_analytics_thread and _analytics_thread.is_alive())
        archive_alive = bool(_archive_thread and _archive_thread.is_alive())
        if ((months_alive and daily_alive and analytics_alive and archive_alive)
                or (_stop.is_set() and any((months_alive, daily_alive, analytics_alive, archive_alive)))):
            return
        _stop.clear()
        if not months_alive:
            _thread = threading.Thread(target=_supervise_loop, args=(_loop, 'Agent 世界维护'),
                                       name='agent-world-months', daemon=True)
            _thread.start()
        if not daily_alive:
            _daily_thread = threading.Thread(target=_supervise_loop, args=(_daily_loop, '战斗统计'),
                                             name='agent-world-combat-statistics', daemon=True)
            _daily_thread.start()
        if not analytics_alive:
            from .analytics.archive_worker import run_loop
            _analytics_thread = threading.Thread(target=_supervise_loop, args=(lambda: run_loop(_stop), '居民统计'),
                                                name='resident-analytics', daemon=True)
            _analytics_thread.start()
        if not archive_alive:
            _archive_thread = threading.Thread(target=_supervise_loop, args=(_archive_loop, '数据压缩归档'),
                                               name='agent-world-archive', daemon=True)
            _archive_thread.start()


def stop_world_worker() -> None:
    with _start_lock:
        _stop.set()
        with _archive_cond:
            _archive_cond.notify_all()
        threads = (_thread, _daily_thread, _analytics_thread, _archive_thread)
    for thread in threads:
        if thread and thread.is_alive():
            thread.join(timeout=2)


atexit.register(stop_world_worker)
