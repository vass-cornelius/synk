"""Tests for the Synk desktop app layer (service + HTTP server). No network access."""
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from dotenv import dotenv_values  # noqa: E402

import service as svc  # noqa: E402
from connectors.base import Option  # noqa: E402
from connectors.jira import JiraConnector  # noqa: E402
from logic import SynkError, TimeTracker  # noqa: E402
from server import SynkServer  # noqa: E402


PROJECT = {
    "id": 1, "name": "Website", "active": True,
    "customer": {"id": 10, "name": "ACME"},
    "tasks": [
        {"id": 100, "name": "CH: Main | ZT/1", "billable": True, "active": True},
        {"id": 101, "name": "MK: Marketing", "billable": True, "active": True},
        {"id": 102, "name": "Internal", "billable": False, "active": True},
    ],
}


def make_tracker(**overrides):
    config = {
        "moco_session": MagicMock(), "moco_subdomain": "acme", "moco_user_id": 7,
        "default_task_name": "^CH: Main", "task_filter_regex": "^MK:", "connectors": [],
        "min_duration_minutes": 15, "max_duration_minutes": 180,
        "duration_rounding_increment": 0.25, "project_duration_rules": {},
    }
    config.update(overrides)
    return TimeTracker(config)


@pytest.fixture
def service(tmp_path):
    s = svc.SynkService(env_path=tmp_path / ".env", state_dir=tmp_path / "state")
    s.tracker = make_tracker()
    s.config = s.tracker.config
    return s


def with_jira(service, summary="Summary"):
    """Connects a JIRA connector whose tickets all exist (check is mocked)."""
    jira = JiraConnector({"work": {"name": "work", "keys": ["PROJ"], "client": MagicMock()}})
    jira.check = MagicMock(side_effect=lambda field, value: Option(value=value.upper(), label=summary, group="work"))
    service.tracker.connectors = [jira]
    return jira


# --- input helpers -------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [("830", "08:30"), ("0830", "08:30"), ("8:30", "08:30"), ("17:05", "17:05")])
def test_normalize_start(raw, expected):
    assert svc.normalize_start(raw) == expected


@pytest.mark.parametrize("raw", ["", "abc", "2561", "25:00"])
def test_normalize_start_rejects(raw):
    with pytest.raises(svc.ApiError):
        svc.normalize_start(raw)


@pytest.mark.parametrize("raw,expected", [("17:30", "1730"), ("1730", "1730"), ("1,5", "1.5"), ("2h", "2")])
def test_normalize_end(raw, expected):
    assert svc.normalize_end(raw) == expected


def test_format_activity_parses_time_and_jira():
    out = svc.format_activity({
        "id": 5, "date": "2026-11-30", "hours": 0.5,
        "description": "PROJ-12 Fix login (0900-0930)",
        "project": {"id": 1, "name": "Website"}, "customer": {"name": "ACME"},
        "task": {"name": "CH: Main | ZT/1"}, "billable": True,
    })
    assert out["start"] == "09:00" and out["end"] == "09:30"
    assert out["description"] == "PROJ-12 Fix login"
    assert out["comment"] == "Fix login"
    assert out["links"] == [{"connector": "jira", "name": "JIRA", "values": {"jira_key": "PROJ-12"},
                             "label": "PROJ-12", "undo": "PROJ-12 worklog"}]
    assert out["task"] == "CH: Main"
    assert out["customer"] == "ACME"


# --- service -------------------------------------------------------------------

def test_day_payload_and_last_end(service):
    service.tracker.moco_session.get.return_value.json.return_value = [
        {"id": 2, "date": "2026-11-30", "hours": 1.0, "description": "B (1000-1100)", "project": {"name": "P"}},
        {"id": 1, "date": "2026-11-30", "hours": 0.25, "description": "A (0900-0915)", "project": {"name": "P"}},
    ]
    day = service.day(date(2026, 11, 30))
    assert [e["start"] for e in day["entries"]] == ["09:00", "10:00"]
    assert day["total_hours"] == 1.25
    assert day["last_end"] == "11:00"


