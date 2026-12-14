"""Publish-slot and run-lock helpers shared by daily_generate and the admin button."""
import os
import time
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

LOG_DIR = Path(settings.BASE_DIR) / "logs"
LOCK_FILE = LOG_DIR / "blog_generate.lock"
LOG_FILE = LOG_DIR / "blog_generate.log"
STALE_AFTER = 3 * 3600          # a lock older than this is from a crashed run


def publish_tz():
    """Time zone for publish slots. Spacesmith's TIME_ZONE is UTC, so slots are
    anchored to Dubai time instead (override with BLOG_PUBLISH_TIMEZONE)."""
    return ZoneInfo(getattr(settings, "BLOG_PUBLISH_TIMEZONE", "Asia/Dubai"))


def local(dt):
    return dt.astimezone(publish_tz())


def tomorrow_9am():
    hour, minute = getattr(settings, "BLOG_PUBLISH_TIME", (9, 0))
    t = local(timezone.now()) + timedelta(days=1)
    return t.replace(hour=hour, minute=minute, second=0, microsecond=0)


def used_in_slot(batch, slot):
    return batch.topics.filter(planned_publish_at=slot,
                               status__in=["done", "processing"]).count()


def next_free_slot(batch, start=None):
    """First 9 AM slot from `start` (default tomorrow) whose daily limit isn't full."""
    slot = start or tomorrow_9am()
    for _ in range(366):
        if used_in_slot(batch, slot) < batch.daily_limit:
            return slot
        slot += timedelta(days=1)
    return slot


def _pid_alive(pid):
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(0x1000, False, pid)      # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        k32.GetExitCodeProcess(handle, ctypes.byref(code))
        k32.CloseHandle(handle)
        return code.value == 259                           # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                                        # alive, other user
    return True


def lock_pid():
    try:
        return int(LOCK_FILE.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def is_running():
    """True while a generation run holds the lock. A lock whose process has
    died (crash, server restart, deploy) or that is very old doesn't count."""
    try:
        age = time.time() - LOCK_FILE.stat().st_mtime
    except FileNotFoundError:
        return False
    if age >= STALE_AFTER:
        return False
    pid = lock_pid()
    return pid is None or _pid_alive(pid)


def log_tail(lines=25):
    try:
        with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-lines:])
    except FileNotFoundError:
        return ""


@contextmanager
def run_lock():
    """Yields True if this process got the lock, False if another run holds it."""
    LOG_DIR.mkdir(exist_ok=True)
    if LOCK_FILE.exists() and not is_running():
        LOCK_FILE.unlink(missing_ok=True)            # stale lock
    try:
        fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        yield False
        return
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield True
    finally:
        LOCK_FILE.unlink(missing_ok=True)
