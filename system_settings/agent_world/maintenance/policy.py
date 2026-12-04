"""Centralized retention & archive policy with safe environment overrides."""
from dataclasses import dataclass
import os

DISABLED_VALUES = frozenset({'0', 'false', 'no', 'off'})
DEFAULT_COMBAT_KEEP_BATTLES = 1


def _env_int(name: str, default: int, *, minimum: int = 1, maximum: int = 3650) -> int:
    raw = os.getenv(name, '').strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def archive_enabled() -> bool:
    return os.getenv('ODOC_ARCHIVE_ENABLED', '1').strip().lower() not in DISABLED_VALUES


@dataclass(frozen=True)
class ArchivePolicy:
    enabled: bool
    seal_cutoff_days: int
    combat_keep_battles: int
    token_detail_days: int
    world_detail_days: int
    world_action_days: int
    activity_work_days: int
    local_table_days: int
    sync_tombstone_days: int


def load_policy() -> ArchivePolicy:
    return ArchivePolicy(
        enabled=archive_enabled(),
        seal_cutoff_days=_env_int('ODOC_ARCHIVE_SEAL_DAYS', 2, minimum=1, maximum=90),
        combat_keep_battles=_env_int('ODOC_COMBAT_KEEP_BATTLES', DEFAULT_COMBAT_KEEP_BATTLES, minimum=1, maximum=50),
        token_detail_days=_env_int('ODOC_TOKEN_DETAIL_DAYS', 30, minimum=1, maximum=365),
        world_detail_days=_env_int('ODOC_WORLD_DETAIL_DAYS', 14, minimum=2, maximum=365),
        world_action_days=_env_int('ODOC_WORLD_ACTION_DAYS', 7, minimum=2, maximum=365),
        activity_work_days=_env_int('ODOC_ACTIVITY_WORK_DAYS', 30, minimum=3, maximum=365),
        local_table_days=_env_int('ODOC_LOCAL_TABLE_DAYS', 7, minimum=1, maximum=90),
        sync_tombstone_days=_env_int('ODOC_SYNC_TOMBSTONE_DAYS', 30, minimum=7, maximum=365),
    )
