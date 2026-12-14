import pytest
from unittest.mock import MagicMock, patch
from datetime import date

from logic import TimeTracker, parse_and_validate_time_input, SynkError

@pytest.fixture
def mock_config():
    """Provides a mock configuration dictionary for tests."""
    return {
        "moco_session": MagicMock(),
        "moco_subdomain": "test-domain",
        "moco_user_id": 123,
        "default_task_name": "^CH: Main",
        "task_filter_regex": "^MK:",
        "connectors": [],
        "min_duration_minutes": None,
        "max_duration_minutes": None,
        "project_duration_rules": {}
    }

@pytest.fixture
def tracker(mock_config):
    """Provides a TimeTracker instance with a mock config."""
    return TimeTracker(mock_config)


def test_get_task_choices_filtering_and_sorting(tracker):
    """
    Tests that tasks are correctly filtered and sorted.
    - Filters out tasks matching `task_filter_regex`.
    - Sorts billable tasks before non-billable ones.
    - Sorts tasks alphabetically within billable/non-billable groups.
    - Correctly identifies the default task.
    """
    mock_project_data = {
        "tasks": [
            {"name": "ZZ: Last Task", "billable": True},
            {"name": "MK: Marketing Task", "billable": True}, # Should be filtered out
            {"name": "CH: Main", "billable": True},
            {"name": "AA: First Task", "billable": True},
            {"name": "NB: Non-billable", "billable": False},
        ]
    }

    tasks, default_task = tracker.get_task_choices(mock_project_data)

    # Check filtering
    assert len(tasks) == 4
    assert not any("MK:" in t['name'] for t in tasks)

    # Check sorting and display name creation
    assert tasks[0]['display_name'] == "AA: First Task"
    assert tasks[1]['display_name'] == "CH: Main"
    assert tasks[2]['display_name'] == "ZZ: Last Task"
    assert tasks[3]['display_name'] == " (NB: Non-billable)" # Non-billable sorted last

    # Check default task identification
    assert default_task is not None
    assert default_task['name'] == "CH: Main"


@pytest.mark.parametrize("time_input, expected_output", [
    ("800", "08:00"),
    ("1730", "17:30"),
    ("0915", "09:15"),
    ("915", "09:15"),
    ("2400", None), # Invalid hour
    ("1260", None), # Invalid minute
    ("8", None),    # Too short
    ("12345", None),# Too long
    ("abcd", None), # Not a digit
])
def test_parse_and_validate_time_input(time_input, expected_output):
    """Tests the time parsing and validation utility function."""
    assert parse_and_validate_time_input(time_input) == expected_output


@pytest.mark.parametrize("date_input, expected", [
    ("", date(2026, 12, 1)),             # empty -> today
    ("  ", date(2026, 12, 1)),
    ("-1", date(2026, 11, 30)),          # yesterday
    ("-2", date(2026, 11, 29)),
    ("-7", date(2026, 11, 24)),          # max days back
    (" -3 ", date(2026, 11, 28)),
    ("2026-10-05", date(2026, 10, 5)),   # ISO date still works
    ("-0", None),
    ("-8", None),                        # beyond the limit
    ("1", None),
    ("-", None),
    ("--1", None),
    ("2026-13-01", None),
    ("yesterday", None),
])
def test_parse_work_date_input(date_input, expected):
    from logic import parse_work_date_input
    assert parse_work_date_input(date_input, today=date(2026, 12, 1)) == expected


def test_calculate_duration_from_end_time(tracker):
    """Tests duration calculation when an end time is provided."""
    end_time, duration = tracker.calculate_duration("09:00", "1030")
    assert end_time == "10:30"
    assert duration == 1.5

def test_calculate_duration_from_float(tracker):
    """Tests duration calculation when a float duration is provided."""
    end_time, duration = tracker.calculate_duration("10:00", "0.75")
    assert end_time == "10:45"
    assert duration == 0.75

