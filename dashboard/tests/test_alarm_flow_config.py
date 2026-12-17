"""Tests for the per-flow alarm configuration screen (``/alarms/config``)."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask.testing import FlaskClient
from werkzeug.datastructures import MultiDict

from dashboard import app as app_module
from dashboard.routes import alarm_config

app = app_module.app

FLOWS: dict[str, dict[str, Any]] = {
    "phw-to-mpi": {"label": "PHW → MPI"},
    "pims-to-mpi": {"label": "PIMS → MPI"},
}

A1_RULES: list[dict[str, Any]] = [
    {"id": "phw-to-mpi", "display_name": "PHW Inactivity", "workflow_id": "phw-to-mpi", "alarm_enabled": True,
     "day_threshold_minutes": 60, "evening_threshold_minutes": 120, "weekend_threshold_minutes": 240,
     "alerting_gap_minutes": 60, "email_alerts_enabled": False, "email_ooh_enabled": False},
    {"id": "pims-to-mpi", "display_name": "PIMS Inactivity", "workflow_id": "pims-to-mpi", "alarm_enabled": True,
     "day_threshold_minutes": 60, "evening_threshold_minutes": 120, "weekend_threshold_minutes": 240,
     "alerting_gap_minutes": 60, "email_alerts_enabled": False, "email_ooh_enabled": False},
]
A3_RULES: list[dict[str, Any]] = [
    {"id": "phw-to-mpi-failures", "display_name": "PHW Failures", "workflow_id": "phw-to-mpi",
     "alarm_enabled": False, "window_duration_minutes": 15, "threshold": 1, "alerting_gap_minutes": 60,
     "email_alerts_enabled": False, "email_ooh_enabled": False},
]


def _stored(rules: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a fresh stored config document (``{"rules": {id: cfg}}``) from page-data rows."""
    return {"rules": {r["id"]: {k: v for k, v in r.items() if k != "id"} for r in rules}}


@pytest.fixture()
def client() -> Generator[FlaskClient, None, None]:
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


@pytest.fixture()
def saves() -> Generator[dict[int, MagicMock], None, None]:
    """Stub config reads with fixed rules and capture every save call per alarm type."""
    mocks = {1: MagicMock(), 2: MagicMock(), 3: MagicMock()}
    with (
        patch("dashboard.routes.alarm_config.get_flows", return_value=FLOWS),
        patch("dashboard.routes.alarm_config.get_config_page_data", return_value=A1_RULES),
        patch("dashboard.routes.alarm_config.get_alarm2_config_page_data", return_value=[]),
        patch("dashboard.routes.alarm_config.get_alarm3_config_page_data", return_value=A3_RULES),
        patch("dashboard.routes.alarm_config.load_alarm_config", side_effect=lambda: _stored(A1_RULES)),
        patch("dashboard.routes.alarm_config.load_alarm2_config", side_effect=lambda: {"rules": {}}),
        patch("dashboard.routes.alarm_config.load_alarm3_config", side_effect=lambda: _stored(A3_RULES)),
        patch("dashboard.routes.alarm_config.save_alarm_config", mocks[1]),
        patch("dashboard.routes.alarm_config.save_alarm2_config", mocks[2]),
        patch("dashboard.routes.alarm_config.save_alarm3_config", mocks[3]),
    ):
        yield mocks