def test_project_colors_are_stable_and_distinct(tmp_path):
    colors = svc.ProjectColors(svc.AppState(tmp_path / "s.json"))
    monday = [{"project_id": 1, "project": "A"}, {"project_id": 2, "project": "B"}, {"project_id": 1, "project": "A"}]
    colors.assign(monday)
    assert monday[0]["color"] == monday[2]["color"] != monday[1]["color"]

    # Another day, other order, after a restart: same projects keep their colors, a new one gets a free slot.
    reloaded = svc.ProjectColors(svc.AppState(tmp_path / "s.json"))
    tuesday = [{"project_id": 3, "project": "C"}, {"project_id": 2, "project": "B"}, {"project_id": 1, "project": "A"}]
    reloaded.assign(tuesday)
    assert tuesday[1]["color"] == monday[1]["color"] and tuesday[2]["color"] == monday[0]["color"]
    assert tuesday[0]["color"] not in (monday[0]["color"], monday[1]["color"])


def test_project_colors_spread_once_palette_is_full(tmp_path):
    colors = svc.ProjectColors(svc.AppState(tmp_path / "s.json"))
    entries = [{"project_id": i, "project": str(i)} for i in range(svc.ProjectColors.PALETTE_SIZE + 3)]
    colors.assign(entries)
    first = [e["color"] for e in entries[:svc.ProjectColors.PALETTE_SIZE]]
    assert sorted(first) == list(range(svc.ProjectColors.PALETTE_SIZE))
    extra = [e["color"] for e in entries[svc.ProjectColors.PALETTE_SIZE:]]
    assert len(set(extra)) == 3


def test_day_and_week_entries_carry_project_color(service):
    service.tracker.moco_session.get.return_value.json.return_value = [
        {"id": 1, "date": "2026-11-30", "hours": 1.0, "description": "A (0900-1000)", "project": {"id": 5, "name": "P"}},
    ]
    day_color = service.day(date(2026, 11, 30))["entries"][0]["color"]
    week = service.week(date(2026, 11, 30))
    assert week["days"][0]["entries"][0]["color"] == day_color


def _route(responses):
    """Mocked Moco session.get that answers per endpoint (the URL ends with the endpoint)."""
    def get(url, params=None):
        resp = MagicMock()
        endpoint = url.rsplit("/api/v1/", 1)[1]
        value = responses[endpoint]
        if isinstance(value, Exception):
            resp.raise_for_status.side_effect = value
        else:
            resp.json.return_value = value
        return resp
    return get


PLANNING = [
    {"project": {"id": 5, "name": "P", "customer_name": "ACME"}, "starts_on": "2026-11-30", "ends_on": "2026-12-02", "hours_per_day": 4},
    {"project": {"id": 6, "name": "Q", "customer_name": "Other"}, "starts_on": "2026-12-01", "ends_on": "2026-12-01", "hours_per_day": 2},
]
ACTIVITIES = [{"id": 1, "date": "2026-12-01", "hours": 1.5, "description": "A (0900-1030)", "project": {"id": 5, "name": "P"}}]


def test_day_includes_planned_hours_per_project(service):
    service.tracker.moco_session.get.side_effect = _route({"activities": ACTIVITIES, "planning_entries": PLANNING})
    day = service.day(date(2026, 12, 1))
    planned = {p["project_id"]: p for p in day["planned"]}
    assert planned[5]["hours"] == 4 and planned[6]["hours"] == 2
    assert planned[6]["project"] == "Q" and planned[6]["customer"] == "Other"
    assert planned[5]["color"] == day["entries"][0]["color"]  # same project, same color
    assert day["planned_total"] == 6 and day["total_hours"] == 1.5
    assert day["planning_error"] is None