def test_calculate_duration_invalid_end_time(tracker):
    """Tests that an error is raised for an end time before the start time."""
    with pytest.raises(ValueError, match="End time must be after start time."):
        tracker.calculate_duration("10:00", "0900")

def test_calculate_duration_invalid_input(tracker):
    """Tests that an error is raised for invalid duration input."""
    with pytest.raises(ValueError, match="Invalid format"):
        tracker.calculate_duration("10:00", "abc")

def test_calculate_duration_min_limit(tracker):
    """Tests that duration below the minimum raises an error."""
    tracker.config["min_duration_minutes"] = 15
    with pytest.raises(ValueError, match="Duration must be at least 15 minutes."):
        # 0.2 hours = 12 minutes
        tracker.calculate_duration("10:00", "0.2")

def test_calculate_duration_max_limit(tracker):
    """Tests that duration above the maximum raises an error."""
    tracker.config["max_duration_minutes"] = 60
    with pytest.raises(ValueError, match=r"Duration must not exceed 60 minutes \(1.0 hours\)\."):
        tracker.calculate_duration("10:00", "1.5") # 90 minutes

def test_calculate_duration_project_override(tracker):
    """Tests that project-specific rules override global rules."""
    tracker.config["min_duration_minutes"] = 15
    tracker.config["project_duration_rules"] = {
        "Test Customer / Test Project": {"min": 30}
    }
    project = {
        "name": "Test Project",
        "customer": {"name": "Test Customer"}
    }
    
    # This is ~20 minutes, which is > global min (15) but < project min (30)
    with pytest.raises(ValueError, match="Duration must be at least 30 minutes."):
        tracker.calculate_duration("09:00", "0.3333", project=project)

    # This should pass as it's over 30 mins (~36 mins)
    end_time, duration = tracker.calculate_duration("09:00", "0.6", project=project)
    assert duration == 0.6

def test_calculate_duration_within_limits(tracker):
    """Tests that a valid duration passes without raising an error."""
    tracker.config["min_duration_minutes"] = 10
    tracker.config["max_duration_minutes"] = 120
    end_time, duration = tracker.calculate_duration("10:00", "1.0")
    assert duration == 1.0

@pytest.mark.parametrize("start_time, end_input, rounding, expected_duration, expected_end_time", [
    # Round up (12 mins -> 15 mins)
    ("09:00", "0912", 0.25, 0.25, "09:15"),
    # Round down to 0, then force up to smallest increment (7 mins -> 15 mins)
    ("09:00", "0907", 0.25, 0.25, "09:15"),
    # Round up from float (0.2h -> 0.25h)
    ("10:00", "0.2", 0.25, 0.25, "10:15"),
    # No rounding configured
    ("09:00", "0912", None, 0.2, "09:12"),
    # Exact match, no change
    ("11:00", "1115", 0.25, 0.25, "11:15"),
    # Rounding to 30 mins (0.5h) - 20 mins -> 30 mins
    ("13:00", "1320", 0.5, 0.5, "13:30"),
    # Rounding to 30 mins (0.5h) - 35 mins -> 30 mins
    ("13:00", "1335", 0.5, 0.5, "13:30"),
])
def test_calculate_duration_rounding(tracker, start_time, end_input, rounding, expected_duration, expected_end_time):
    """Tests duration calculation with various rounding scenarios."""
    tracker.config["duration_rounding_increment"] = rounding
    end_time, duration = tracker.calculate_duration(start_time, end_input)
    assert duration == pytest.approx(expected_duration)
    assert end_time == expected_end_time

@patch('logic.moco_get')
def test_get_last_activity_returns_none_when_no_activities(mock_moco_get, tracker):
    """Tests that get_last_activity handles cases with no entries."""
    mock_moco_get.return_value = []
    result = tracker.get_last_activity(date(2023, 1, 1))
    assert result is None
    mock_moco_get.assert_called_once()

