"""Background 24/7 alarm evaluation loop.

Ensures Alarms 1, 2, and 3 continue evaluating and sending alert emails during
nights, weekends, and quiet periods when no operator browser tab is open and
polling the dashboard.

Each cycle runs through :func:`dashboard.services.cache.cached` so:
- When operators *are* actively viewing the dashboard, recent cache entries are
  reused rather than issuing duplicate Log Analytics queries.
- When no browser is open, the TTL expires and the scheduler drives fresh
  evaluations every ``ALARM_BACKGROUND_EVAL_INTERVAL_SECONDS``.
- Across multiple replicas (e.g. rolling deployments), Cosmos ETag leases in
  :mod:`dashboard.services.alarm_base` guarantee at-most-once alert dispatch.
"""

from __future__ import annotations

import atexit
import logging
import os
import sys
import threading

from dashboard import config
from dashboard.services import cache
from dashboard.services.alarm1 import get_alarm_status
from dashboard.services.alarm2 import get_alarm2_status
from dashboard.services.alarm3 import get_alarm3_status

log = logging.getLogger(__name__)

_scheduler_lock = threading.Lock()
_stop_event = threading.Event()
_scheduler_thread: threading.Thread | None = None
_atexit_registered = False


def _running_under_tests() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) or "pytest" in sys.modules


def run_once() -> dict[str, int]:
    """Run one evaluation pass across Alarms 1, 2, and 3, isolating per-alarm errors."""
    evaluators = (
        ("alarm1", "alarms", get_alarm_status),
        ("alarm2", "alarm2", get_alarm2_status),
        ("alarm3", "alarm3", get_alarm3_status),
    )
    counts: dict[str, int] = {}
    for label, cache_key, evaluator in evaluators:
        try:
            rows = cache.cached(cache_key, evaluator, ttl=config.API_CACHE_TTL)
            counts[label] = len(rows) if isinstance(rows, list) else 0
        except Exception as exc:  # noqa: BLE001 - background loop must isolate failures
            log.error("Background evaluation failed for %s: %s", label, exc, exc_info=True)
            counts[label] = -1
    return counts


def _scheduler_loop(interval_seconds: int, initial_delay_seconds: float) -> None:
    """Sleep until stopped, running :func:`run_once` on every interval tick."""
    if _stop_event.wait(initial_delay_seconds):
        return
    while not _stop_event.is_set():
        run_once()
        if _stop_event.wait(interval_seconds):
            break


def start_background_scheduler(*, initial_delay_seconds: float | None = None) -> bool:
    """Start the background alarm evaluator daemon thread if enabled and configured.

    Idempotent — calling more than once while running is a no-op returning ``False``.
    Automatically skipped in demo mode, when Log Analytics is unconfigured, or
    under pytest.
    """
    global _scheduler_thread, _atexit_registered  # noqa: PLW0603

    if not config.ALARM_BACKGROUND_EVAL_ENABLED:
        return False
    if config.DEMO_MODE or not config.AZURE_LOG_ANALYTICS_WORKSPACE_ID:
        return False
    if _running_under_tests():
        return False

    interval = max(30, int(config.ALARM_BACKGROUND_EVAL_INTERVAL_SECONDS))
    delay = float(min(15, interval)) if initial_delay_seconds is None else max(0.0, float(initial_delay_seconds))

    with _scheduler_lock:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            return False
        _stop_event.clear()
        thread = threading.Thread(
            target=_scheduler_loop,
            args=(interval, delay),
            name="alarm-bg-evaluator",
            daemon=True,
        )
        thread.start()
        _scheduler_thread = thread
        if not _atexit_registered:
            atexit.register(stop_background_scheduler)
            _atexit_registered = True
        log.info("Started 24/7 background alarm evaluator (interval=%ds, initial_delay=%.1fs)", interval, delay)
        return True


def stop_background_scheduler(timeout: float = 2.0) -> None:
    """Signal the background alarm evaluator thread to stop and wait briefly."""
    global _scheduler_thread  # noqa: PLW0603

    with _scheduler_lock:
        thread = _scheduler_thread
        _stop_event.set()
        _scheduler_thread = None

    if thread is not None and thread.is_alive():
        thread.join(timeout=timeout)