class TestFlowConfigPageGet:
    def test_no_flow_shows_prompt(self, client: FlaskClient, saves: dict[int, MagicMock]) -> None:
        response = client.get("/alarms/config")
        assert response.status_code == 200
        assert b"Select a flow to configure its alarms." in response.data
        assert b'data-flow-id="phw-to-mpi"' in response.data
        assert b'id="flow-config-form"' not in response.data

    def test_selected_flow_shows_only_its_rules_for_all_alarm_types(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        response = client.get("/alarms/config?flow=phw-to-mpi")
        assert response.status_code == 200
        assert b'id="a1-rule-phw-to-mpi"' in response.data
        assert b'id="a3-rule-phw-to-mpi-failures"' in response.data
        assert b"PIMS Inactivity" not in response.data
        # Alarm 2 has no rules for this flow.
        assert b"No Alarm 2 rules are configured for this flow." in response.data
        assert b'action="/alarms/config?flow=phw-to-mpi"' in response.data

    def test_add_panels_are_scoped_to_flow_and_disabled_until_opened(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        response = client.get("/alarms/config?flow=phw-to-mpi")
        for prefix in (b"a1-", b"a2-", b"a3-"):
            assert b'name="' + prefix + b'new_workflow_id" value="phw-to-mpi" disabled' in response.data

    @pytest.mark.parametrize(
        ("prefix", "marker"),
        [("a1-", b"MESSAGE_RECEIVED"), ("a2-", b"messages_sent"), ("a3-", b"Lookback Window")],
    )
    def test_each_alarm_section_has_help_button_and_panel(
        self, client: FlaskClient, saves: dict[int, MagicMock], prefix: str, marker: bytes
    ) -> None:
        response = client.get("/alarms/config?flow=phw-to-mpi")
        html = response.data
        assert f'data-bs-target="#{prefix}help"'.encode() in html
        # Panels follow the form, so each chunk after a split holds exactly one panel.
        chunks = html.split(b'<div class="offcanvas offcanvas-end')
        panel = next(c for c in chunks[1:] if f'id="{prefix}help"'.encode() in c)
        assert b"What it does" in panel
        assert b"How to configure" in panel
        assert marker in panel

    def test_help_panels_absent_without_selected_flow(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        assert b'id="a1-help"' not in client.get("/alarms/config").data

    def test_email_switch_disabled_when_email_not_configured(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        with patch("dashboard.routes.alarm_config.email_alerts_configured", return_value=False):
            response = client.get("/alarms/config?flow=phw-to-mpi")
        assert b"Configure Azure Communication Services email settings to enable" in response.data

    def test_custom_workflow_id_is_accepted_as_new_flow(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        response = client.get("/alarms/config?flow=new-flow_1")
        assert response.status_code == 200
        assert b"is not a discovered flow" in response.data
        assert b'id="flow-config-form"' in response.data

    @pytest.mark.parametrize("bad_id", ["-leading-dash", "has space", "a" * 121, "x'or'1", "dotted.id"])
    def test_invalid_workflow_id_is_rejected(
        self, client: FlaskClient, saves: dict[int, MagicMock], bad_id: str
    ) -> None:
        response = client.get("/alarms/config", query_string={"flow": bad_id})
        assert response.status_code == 200
        assert b"Invalid workflow ID." in response.data
        assert b'id="flow-config-form"' not in response.data

    def test_get_loads_alarm_configs_only_once(self, client: FlaskClient) -> None:
        with (
            patch("dashboard.routes.alarm_config.get_flows", return_value=FLOWS) as mock_flows,
            patch("dashboard.routes.alarm_config.get_config_page_data", return_value=A1_RULES) as mock_a1,
            patch("dashboard.routes.alarm_config.get_alarm2_config_page_data", return_value=[]) as mock_a2,
            patch("dashboard.routes.alarm_config.get_alarm3_config_page_data", return_value=A3_RULES) as mock_a3,
        ):
            response = client.get("/alarms/config?flow=phw-to-mpi")

        assert response.status_code == 200
        mock_flows.assert_called_once()
        mock_a1.assert_called_once()
        mock_a2.assert_called_once()
        mock_a3.assert_called_once()


class TestFlowConfigPagePost:
    def test_post_without_valid_flow_is_rejected(self, client: FlaskClient, saves: dict[int, MagicMock]) -> None:
        assert client.post("/alarms/config", data={"a1-alerting_gap_x": "5"}).status_code == 400
        assert client.post("/alarms/config?flow=bad%20id", data={}).status_code == 400
        assert not any(m.called for m in saves.values())

    def test_only_submitted_alarm_types_are_saved(self, client: FlaskClient, saves: dict[int, MagicMock]) -> None:
        response = client.post(
            "/alarms/config?flow=phw-to-mpi",
            data={"a3-alerting_gap_phw-to-mpi-failures": "30",
                  "a3-threshold_phw-to-mpi-failures": "4", "a3-window_duration_phw-to-mpi-failures": "10"},
        )
        assert response.status_code == 200
        assert b"Configuration saved successfully." in response.data
        assert not saves[1].called and not saves[2].called
        rule = saves[3].call_args[0][0]["rules"]["phw-to-mpi-failures"]
        assert rule["threshold"] == 4
        assert rule["window_duration_minutes"] == 10
        assert rule["alerting_gap_minutes"] == 30
        assert rule["workflow_id"] == "phw-to-mpi"

    def test_add_rule_uses_selected_flow_and_highlights_it(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        response = client.post(
            "/alarms/config?flow=pims-to-mpi",
            data={"a2-new_workflow_id": "pims-to-mpi", "a2-new_enabled": "on", "a2-new_day_threshold": "30"},
        )
        assert response.status_code == 200
        rules = saves[2].call_args[0][0]["rules"]
        assert len(rules) == 1
        (new_rid, new_rule), = rules.items()
        assert new_rule["workflow_id"] == "pims-to-mpi"
        assert new_rule["alarm_enabled"] is True
        assert new_rule["day_threshold_minutes"] == 30
        assert f'"a2-rule-{new_rid}"'.encode() in response.data

    def test_same_rule_id_across_alarm_types_does_not_collide(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        shared = [{"id": "shared", "workflow_id": "phw-to-mpi", "alerting_gap_minutes": 60}]
        with (
            patch("dashboard.routes.alarm_config.load_alarm_config", side_effect=lambda: _stored(shared)),
            patch("dashboard.routes.alarm_config.load_alarm2_config", side_effect=lambda: _stored(shared)),
        ):
            client.post(
                "/alarms/config?flow=phw-to-mpi",
                data={"a1-alerting_gap_shared": "11", "a2-alerting_gap_shared": "22"},
            )
        assert saves[1].call_args[0][0]["rules"]["shared"]["alerting_gap_minutes"] == 11
        assert saves[2].call_args[0][0]["rules"]["shared"]["alerting_gap_minutes"] == 22
        assert not saves[3].called

    def test_delete_marks_rule_deleted_and_skips_update(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        client.post(
            "/alarms/config?flow=phw-to-mpi",
            data={"a1-delete_phw-to-mpi": "1", "a1-alerting_gap_phw-to-mpi": "99"},
        )
        rule = saves[1].call_args[0][0]["rules"]["phw-to-mpi"]
        assert rule["deleted"] is True
        assert rule["alerting_gap_minutes"] == 60

    def test_unsaved_seed_rule_can_be_edited(self, client: FlaskClient, saves: dict[int, MagicMock]) -> None:
        # phw-to-mpi-outgoing is an alarm2 seed rule and is absent from the stored config (load returns no rules).
        client.post(
            "/alarms/config?flow=phw-to-mpi",
            data={"a2-enabled_phw-to-mpi-outgoing": "on", "a2-day_threshold_phw-to-mpi-outgoing": "30",
                  "a2-alerting_gap_phw-to-mpi-outgoing": "45"},
        )
        rule = saves[2].call_args[0][0]["rules"]["phw-to-mpi-outgoing"]
        assert rule["alarm_enabled"] is True
        assert rule["day_threshold_minutes"] == 30
        assert rule["alerting_gap_minutes"] == 45
        assert rule["workflow_id"] == "phw-to-mpi"

    def test_unsaved_seed_rule_can_be_deleted(self, client: FlaskClient, saves: dict[int, MagicMock]) -> None:
        client.post("/alarms/config?flow=phw-to-mpi", data={"a2-delete_phw-to-mpi-outgoing": "1"})
        assert saves[2].call_args[0][0]["rules"]["phw-to-mpi-outgoing"]["deleted"] is True

    def test_seed_rule_for_another_flow_is_not_editable(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        client.post("/alarms/config?flow=pims-to-mpi", data={"a2-alerting_gap_phw-to-mpi-outgoing": "5"})
        assert "phw-to-mpi-outgoing" not in saves[2].call_args[0][0]["rules"]

    def test_unsaved_alarm3_seed_rule_can_be_edited_and_deleted(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        # phw-to-mpi-failures is an alarm3 seed rule; stub an empty stored config so it exists only in code.
        with patch("dashboard.routes.alarm_config.load_alarm3_config", side_effect=lambda: {"rules": {}}):
            client.post(
                "/alarms/config?flow=phw-to-mpi",
                data={"a3-enabled_phw-to-mpi-failures": "on", "a3-threshold_phw-to-mpi-failures": "4",
                      "a3-window_duration_phw-to-mpi-failures": "10", "a3-alerting_gap_phw-to-mpi-failures": "30"},
            )
            rule = saves[3].call_args[0][0]["rules"]["phw-to-mpi-failures"]
            assert rule["alarm_enabled"] is True
            assert rule["threshold"] == 4
            assert rule["window_duration_minutes"] == 10
            assert rule["workflow_id"] == "phw-to-mpi"

            client.post("/alarms/config?flow=phw-to-mpi", data={"a3-delete_phw-to-mpi-failures": "1"})
            assert saves[3].call_args[0][0]["rules"]["phw-to-mpi-failures"]["deleted"] is True

    def test_alarm3_seed_rule_for_another_flow_is_not_editable(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        with patch("dashboard.routes.alarm_config.load_alarm3_config", side_effect=lambda: {"rules": {}}):
            client.post("/alarms/config?flow=pims-to-mpi", data={"a3-alerting_gap_phw-to-mpi-failures": "5"})
        assert "phw-to-mpi-failures" not in saves[3].call_args[0][0]["rules"]


class TestFlowConfigScoping:
    """A crafted POST must not reach rules outside the flow selected in ``?flow=``."""

    def test_update_to_another_flows_rule_is_ignored(self, client: FlaskClient, saves: dict[int, MagicMock]) -> None:
        client.post("/alarms/config?flow=phw-to-mpi", data={"a1-alerting_gap_pims-to-mpi": "5"})
        assert saves[1].call_args[0][0]["rules"]["pims-to-mpi"]["alerting_gap_minutes"] == 60

    def test_delete_of_another_flows_rule_is_ignored(self, client: FlaskClient, saves: dict[int, MagicMock]) -> None:
        client.post("/alarms/config?flow=phw-to-mpi", data={"a1-delete_pims-to-mpi": "1"})
        assert not saves[1].call_args[0][0]["rules"]["pims-to-mpi"].get("deleted")

    def test_unknown_rule_id_is_not_created(self, client: FlaskClient, saves: dict[int, MagicMock]) -> None:
        client.post("/alarms/config?flow=phw-to-mpi", data={"a1-alerting_gap_injected": "5", "a1-delete_ghost": "1"})
        assert set(saves[1].call_args[0][0]["rules"]) == {"phw-to-mpi", "pims-to-mpi"}

    def test_posted_workflow_id_cannot_move_a_rule(self, client: FlaskClient, saves: dict[int, MagicMock]) -> None:
        client.post(
            "/alarms/config?flow=phw-to-mpi",
            data={"a1-alerting_gap_phw-to-mpi": "30", "a1-workflow_id_phw-to-mpi": "pims-to-mpi"},
        )
        assert saves[1].call_args[0][0]["rules"]["phw-to-mpi"]["workflow_id"] == "phw-to-mpi"

    def test_new_rule_uses_selected_flow_not_posted_value(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        client.post("/alarms/config?flow=pims-to-mpi", data={"a2-new_workflow_id": "phw-to-mpi"})
        (new_rule,) = saves[2].call_args[0][0]["rules"].values()
        assert new_rule["workflow_id"] == "pims-to-mpi"


class TestLegacyConfigRedirects:
    @pytest.mark.parametrize("url", ["/alarm-config", "/alarm2-config", "/alarm3-config"])
    def test_legacy_urls_redirect_to_flow_config(self, client: FlaskClient, url: str) -> None:
        response = client.get(url)
        assert response.status_code == 302
        assert response.headers["Location"] == "/alarms/config"

    def test_legacy_redirect_preserves_flow(self, client: FlaskClient) -> None:
        response = client.get("/alarm2-config?flow=phw-to-mpi")
        assert response.headers["Location"] == "/alarms/config?flow=phw-to-mpi"


class TestScopedForm:
    def test_strips_prefix_and_ignores_other_alarm_types(self) -> None:
        form = MultiDict([("a1-enabled_x", "on"), ("a2-enabled_x", "on"), ("flow", "f")])
        assert dict(alarm_config._scoped_form(form, "a1-")) == {"enabled_x": "on"}

    def test_empty_form_returns_empty(self) -> None:
        assert not alarm_config._scoped_form(MultiDict(), "a1-")


class TestPersistenceSafety:
    def test_aborts_save_and_returns_503_when_strict_load_fails(self, client: FlaskClient) -> None:
        from dashboard.services.cosmos_store import CosmosUnavailableError  # noqa: PLC0415

        mock_save = MagicMock()
        with (
            patch("dashboard.routes.alarm_config.get_flows", return_value=FLOWS),
            patch("dashboard.routes.alarm_config.get_config_page_data", return_value=A1_RULES),
            patch("dashboard.routes.alarm_config.get_alarm2_config_page_data", return_value=[]),
            patch("dashboard.routes.alarm_config.get_alarm3_config_page_data", return_value=[]),
            patch("dashboard.routes.alarm_config.load_alarm_config", side_effect=CosmosUnavailableError("down")),
            patch("dashboard.routes.alarm_config.save_alarm_config", mock_save),
        ):
            resp = client.post(
                "/alarms/config?flow=phw-to-mpi",
                data={"a1-alerting_gap_phw-to-mpi": "30"},
            )

        assert resp.status_code == 503
        mock_save.assert_not_called()
        assert b"save aborted to prevent data loss" in resp.data

    def test_returns_503_when_save_config_returns_false(self, client: FlaskClient) -> None:
        with (
            patch("dashboard.routes.alarm_config.get_flows", return_value=FLOWS),
            patch("dashboard.routes.alarm_config.get_config_page_data", return_value=A1_RULES),
            patch("dashboard.routes.alarm_config.get_alarm2_config_page_data", return_value=[]),
            patch("dashboard.routes.alarm_config.get_alarm3_config_page_data", return_value=[]),
            patch("dashboard.routes.alarm_config.load_alarm_config", return_value=_stored(A1_RULES)),
            patch("dashboard.routes.alarm_config.save_alarm_config", return_value=False),
        ):
            resp = client.post(
                "/alarms/config?flow=phw-to-mpi",
                data={"a1-alerting_gap_phw-to-mpi": "30"},
            )

        assert resp.status_code == 503
        assert b"Could not persist alarm configuration" in resp.data

    def test_deleting_rule_also_disables_alarm_enabled(self, client: FlaskClient, saves: dict[int, MagicMock]) -> None:
        resp = client.post("/alarms/config?flow=phw-to-mpi", data={"a1-delete_phw-to-mpi": "1"})
        assert resp.status_code == 200
        saved_rule = saves[1].call_args[0][0]["rules"]["phw-to-mpi"]
        assert saved_rule["deleted"] is True
        assert saved_rule["alarm_enabled"] is False

    def test_display_name_sanitised_and_thresholds_clamped(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        dirty_name = "PHW\r\nInjected\t" + ("x" * 200)
        a2_rules = [
            {
                "id": "phw-to-mpi",
                "display_name": "PHW Volume",
                "workflow_id": "phw-to-mpi",
                "alarm_enabled": True,
                "day_threshold_minutes": 60,
                "evening_threshold_minutes": 120,
                "weekend_threshold_minutes": 240,
                "alerting_gap_minutes": 60,
                "email_alerts_enabled": False,
                "email_ooh_enabled": False,
            }
        ]
        with (
            patch("dashboard.routes.alarm_config.get_alarm2_config_page_data", return_value=a2_rules),
            patch("dashboard.routes.alarm_config.load_alarm2_config", side_effect=lambda: _stored(a2_rules)),
        ):
            resp = client.post(
                "/alarms/config?flow=phw-to-mpi",
                data={
                    "a1-display_name_phw-to-mpi": dirty_name,
                    "a1-day_threshold_phw-to-mpi": "999999",
                    "a1-alerting_gap_phw-to-mpi": "999999",
                    "a2-alerting_gap_phw-to-mpi": "60",
                    "a2-day_threshold_phw-to-mpi": "0",
                },
            )
        assert resp.status_code == 200
        saved_a1 = saves[1].call_args[0][0]["rules"]["phw-to-mpi"]
        assert "\r" not in saved_a1["display_name"]
        assert "\n" not in saved_a1["display_name"]
        assert len(saved_a1["display_name"]) <= 120
        assert saved_a1["day_threshold_minutes"] == 43200
        assert saved_a1["alerting_gap_minutes"] == 10080

        saved_a2 = saves[2].call_args[0][0]["rules"]["phw-to-mpi"]
        assert saved_a2["day_threshold_minutes"] == 1

    def test_threshold_number_input_width_fits_four_and_five_digit_values(
        self, client: FlaskClient, saves: dict[int, MagicMock]
    ) -> None:
        resp = client.get("/alarms/config?flow=phw-to-mpi")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert ".cfg-num { width: 96px;" in html
        assert 'class="col-12 col-lg-7 col-xl-6"' in html