def test_week_includes_planned_hours(service):
    service.tracker.moco_session.get.side_effect = _route({"activities": ACTIVITIES, "planning_entries": PLANNING})
    week = service.week(date(2026, 12, 1))
    planned = {p["project_id"]: p for p in week["planned"]}
    assert planned[5]["per_day"] == [4, 4, 4, 0, 0, 0, 0] and planned[5]["hours"] == 12
    assert [d["planned_hours"] for d in week["days"]][:3] == [4, 6, 4]
    assert week["planned_total"] == 14 and week["total_hours"] == 1.5


def test_planning_failure_keeps_booked_hours(service):
    import requests
    service.tracker.moco_session.get.side_effect = _route({
        "activities": ACTIVITIES, "planning_entries": requests.exceptions.HTTPError("403 Forbidden")})
    day = service.day(date(2026, 12, 1))
    assert day["total_hours"] == 1.5 and day["planned"] == [] and "403" in day["planning_error"]
    week = service.week(date(2026, 12, 1))
    assert week["planned_total"] == 0 and "403" in week["planning_error"]


def test_duration_applies_rounding_and_rules(service):
    service._project_by_id[1] = PROJECT
    with_jira(service)
    r = service.duration("900", "10:08", project_id=1, day=date(2026, 11, 30),
                         links={"jira": {"jira_key": "proj-1"}}, comment="Work")
    assert r == {"start": "09:00", "end": "10:15", "hours": 1.25, "description": "PROJ-1 Work (0900-1015)"}
    with pytest.raises(svc.ApiError, match="must not exceed"):
        service.duration("900", "4", project_id=1, day=date(2026, 11, 30))


def test_projects_payload_uses_original_sorting_and_defaults(service):
    service.tracker.get_project_choices = MagicMock(return_value=([PROJECT], PROJECT))
    service.tracker.get_last_activity = MagicMock(return_value=None)
    out = service.projects(date(2026, 11, 30))
    assert out["default_project_id"] == 1
    tasks = out["projects"][0]["tasks"]
    assert [t["name"] for t in tasks] == ["CH: Main", "(Internal)"]  # MK: filtered, non-billable last
    assert out["projects"][0]["default_task_id"] == 100


OTHER = {**PROJECT, "id": 2, "name": "Intranet"}


def test_projects_hide_unplanned_flags_projects_and_default(service):
    service.tracker.get_project_choices = MagicMock(return_value=([OTHER, PROJECT], OTHER))
    service.tracker.get_last_activity = MagicMock(return_value=None)
    service.tracker.get_week_planned_project_ids = MagicMock(return_value={1})
    out = service.projects(date(2026, 11, 30))
    assert [p["hidden"] for p in out["projects"]] == [False, False]  # setting off: nothing hidden
    assert out["default_project_id"] == 2

    service.config["hide_unplanned_projects"] = True
    out = service.projects(date(2026, 11, 30), refresh=True)
    assert {p["id"]: p["hidden"] for p in out["projects"]} == {2: True, 1: False}
    assert out["default_project_id"] is None and out["all_default_project_id"] == 2
    assert service._project(2, date(2026, 11, 30)) is OTHER  # hidden projects can still be booked


def test_projects_hide_unplanned_shows_all_when_planning_fails(service):
    service.config["hide_unplanned_projects"] = True
    service.tracker.get_project_choices = MagicMock(return_value=([OTHER, PROJECT], OTHER))
    service.tracker.get_last_activity = MagicMock(return_value=None)
    service.tracker.get_week_planned_project_ids = MagicMock(side_effect=SynkError("403"))
    out = service.projects(date(2026, 11, 30))
    assert not any(p["hidden"] for p in out["projects"])
    assert out["default_project_id"] == 2 and "403" in out["planning_error"]