# --- Planning (planned vs booked hours) ---

from logic import planned_hours_by_day, booked_hours_by_project, format_hours
import track_time


def _plan(pid, starts, ends, hours, **extra):
    return {"project": {"id": pid, "name": f"P{pid}"} if pid else None,
            "starts_on": starts, "ends_on": ends, "hours_per_day": hours, **extra}


def test_planned_hours_spread_over_weekdays_and_clipped():
    entries = [
        _plan(1, "2026-11-27", "2026-12-01", 4),   # Fri..Tue: weekend skipped
        _plan(1, "2026-11-30", "2026-11-30", 2),   # adds up with the entry above
        _plan(2, "2026-11-28", "2026-11-28", 3),   # Saturday only: counts on Saturday
        _plan(None, "2026-11-30", "2026-11-30", 8, deal={"id": 9}),  # deal: skipped
        {"project": {"id": 3}},                    # malformed: skipped
    ]
    out = planned_hours_by_day(entries, date(2026, 11, 28), date(2026, 12, 1))
    assert out == {
        date(2026, 11, 28): {2: 3.0},
        date(2026, 11, 30): {1: 6.0},
        date(2026, 12, 1): {1: 4.0},
    }


def test_booked_hours_by_project_and_format_hours():
    acts = [{"project": {"id": 1}, "hours": 1.5}, {"project": {"id": 1}, "hours": 0.25}, {"project": {}, "hours": 3}]
    assert booked_hours_by_project(acts) == {1: 1.75}
    assert format_hours(1.75) == "1:45" and format_hours(0) == "0:00" and format_hours(10.5) == "10:30"


def test_get_planning_entries_reads_all_pages(tracker):
    pages = [[_plan(1, "2026-12-01", "2026-12-01", 1)] * 100, [_plan(2, "2026-12-01", "2026-12-01", 1)]]
    with patch("logic.moco_get", side_effect=pages) as moco_get:
        entries = tracker.get_planning_entries(date(2026, 12, 1), date(2026, 12, 7))
    assert len(entries) == 101
    first, second = (c.kwargs["params"] for c in moco_get.call_args_list)
    assert first == {"user_id": 123, "period": "2026-12-01:2026-12-07", "page": 1}
    assert second["page"] == 2


def test_get_day_hours_by_project(tracker):
    with patch("logic.moco_get", return_value=[_plan(1, "2026-12-01", "2026-12-01", 4), _plan(2, "2026-12-01", "2026-12-01", 2)]):
        hours = tracker.get_day_hours_by_project(date(2026, 12, 1), [{"project": {"id": 1}, "hours": 1.5},
                                                                     {"project": {"id": 3}, "hours": 1}])
    assert hours == {1: {"planned": 4.0, "booked": 1.5}, 2: {"planned": 2.0, "booked": 0},
                     3: {"planned": 0, "booked": 1}}


def test_project_hours_note():
    assert track_time.project_hours_note(None, "today") == ""
    assert track_time.project_hours_note({"planned": 0, "booked": 0}, "today") == ""
    note = track_time.project_hours_note({"planned": 4, "booked": 1.5}, "today")
    assert "planned today: 4:00 / booked today: 1:30" in note


# --- Hiding projects that aren't planned this week ---

from logic import split_planned_projects


def test_split_planned_projects_keeps_order_and_drops_hidden_default():
    a, b, c = {"id": 1}, {"id": 2}, {"id": 3}
    assert split_planned_projects([a, b, c], a, {1, 3}) == ([a, c], a)
    assert split_planned_projects([b, a, c], b, {1, 3}) == ([a, c], None)
    # Nothing planned this week: keep everything instead of an empty list.
    assert split_planned_projects([a, b], a, set()) == ([a, b], a)
    assert split_planned_projects([a, b], a, {99}) == ([a, b], a)


