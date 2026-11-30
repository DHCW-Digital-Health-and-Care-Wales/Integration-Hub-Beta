"""Unit tests for dashboard.services.alarm_scheduler (24/7 background evaluation)."""

from __future__ import annotations

import threading
from unittest.mock import patch

from dashboard.services import alarm_scheduler


class TestRunOnce:
    def test_evaluates_all_three_alarms_and_isolates_failures(self) -> None:
        with (
            patch.object(alarm_scheduler, "get_alarm_status", side_effect=RuntimeError("kql timeout")),
            patch.object(alarm_scheduler, "get_alarm2_status", return_value=[{"id": "a2"}]),
            patch.object(alarm_scheduler, "get_alarm3_status", return_value=[{"id": "a3a"}, {"id": "a3b"}]),
        ):
            counts = alarm_scheduler.run_once()

        assert counts == {"alarm1": -1, "alarm2": 1, "alarm3": 2}


class TestStartStopScheduler:
    def teardown_method(self) -> None:
        alarm_scheduler.stop_background_scheduler()

    def test_skips_start_when_disabled_or_unconfigured_or_under_pytest(self) -> None:
        assert alarm_scheduler.start_background_scheduler() is False

        with (
            patch.object(alarm_scheduler, "_running_under_tests", return_value=False),
            patch.object(alarm_scheduler.config, "ALARM_BACKGROUND_EVAL_ENABLED", False),
            patch.object(alarm_scheduler.config, "AZURE_LOG_ANALYTICS_WORKSPACE_ID", "ws-1"),
        ):
            assert alarm_scheduler.start_background_scheduler() is False

        with (
            patch.object(alarm_scheduler, "_running_under_tests", return_value=False),
            patch.object(alarm_scheduler.config, "ALARM_BACKGROUND_EVAL_ENABLED", True),
            patch.object(alarm_scheduler.config, "DEMO_MODE", True),
            patch.object(alarm_scheduler.config, "AZURE_LOG_ANALYTICS_WORKSPACE_ID", "ws-1"),
        ):
            assert alarm_scheduler.start_background_scheduler() is False

        with (
            patch.object(alarm_scheduler, "_running_under_tests", return_value=False),
            patch.object(alarm_scheduler.config, "ALARM_BACKGROUND_EVAL_ENABLED", True),
            patch.object(alarm_scheduler.config, "AZURE_LOG_ANALYTICS_WORKSPACE_ID", ""),
        ):
            assert alarm_scheduler.start_background_scheduler() is False

    def test_starts_idempotently_runs_evaluation_and_stops_cleanly(self) -> None:
        ran = threading.Event()

        def fake_run_once() -> dict[str, int]:
            ran.set()
            return {"alarm1": 0, "alarm2": 0, "alarm3": 0}

        with (
            patch.object(alarm_scheduler, "_running_under_tests", return_value=False),
            patch.object(alarm_scheduler.config, "ALARM_BACKGROUND_EVAL_ENABLED", True),
            patch.object(alarm_scheduler.config, "AZURE_LOG_ANALYTICS_WORKSPACE_ID", "ws-1"),
            patch.object(alarm_scheduler, "run_once", side_effect=fake_run_once),
        ):
            assert alarm_scheduler.start_background_scheduler(initial_delay_seconds=0.0) is True
            assert alarm_scheduler.start_background_scheduler(initial_delay_seconds=0.0) is False
            assert ran.wait(timeout=2.0)

        alarm_scheduler.stop_background_scheduler()
        assert alarm_scheduler._scheduler_thread is None