def test_save_entry_builds_original_entry_data(service):
    service._project_by_id[1] = PROJECT
    service.tracker.save_entry = MagicMock(return_value={"notes": [], "warnings": []})
    result = service.save_entry({"date": "2026-11-30", "project_id": 1, "task_id": 100,
                                 "comment": "Daily", "start": "0900", "end": "0915"})
    assert result["saved"] and result["start"] == "09:00" and result["end"] == "09:15"
    day, entry = service.tracker.save_entry.call_args[0]
    assert day == date(2026, 11, 30)
    assert entry["selected_task"]["id"] == 100
    assert entry["duration_hours"] == 0.25
    assert entry["links"] == {}


def test_save_entry_reports_partial_jira_failure(service):
    service._project_by_id[1] = PROJECT
    with_jira(service)
    service.tracker.save_entry = MagicMock(return_value={"notes": [], "warnings": ["Could not add the worklog on PROJ-1: nope"]})
    result = service.save_entry({"date": "2026-11-30", "project_id": 1, "task_id": 100,
                                 "links": {"jira": {"jira_key": "proj-1"}}, "start": "0900", "end": "1000"})
    assert service.tracker.save_entry.call_args[0][1]["links"] == {"jira": {"jira_key": "PROJ-1"}}
    assert result["saved"] and result["warning"] == "Could not add the worklog on PROJ-1: nope"


def test_save_entry_unknown_jira(service):
    service._project_by_id[1] = PROJECT
    jira = with_jira(service)
    jira.check.side_effect = SynkError("JIRA ticket 'PROJ-9' not found.")
    service.tracker.save_entry = MagicMock()
    with pytest.raises(svc.ApiError, match="not found"):
        service.save_entry({"date": "2026-11-30", "project_id": 1, "task_id": 100,
                            "links": {"jira": {"jira_key": "PROJ-9"}}, "start": "0900", "end": "1000"})
    service.tracker.save_entry.assert_not_called()


def test_connector_check_and_options(service):
    jira = with_jira(service, summary="Fix login")
    assert service.connector_check("jira", "jira_key", "proj-1") == {"value": "PROJ-1", "label": "Fix login", "group": "work"}
    jira.check.side_effect = SynkError("JIRA ticket 'PROJ-9' not found.")
    with pytest.raises(svc.ApiError) as err:
        service.connector_check("jira", "jira_key", "PROJ-9")
    assert err.value.status == 404
    jira.options = MagicMock(return_value=[Option("PROJ-3", "Recent one", "work")])
    assert service.connector_options("jira", "jira_key")["options"][0]["value"] == "PROJ-3"
    with pytest.raises(svc.ApiError, match="no field"):
        service.connector_options("jira", "nope")
    with pytest.raises(svc.ApiError, match="isn't set up"):
        service.connector_check("vertec", "phase", "x")


def test_status_and_projects_list_connectors(service):
    with_jira(service)
    status = service.status()
    assert status["connectors"][0]["id"] == "jira" and status["connectors"][0]["summary"] == "1 JIRA"
    assert status["connectors"][0]["fields"][0]["name"] == "jira_key"


WRONG_TICKET = {"id": 55, "date": "2026-11-30", "hours": 1.0, "description": "PROJ-1 Fix login (0900-1000)",
                "project": {"id": 1, "name": "Website"}, "task": {"id": 100, "name": "CH: Main"}, "user": {"id": 7}}


def _edit_service(service, activity):
    service._project_by_id[1] = PROJECT
    service.tracker.get_activity = MagicMock(return_value=dict(activity))
    service.tracker.update_entry = MagicMock(return_value={"notes": [], "warnings": []})
    return service


def test_update_entry_changes_wrong_jira_ticket(service):
    _edit_service(service, WRONG_TICKET)
    with_jira(service)
    result = service.update_entry({"id": 55, "project_id": 1, "task_id": 100, "links": {"jira": {"jira_key": "proj-2"}},
                                   "comment": "Fix login", "start": "09:00", "end": "10:00"})
    day, activity_id, entry, previous = service.tracker.update_entry.call_args[0]
    assert (day, activity_id) == (date(2026, 11, 30), 55)
    assert entry["links"] == {"jira": {"jira_key": "PROJ-2"}}
    assert previous == {"links": {"jira": {"jira_key": "PROJ-1"}}, "start_time": "09:00", "end_time": "10:00",
                        "hours": 1.0, "comment": "Fix login"}
    assert result["saved"] and result["warning"] is None