def test_get_week_planned_project_ids_uses_monday_to_sunday(tracker):
    with patch("logic.moco_get", return_value=[_plan(1, "2026-12-01", "2026-12-01", 4),
                                                _plan(2, "2026-12-03", "2026-12-04", 2)]) as moco_get:
        ids = tracker.get_week_planned_project_ids(date(2026, 12, 3))
    assert ids == {1, 2}
    assert moco_get.call_args.kwargs["params"]["period"] == "2026-11-30:2026-12-06"


def test_ask_for_project_offers_show_all():
    a = {"id": 1, "name": "A", "customer": {"name": "X"}}
    b = {"id": 2, "name": "B", "customer": {"name": "X"}}
    console = MagicMock()
    # 'a' switches to the full list; "2" then picks the second project of that list.
    with patch.object(track_time.Prompt, "ask", side_effect=["a", "2"]):
        chosen = track_time.ask_for_project(console, [a], None, all_projects=[a, b], all_default=None)
    assert chosen is b
    printed = " ".join(str(c.args[0]) for c in console.print.call_args_list if c.args)
    assert "Show all projects (1 not planned this week)" in printed
    # Without hidden projects, 'a' is not a valid answer and no show-all line is printed.
    console = MagicMock()
    with patch.object(track_time.Prompt, "ask", side_effect=["a", "1"]):
        assert track_time.ask_for_project(console, [a, b], None, all_projects=[a, b]) is a
    assert not any("Show all" in str(c.args[0]) for c in console.print.call_args_list if c.args)


def test_env_flag(monkeypatch):
    for value, expected in [("true", True), ("Yes", True), ("1", True), ("false", False), ("", False)]:
        monkeypatch.setenv("SYNK_TEST_FLAG", value)
        assert track_time.env_flag("SYNK_TEST_FLAG") is expected


# --- Hint when booking more than planned ---

from logic import over_plan_hours


def test_over_plan_hours():
    assert over_plan_hours(4, 3, 1.5) == 0.5
    assert over_plan_hours(4, 3, 1) == 0          # exactly the plan
    assert over_plan_hours(4, 0, 2) == 0          # within the plan
    assert over_plan_hours(0, 5, 1) == 0          # nothing planned: never warn
    assert over_plan_hours(None, 5, 1) == 0


def test_over_plan_note():
    project = {"id": 1, "name": "Website"}
    note = track_time.over_plan_note(project, 1.5, {1: {"planned": 4, "booked": 3}}, "today")
    assert "This brings Website to 4:30 today, 0:30 more than the 4:00 planned." in note
    assert track_time.over_plan_note(project, 1, {1: {"planned": 4, "booked": 3}}, "today") == ""
    assert track_time.over_plan_note(project, 8, {}, "today") == ""


def test_planning_flags_default_to_on(monkeypatch):
    monkeypatch.delenv("SYNK_TEST_FLAG", raising=False)
    assert track_time.env_flag("SYNK_TEST_FLAG", default=True) is True
    monkeypatch.setenv("SYNK_TEST_FLAG", "false")
    assert track_time.env_flag("SYNK_TEST_FLAG", default=True) is False
    assert track_time.parse_flag("", default=True) is True and track_time.parse_flag("off", default=True) is False


# --- Changing and deleting entries ---

from datetime import datetime, timezone  # noqa: E402

from connectors import read_links  # noqa: E402
from connectors.base import Booking, Connector, SyncResult  # noqa: E402
from connectors.jira import JiraConnector  # noqa: E402
from logic import describe_activity, previous_entry  # noqa: E402

import requests  # noqa: E402

WORK_DATE = date(2026, 11, 30)


def _started(hour, minute=0, utc=False):
    """A worklog 'started' value as JIRA returns it, for local hour:minute on WORK_DATE."""
    local = datetime(2026, 11, 30, hour, minute).astimezone()
    return (local.astimezone(timezone.utc) if utc else local).strftime("%Y-%m-%dT%H:%M:%S.000%z")