def test_update_entry_removes_wrong_jira_ticket(service):
    _edit_service(service, WRONG_TICKET)
    with_jira(service)
    service.update_entry({"id": 55, "project_id": 1, "task_id": 100, "links": {"jira": {"jira_key": ""}},
                          "comment": "Fix login", "start": "09:00", "end": "10:00"})
    _day, _id, entry, previous = service.tracker.update_entry.call_args[0]
    assert entry["links"] == {}
    assert previous["links"] == {"jira": {"jira_key": "PROJ-1"}}


def test_update_entry_uses_the_entry_date_not_the_payload(service):
    _edit_service(service, WRONG_TICKET)
    service.update_entry({"id": 55, "date": "2026-12-01", "project_id": 1, "task_id": 100,
                          "start": "09:00", "end": "10:00"})
    assert service.tracker.update_entry.call_args[0][0] == date(2026, 11, 30)


@pytest.mark.parametrize("changes,status", [
    ({"billed": True}, 409), ({"locked": True}, 409), ({"timer_started_at": "2026-11-30T09:00:00Z"}, 409),
    ({"user": {"id": 99}}, 403),
])
def test_update_and_delete_refuse_locked_or_foreign_entries(service, changes, status):
    _edit_service(service, {**WRONG_TICKET, **changes})
    service.tracker.delete_entry = MagicMock()
    for call in (service.update_entry, service.delete_entry):
        with pytest.raises(svc.ApiError) as err:
            call({"id": 55, "project_id": 1, "task_id": 100, "start": "09:00", "end": "10:00"})
        assert err.value.status == status
    service.tracker.update_entry.assert_not_called()
    service.tracker.delete_entry.assert_not_called()


def test_delete_entry_passes_previous_jira_ticket(service):
    _edit_service(service, WRONG_TICKET)
    service.tracker.delete_entry = MagicMock(return_value={"notes": ["JIRA worklog on PROJ-1 removed"], "warnings": []})
    result = service.delete_entry({"id": 55})
    assert service.tracker.delete_entry.call_args[0] == (date(2026, 11, 30), 55,
        {"links": {"jira": {"jira_key": "PROJ-1"}}, "start_time": "09:00", "end_time": "10:00",
         "hours": 1.0, "comment": "Fix login"})
    assert result == {"deleted": True, "notes": ["JIRA worklog on PROJ-1 removed"], "warning": None}


def test_format_activity_marks_locked_entries():
    assert svc.format_activity(WRONG_TICKET)["locked"] is None
    assert svc.format_activity({**WRONG_TICKET, "billed": True})["locked"] == "Already billed in Moco."
    assert svc.format_activity(WRONG_TICKET)["task_id"] == 100


def test_not_connected_errors(tmp_path):
    s = svc.SynkService(env_path=tmp_path / ".env", state_dir=tmp_path)
    s.connect()
    assert s.status()["connected"] is False
    assert "Settings" in s.status()["error"]
    with pytest.raises(svc.ApiError):
        s.day(date.today())


# --- .env editing ----------------------------------------------------------------

ENV_SAMPLE = """# -- Moco --
MOCO_SUBDOMAIN="acme"
MOCO_API_KEY="secret-key"
# old: MOCO_API_KEY="ancient"
JIRA_INSTANCES="work"
JIRA_WORK_SERVER="https://acme.atlassian.net"
JIRA_WORK_USER_EMAIL="me@acme.test"
JIRA_WORK_API_TOKEN="jira-secret"
JIRA_WORK_PROJECT_KEYS="PROJ"
DEBUG_BUDGET="1"
"""


def test_get_settings_masks_secrets(service):
    service.env_path.write_text(ENV_SAMPLE)
    s = service.get_settings()
    assert s["moco_api_key_set"] is True
    assert "secret-key" not in json.dumps(s) and "jira-secret" not in json.dumps(s)
    jira = next(c for c in s["connectors"] if c["id"] == "jira")
    assert jira["value"] == [{"name": "work", "keys": "PROJ", "server": "https://acme.atlassian.net",
                              "email": "me@acme.test", "token_set": True}]
    assert jira["form"]["repeatable"] is True
    assert [f["name"] for f in jira["form"]["fields"]] == ["keys", "server", "email", "token"]


def test_save_settings_keeps_secrets_comments_and_unknown_keys(service, monkeypatch):
    service.env_path.write_text(ENV_SAMPLE)
    monkeypatch.setattr(service, "connect", lambda: {"connected": True})
    rules = '{"ACME / Website": {"max": 60}}'
    service.save_settings({
        "moco_subdomain": "acme2", "moco_api_key": "",
        "connectors": {"jira": [{"name": "work", "server": "https://acme.atlassian.net", "email": "me@acme.test",
                                 "token": "", "keys": "proj,ops"}]},
        "default_task_name": r"^CH:\s*Main", "task_filter_regex": "", "min_duration_minutes": "15",
        "max_duration_minutes": "", "duration_rounding_increment": "0,25", "project_duration_rules": rules,
        "hide_unplanned_projects": True, "warn_over_plan": False,
    })
    text = service.env_path.read_text()
    assert '# old: MOCO_API_KEY="ancient"' in text
    assert 'DEBUG_BUDGET="1"' in text
    values = dotenv_values(service.env_path)
    assert values["MOCO_SUBDOMAIN"] == "acme2"
    assert values["MOCO_API_KEY"] == "secret-key"
    assert values["JIRA_WORK_API_TOKEN"] == "jira-secret"
    assert values["JIRA_WORK_PROJECT_KEYS"] == "PROJ,OPS"
    assert values["DEFAULT_TASK_NAME"] == r"^CH:\s*Main"
    assert values["DURATION_ROUNDING_INCREMENT"] == "0.25"
    assert json.loads(values["PROJECT_DURATION_RULES"]) == json.loads(rules)
    assert values["HIDE_UNPLANNED_PROJECTS"] == "true"
    assert service.get_settings()["hide_unplanned_projects"] is True
    assert values["WARN_OVER_PLAN"] == "false"
    assert service.get_settings()["warn_over_plan"] is False
    assert (service.state_dir / "env.backup").read_text() == ENV_SAMPLE
    assert oct(os.stat(service.env_path).st_mode & 0o777) == "0o600"


def test_planning_settings_default_to_on(service):
    service.env_path.write_text('MOCO_SUBDOMAIN="acme"\n')
    settings = service.get_settings()
    assert settings["hide_unplanned_projects"] is True and settings["warn_over_plan"] is True
    service.config["warn_over_plan"] = True
    assert service.status()["warn_over_plan"] is True


@pytest.mark.parametrize("patch,message", [
    ({"moco_subdomain": ""}, "subdomain"),
    ({"default_task_name": "(["}, "valid regex"),
    ({"min_duration_minutes": "abc"}, "whole number"),
    ({"project_duration_rules": "[1]"}, "JSON object"),
    ({"connectors": {"jira": [{"name": "new", "server": "https://x", "email": "a@b", "token": "", "keys": "X"}]}},
     "JIRA 'new': API token is required"),
    ({"connectors": {"jira": [{"name": "w", "server": "", "email": "a@b", "token": "t", "keys": "X"}]}},
     "JIRA 'w': Server URL is required"),
    ({"connectors": {"jira": [{"name": "!!", "server": "https://x", "email": "a@b", "token": "t", "keys": "X"}]}},
     "needs a short name"),
    ({"connectors": {"jira": [{"name": "a", "server": "https://x", "email": "a@b", "token": "t", "keys": "X"},
                              {"name": "A", "server": "https://x", "email": "a@b", "token": "t", "keys": "X"}]}},
     "Duplicate JIRA instance name"),
])
def test_save_settings_validation(service, patch, message):
    service.env_path.write_text(ENV_SAMPLE)
    data = {"moco_subdomain": "acme", "moco_api_key": "", "connectors": {"jira": []}}
    data.update(patch)
    with pytest.raises(svc.ApiError, match=message):
        service.save_settings(data)