def _worklog(started, author="me-id", comment=""):
    w = MagicMock()
    w.raw = {"author": {"accountId": author}, "started": started, "comment": comment}
    return w


@pytest.fixture
def jira_tracker(mock_config):
    client = MagicMock()
    client.myself.return_value = {"accountId": "me-id"}
    client.worklogs.return_value = []
    jira = JiraConnector({"work": {"name": "work", "client": client, "keys": ["PROJ", "OPS"], "server": "https://w", "auth": None}})
    mock_config["connectors"] = [jira]
    return TimeTracker(mock_config), client


def _entry(jira_id=None, jira_client=None, start="09:00", end="10:30", hours=1.5, comment="Fix login"):
    return {"selected_project": {"id": 1}, "selected_task": {"id": 100},
            "links": {"jira": {"jira_key": jira_id}} if jira_id else {},
            "comment": comment, "start_time": start, "end_time": end, "duration_hours": hours}


def _previous(jira_id="PROJ-1", start="09:00", end="10:00"):
    """An entry as it was before a change, as read back from Moco (see logic.previous_entry)."""
    return {"links": {"jira": {"jira_key": jira_id}} if jira_id else {}, "start_time": start, "end_time": end,
            "hours": 1.0, "comment": "Fix login"}


def test_find_jira_worklog_matches_own_worklog_at_start_time(jira_tracker):
    tracker, client = jira_tracker
    mine = _worklog(_started(9, utc=True), comment="Fix (0900-1000)")  # JIRA may answer in another time zone
    client.worklogs.return_value = [
        _worklog(_started(9), author="colleague"),
        _worklog(_started(10)),
        mine,
    ]
    assert tracker.connector("jira").find_worklog("PROJ-1", WORK_DATE, "09:00", "10:00") is mine


def test_find_jira_worklog_uses_time_part_when_ambiguous(jira_tracker):
    tracker, client = jira_tracker
    right = _worklog(_started(9), comment="B (0900-0930)")
    client.worklogs.return_value = [_worklog(_started(9), comment="A (0900-1000)"), right]
    assert tracker.connector("jira").find_worklog("PROJ-1", WORK_DATE, "09:00", "09:30") is right
    assert tracker.connector("jira").find_worklog("PROJ-1", WORK_DATE, "09:00", "11:00") is None


def test_update_entry_same_ticket_updates_worklog(jira_tracker):
    tracker, client = jira_tracker
    worklog = _worklog(_started(9), comment="Fix (0900-1000)")
    client.worklogs.return_value = [worklog]
    result = tracker.update_entry(WORK_DATE, 55, _entry("PROJ-1", client),
                                  _previous())

    url = tracker.moco_session.put.call_args[0][0]
    assert url.endswith("/activities/55")
    assert tracker.moco_session.put.call_args[1]["json"] == {
        "date": "2026-11-30", "project_id": 1, "task_id": 100, "hours": 1.5,
        "description": "PROJ-1 Fix login (0900-1030)"}
    fields = worklog.update.call_args[1]["fields"]
    assert fields["timeSpentSeconds"] == 5400 and fields["comment"] == "Fix login (0900-1030)"
    assert fields["started"] == _started(9)
    client.add_worklog.assert_not_called()
    assert result == {"notes": ["JIRA worklog on PROJ-1 updated"], "warnings": []}


def test_update_entry_moves_worklog_to_new_ticket(jira_tracker):
    tracker, client = jira_tracker
    old = _worklog(_started(9), comment="(0900-1000)")
    client.worklogs.return_value = [old]
    result = tracker.update_entry(WORK_DATE, 55, _entry("OPS-2", client),
                                  _previous())
    old.delete.assert_called_once()
    client.add_worklog.assert_called_once()
    assert client.add_worklog.call_args[1]["timeSpentSeconds"] == 5400
    assert result["warnings"] == []