def _settings(service, connectors_sent):
    """Saves settings as the form would, with only the connector panels in connectors_sent."""
    data = {"moco_subdomain": "acme", "moco_api_key": ""}
    if connectors_sent is not None:
        data["connectors"] = connectors_sent
    service.save_settings(data)
    return dotenv_values(service.env_path)


WORK = {"name": "work", "server": "https://acme.atlassian.net", "email": "me@acme.test", "token": "", "keys": "PROJ"}


def test_settings_list_which_connectors_are_set_up(service):
    service.env_path.write_text(ENV_SAMPLE)
    assert next(c for c in service.get_settings()["connectors"] if c["id"] == "jira")["configured"] is True
    service.env_path.write_text('MOCO_SUBDOMAIN="acme"\nMOCO_API_KEY="k"\n')
    assert next(c for c in service.get_settings()["connectors"] if c["id"] == "jira")["configured"] is False


def test_removing_a_connector_deletes_its_settings_and_tokens(service, monkeypatch):
    service.env_path.write_text(ENV_SAMPLE)
    monkeypatch.setattr(service, "connect", lambda: {"connected": True})
    values = _settings(service, {})
    assert not [k for k in values if k.startswith("JIRA_")]
    assert values["MOCO_API_KEY"] == "secret-key" and values["DEBUG_BUDGET"] == "1"
    assert "jira-secret" not in service.env_path.read_text()


def test_keeping_a_connector_keeps_its_token_and_drops_removed_instances(service, monkeypatch):
    service.env_path.write_text(ENV_SAMPLE.replace('JIRA_INSTANCES="work"', 'JIRA_INSTANCES="work,old"')
                                + 'JIRA_OLD_SERVER="https://old"\nJIRA_OLD_USER_EMAIL="a@b"\n'
                                'JIRA_OLD_API_TOKEN="old-secret"\nJIRA_OLD_PROJECT_KEYS="OLD"\n')
    monkeypatch.setattr(service, "connect", lambda: {"connected": True})
    values = _settings(service, {"jira": [WORK]})
    assert values["JIRA_INSTANCES"] == "work" and values["JIRA_WORK_API_TOKEN"] == "jira-secret"
    assert not [k for k in values if k.startswith("JIRA_OLD_")]


def test_settings_without_connectors_leave_them_alone(service, monkeypatch):
    service.env_path.write_text(ENV_SAMPLE)
    monkeypatch.setattr(service, "connect", lambda: {"connected": True})
    values = _settings(service, None)
    assert values["JIRA_WORK_API_TOKEN"] == "jira-secret" and values["JIRA_INSTANCES"] == "work"


def test_a_single_connector_left_empty_is_removed(service, monkeypatch):
    from connectors.base import Connector, SettingField, SettingsForm

    class Single(Connector):
        id, name = "single", "Single"

        @classmethod
        def settings_form(cls):
            return SettingsForm(fields=[SettingField("url", "Server URL"), SettingField("token", "Token", kind="secret")])

    monkeypatch.setattr(svc.connectors, "CONNECTORS", [*svc.connectors.CONNECTORS, Single])
    monkeypatch.setattr(service, "connect", lambda: {"connected": True})
    service.env_path.write_text(ENV_SAMPLE + 'SINGLE_URL="https://s"\nSINGLE_TOKEN="s-secret"\n')
    assert next(c for c in service.get_settings()["connectors"] if c["id"] == "single")["configured"] is True
    values = _settings(service, {"jira": [WORK], "single": {"url": "", "token": ""}})
    assert "SINGLE_URL" not in values and "SINGLE_TOKEN" not in values
    assert values["JIRA_WORK_API_TOKEN"] == "jira-secret"


def test_write_env_updates_removes_keys(tmp_path):
    path = tmp_path / ".env"
    path.write_text('# keep me\nA="1"\nB="2"\nC="3"\n')
    svc.write_env_updates(path, {"A": "x"}, remove=["B", "A", "MISSING"])
    assert path.read_text() == '# keep me\nA="x"\nC="3"\n'


# --- reminder ------------------------------------------------------------------

def test_reminder_notifies_once_per_threshold(service, tmp_path):
    notify = MagicMock()
    reminder = svc.Reminder(service, svc.AppState(tmp_path / "s.json"), notify=notify)
    service.tracker.get_last_activity = MagicMock(return_value={"description": "x (0900-1000)"})
    assert reminder.check(datetime(2026, 11, 30, 10, 10))["state"] == "ok"
    assert reminder.check(datetime(2026, 11, 30, 10, 20))["state"] == "overdue"
    reminder.check(datetime(2026, 11, 30, 10, 25))
    assert notify.call_count == 1
    reminder.check(datetime(2026, 11, 30, 10, 36))
    assert notify.call_count == 2
    reminder.update({"enabled": False})
    reminder.check(datetime(2026, 11, 30, 11, 0))
    assert notify.call_count == 2


def test_reminder_validates_threshold(service, tmp_path):
    reminder = svc.Reminder(service, svc.AppState(tmp_path / "s.json"))
    with pytest.raises(svc.ApiError):
        reminder.update({"threshold_minutes": 1})


# --- HTTP server ---------------------------------------------------------------

@pytest.fixture
def server(service, tmp_path):
    srv = SynkServer(service, svc.Reminder(service, svc.AppState(tmp_path / "s.json")), token="t0k")
    srv.start()
    yield srv
    srv.stop()


def _call(srv, path, token="t0k", body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{srv.port}{path}",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Synk-Token": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_server_requires_token(server):
    assert _call(server, "/api/status", token="wrong")[0] == 403
    status, body = _call(server, "/api/status")
    assert status == 200 and json.loads(body)["connected"] is True


def test_server_serves_static_and_blocks_traversal(server):
    status, body = _call(server, "/")
    assert status == 200 and b"<title>Synk</title>" in body
    assert _call(server, "/../service.py")[0] == 404
    assert _call(server, "/%2e%2e/service.py")[0] == 404


def test_server_maps_api_errors(server):
    status, body = _call(server, "/api/duration", body={"start": "nope", "end": "1"})
    assert status == 400 and "Start time" in json.loads(body)["error"]


def test_server_focus_calls_callback(server):
    called = []
    server.on_focus = lambda: called.append(True)
    assert _call(server, "/api/focus", body={})[0] == 200
    assert called == [True]


def test_server_routes_update_and_delete(server):
    _edit_service(server.service, WRONG_TICKET)
    server.service.tracker.delete_entry = MagicMock(return_value={"notes": [], "warnings": ["oops"]})
    status, body = _call(server, "/api/entries/update", body={"id": 55, "project_id": 1, "task_id": 100,
                                                               "start": "0900", "end": "1000"})
    assert status == 200 and json.loads(body)["saved"] is True
    status, body = _call(server, "/api/entries/delete", body={"id": 55})
    assert status == 200 and json.loads(body)["warning"] == "oops"
    server.service.tracker.get_activity.return_value = {**WRONG_TICKET, "billed": True}
    assert _call(server, "/api/entries/delete", body={"id": 55})[0] == 409