def test_update_entry_removing_ticket_deletes_worklog(jira_tracker):
    tracker, client = jira_tracker
    old = _worklog(_started(9))
    client.worklogs.return_value = [old]
    tracker.update_entry(WORK_DATE, 55, _entry(), _previous())
    old.delete.assert_called_once()
    client.add_worklog.assert_not_called()


def test_update_entry_never_adds_a_second_worklog_when_the_old_one_is_missing(jira_tracker):
    tracker, client = jira_tracker
    result = tracker.update_entry(WORK_DATE, 55, _entry("PROJ-1", client),
                                  _previous())
    tracker.moco_session.put.assert_called_once()
    client.add_worklog.assert_not_called()
    assert "Could not find your worklog on PROJ-1" in result["warnings"][0]


def test_update_entry_adds_worklog_when_ticket_is_new(jira_tracker):
    tracker, client = jira_tracker
    result = tracker.update_entry(WORK_DATE, 55, _entry("PROJ-1", client), _previous(None, end=None))
    client.worklogs.assert_not_called()
    client.add_worklog.assert_called_once()
    assert result == {"notes": ["JIRA worklog added on PROJ-1"], "warnings": []}


def test_update_entry_moco_failure_leaves_jira_alone(jira_tracker):
    tracker, client = jira_tracker
    error = requests.exceptions.HTTPError("422")
    error.response = MagicMock(text='{"message":"locked"}')
    tracker.moco_session.put.return_value.raise_for_status.side_effect = error
    with pytest.raises(SynkError, match="locked"):
        tracker.update_entry(WORK_DATE, 55, _entry("PROJ-1", client),
                             _previous())
    client.worklogs.assert_not_called()


def test_delete_entry_removes_moco_entry_and_worklog(jira_tracker):
    tracker, client = jira_tracker
    worklog = _worklog(_started(9))
    client.worklogs.return_value = [worklog]
    result = tracker.delete_entry(WORK_DATE, 55, _previous())
    assert tracker.moco_session.delete.call_args[0][0].endswith("/activities/55")
    worklog.delete.assert_called_once()
    assert result == {"notes": ["JIRA worklog on PROJ-1 removed"], "warnings": []}


def test_update_entry_moves_worklog_between_jira_instances(jira_tracker):
    """A wrong ticket in one JIRA instance, corrected to a ticket in another instance."""
    tracker, old_client = jira_tracker
    new_client = MagicMock()
    tracker.connector("jira").instances["other"] = {"name": "other", "client": new_client, "keys": ["SUP"]}
    old = _worklog(_started(9), comment="(0900-1000)")
    old_client.worklogs.return_value = [old]
    result = tracker.update_entry(WORK_DATE, 55, _entry("SUP-7", new_client),
                                  _previous())
    old_client.worklogs.assert_called_once_with("PROJ-1")
    old.delete.assert_called_once()
    old_client.add_worklog.assert_not_called()
    new_client.add_worklog.assert_called_once()
    assert result["notes"] == ["JIRA worklog on PROJ-1 removed", "JIRA worklog added on SUP-7"]


# --- connectors ------------------------------------------------------------------


def test_save_entry_writes_moco_then_adds_worklog(jira_tracker):
    tracker, client = jira_tracker
    result = tracker.save_entry(WORK_DATE, _entry("PROJ-1", start="09:00", end="10:30"))
    assert tracker.moco_session.post.call_args[1]["json"]["description"] == "PROJ-1 Fix login (0900-1030)"
    assert client.add_worklog.call_args[1]["issue"] == "PROJ-1"
    assert client.add_worklog.call_args[1]["comment"] == "Fix login (0900-1030)"
    assert result == {"notes": ["JIRA worklog added on PROJ-1"], "warnings": []}


def test_save_entry_turns_worklog_failure_into_warning(jira_tracker):
    from jira import JIRAError
    tracker, client = jira_tracker
    client.add_worklog.side_effect = JIRAError(text="nope")
    result = tracker.save_entry(WORK_DATE, _entry("PROJ-1"))
    tracker.moco_session.post.assert_called_once()
    assert result["notes"] == [] and "Could not add the worklog on PROJ-1: nope" in result["warnings"][0]


def test_a_failing_connector_never_breaks_the_others(jira_tracker):
    tracker, client = jira_tracker

    class Broken(Connector):
        id, name = "broken", "Broken"

        def create(self, booking, values):
            raise RuntimeError("boom")

    tracker.connectors.insert(0, Broken())
    entry = _entry("PROJ-1")
    entry["links"] = {"broken": {"x": "1"}, **entry["links"]}
    result = tracker.save_entry(WORK_DATE, entry)
    assert result["warnings"] == ["Broken: boom"]
    assert result["notes"] == ["JIRA worklog added on PROJ-1"]


def test_change_of_an_entry_linked_to_a_connector_that_isnt_set_up(tracker):
    result = tracker.delete_entry(WORK_DATE, 55, _previous("PROJ-1"))
    tracker.moco_session.delete.assert_called_once()
    assert result == {"notes": [], "warnings": ["JIRA isn't set up in Synk, so it wasn't changed; check it yourself."]}


def test_read_links_and_describe_activity():
    assert read_links("proj-12 Fix login") == ({"jira": {"jira_key": "PROJ-12"}}, "Fix login")
    assert read_links("Daily") == ({}, "Daily")
    described = describe_activity({"description": "PROJ-12 Fix login (0900-0930)"})
    assert described == {"start_time": "09:00", "end_time": "09:30", "description": "PROJ-12 Fix login",
                         "comment": "Fix login", "links": {"jira": {"jira_key": "PROJ-12"}}}
    assert previous_entry({"description": "Daily (0800-0815)", "hours": 0.25}) == {
        "start_time": "08:00", "end_time": "08:15", "hours": 0.25, "comment": "Daily", "links": {}}


def test_jira_connector_from_env_and_settings():
    env = {"JIRA_INSTANCES": "work, client", "JIRA_WORK_SERVER": "https://w", "JIRA_WORK_USER_EMAIL": "a@b",
           "JIRA_WORK_API_TOKEN": "t", "JIRA_WORK_PROJECT_KEYS": "proj, ops",
           "JIRA_CLIENT_SERVER": "https://c", "JIRA_CLIENT_USER_EMAIL": "a@b", "JIRA_CLIENT_API_TOKEN": "t",
           "JIRA_CLIENT_PROJECT_KEYS": "SUP"}
    jira = JiraConnector.from_env(env)
    assert jira.instances["work"]["keys"] == ["PROJ", "OPS"]
    assert jira.instance_for("sup-1")["name"] == "client" and jira.instance_for("X-1") is None
    assert jira.summary() == "2 JIRA" and jira.detail() == "JIRA: client, work"
    assert JiraConnector.from_env({}) is None
    with pytest.raises(SynkError, match="Missing configuration for JIRA instance 'work'"):
        JiraConnector.from_env({"JIRA_INSTANCES": "work"})


def test_jira_check_and_resolve(jira_tracker):
    tracker, _client = jira_tracker
    jira = tracker.connector("jira")
    with patch("connectors.jira.search_jira_issues", return_value=[{"key": "PROJ-1", "fields": {"summary": "Fix"}}]):
        assert jira.check("jira_key", "proj-1").label == "Fix"
        assert jira.resolve({"jira_key": " proj-1 "}) == {"jira_key": "PROJ-1"}
    assert jira.resolve({"jira_key": ""}) is None
    with patch("connectors.jira.search_jira_issues", return_value=[]):
        with pytest.raises(SynkError, match="not found"):
            jira.resolve({"jira_key": "PROJ-9"})
    with pytest.raises(SynkError, match="No JIRA instance configured for project key 'NOPE'"):
        jira.check("jira_key", "NOPE-1")


def test_question_steps_puts_unlisted_connectors_after_the_task():
    jira, other = MagicMock(id="jira"), MagicMock(id="vertec")
    order = ["project", "task", "jira", "comment", "time"]
    assert track_time.question_steps(order, [jira]) == order
    assert track_time.question_steps(order, [jira, other]) == ["project", "task", "vertec", "jira", "comment", "time"]
    assert track_time.question_steps(["time", "project"], [jira]) == ["time", "project", "jira"]


# --- connector settings ------------------------------------------------------------

from connectors.base import SettingField, SettingsForm  # noqa: E402


class _Single(Connector):
    """A connector with a single (not repeatable) settings form, as Vertec would have."""
    id, name = "single", "Single"

    @classmethod
    def settings_form(cls):
        return SettingsForm(fields=[SettingField("url", "Server URL", kind="url"),
                                    SettingField("token", "API token", kind="secret"),
                                    SettingField("team", "Team", required=False, uppercase=True)])


def test_single_settings_round_trip():
    updates = _Single.settings_updates({"url": "https://v", "token": "s3cret", "team": "zh"}, {})
    assert updates == {"SINGLE_URL": "https://v", "SINGLE_TOKEN": "s3cret", "SINGLE_TEAM": "ZH"}
    assert _Single.load_settings(updates) == {"url": "https://v", "token": "s3cret", "team": "ZH"}
    assert _Single.read_settings(updates) == {"url": "https://v", "token_set": True, "team": "ZH"}


def test_single_settings_keep_secret_and_allow_not_set_up():
    current = {"SINGLE_URL": "https://v", "SINGLE_TOKEN": "s3cret"}
    assert "SINGLE_TOKEN" not in _Single.settings_updates({"url": "https://w", "token": ""}, current)
    with pytest.raises(ValueError, match="Single: API token is required"):
        _Single.settings_updates({"url": "https://w", "token": ""}, {})
    # Left empty: not set up (the caller removes its keys), and load_settings says so.
    assert _Single.form_is_empty({"url": "", "token": "", "team": ""}) and not _Single.form_is_empty({"url": "x"})
    assert _Single.settings_updates({"url": "", "token": "", "team": ""}, {}) == {}
    assert _Single.load_settings({}) is None
    with pytest.raises(SynkError, match="Missing configuration for Single: API token"):
        _Single.load_settings({"SINGLE_URL": "https://v"})


def test_jira_settings_keep_their_env_names():
    updates = JiraConnector.settings_updates(
        [{"name": "work", "server": "https://w", "email": "a@b", "token": "t", "keys": "proj, ops"}], {})
    assert updates == {"JIRA_WORK_SERVER": "https://w", "JIRA_WORK_USER_EMAIL": "a@b", "JIRA_WORK_API_TOKEN": "t",
                       "JIRA_WORK_PROJECT_KEYS": "PROJ, OPS", "JIRA_INSTANCES": "work"}
    assert JiraConnector.from_env(updates).instances["work"]["keys"] == ["PROJ", "OPS"]


def test_settings_keys_and_is_configured():
    env = {"JIRA_INSTANCES": "work", "JIRA_WORK_SERVER": "s", "JIRA_WORK_API_TOKEN": "t", "OTHER": "x"}
    assert sorted(JiraConnector.settings_keys(env)) == ["JIRA_INSTANCES", "JIRA_WORK_API_TOKEN", "JIRA_WORK_SERVER"]
    assert JiraConnector.is_configured(env) and not JiraConnector.is_configured({"JIRA_INSTANCES": ""})
    assert _Single.is_configured({"SINGLE_TOKEN": "t"}) and not _Single.is_configured({"SINGLE_URL": ""})
