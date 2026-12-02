"""
Service layer for the Synk desktop app.

This module wraps the CLI modules (``logic.py`` and ``track_time.py``)
and exposes plain-dict results that the HTTP API hands to the web UI.
Business logic lives in those modules; this layer only imports and calls them.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from dotenv import dotenv_values  # noqa: E402

import track_time  # noqa: E402  (original CLI module, reused for config/client setup)
from logic import (  # noqa: E402  (original business logic, reused as-is)
    SynkError,
    TimeTracker,
    moco_get,
    parse_and_validate_time_input,
    planned_hours_by_day,
    split_planned_projects,
)

ENV_PATH = ROOT_DIR / ".env"
STATE_DIR = APP_DIR / ".state"
BUNDLE_ID = "local.synk.app"

TIME_PART_RE = re.compile(r"\((\d{4})-(\d{4})\)")
TIME_PART_TRAILING_RE = re.compile(r"\s*\(\d{4}-\d{4}\)$")
JIRA_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]+-\d+)\b")
CLOCK_RE = re.compile(r"^\d{1,2}:\d{2}$")


class ApiError(Exception):
    """An error that should be shown to the user, with an HTTP status."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class _NullConsole:
    """Stand-in for rich.Console so track_time.setup_clients can run headless."""

    def print(self, *args, **kwargs):
        pass

    def status(self, *args, **kwargs):
        return contextlib.nullcontext()


# --- INPUT HELPERS ---------------------------------------------------------

def parse_day(value: Optional[str]) -> date:
    if not value:
        return date.today()
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ApiError(f"Invalid date '{value}'. Use YYYY-MM-DD.")


def normalize_start(value: str) -> str:
    """Accepts 830, 0830, 8:30 or 08:30 and returns HH:MM."""
    raw = (value or "").strip()
    if CLOCK_RE.match(raw):
        raw = raw.replace(":", "")
    parsed = parse_and_validate_time_input(raw)
    if not parsed:
        raise ApiError("Start time: use (h)hmm or hh:mm, e.g. 830 or 17:30.")
    return parsed


def normalize_end(value: str) -> str:
    """Turns UI input into what TimeTracker.calculate_duration expects."""
    raw = (value or "").strip().lower()
    if not raw:
        raise ApiError("End: enter an end time (e.g. 1730) or hours (e.g. 1.5).")
    if CLOCK_RE.match(raw):
        return raw.replace(":", "")
    raw = raw.rstrip("h").strip().replace(",", ".")
    return raw


def build_description(jira_id: Optional[str], comment: Optional[str], start: str, end: str) -> str:
    """Mirrors the description format written by TimeTracker.save_entry."""
    time_part = f"({start.replace(':', '')}-{end.replace(':', '')})"
    return " ".join(p for p in [jira_id, comment, time_part] if p)


def format_activity(activity: Dict[str, Any]) -> Dict[str, Any]:
    description = activity.get("description") or ""
    start = end = None
    match = TIME_PART_RE.search(description)
    if match:
        s, e = match.groups()
        start, end = f"{s[:2]}:{s[2:]}", f"{e[:2]}:{e[2:]}"
    clean = TIME_PART_TRAILING_RE.sub("", description).strip()
    jira_match = JIRA_KEY_RE.match(clean)
    project = activity.get("project") or {}
    customer = activity.get("customer") or {}
    task = activity.get("task") or {}
    return {
        "id": activity.get("id"),
        "date": activity.get("date"),
        "start": start,
        "end": end,
        "hours": activity.get("hours") or 0,
        "project": project.get("name", "N/A"),
        "project_id": project.get("id"),
        "customer": customer.get("name"),
        "task": (task.get("name") or "N/A").split("|")[0].strip(),
        "task_id": task.get("id"),
        "description": clean,
        "jira_key": jira_match.group(1).upper() if jira_match else None,
        "billable": activity.get("billable", True),
        "locked": locked_reason(activity),
    }


def locked_reason(activity: Dict[str, Any]) -> Optional[str]:
    """Why Synk won't change or delete this Moco entry, or None if it can."""
    if activity.get("billed") or activity.get("invoice_id"):
        return "Already billed in Moco."
    if activity.get("locked"):
        return "Locked in Moco."
    if activity.get("timer_started_at"):
        return "Its timer is still running in Moco."
    return None


def previous_entry(activity: Dict[str, Any]) -> Dict[str, Any]:
    """What TimeTracker.update_entry/delete_entry need to know about the entry before the change."""
    formatted = format_activity(activity)
    return {"jira_id": formatted["jira_key"], "start_time": formatted["start"], "end_time": formatted["end"]}


def _activity_sort_key(activity: Dict[str, Any]):
    match = TIME_PART_RE.search(activity.get("description") or "")
    if match:
        return (0, match.group(1), 0)
    return (1, "", activity.get("id") or 0)


# --- .env HELPERS ----------------------------------------------------------

_ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def quote_env_value(value: str) -> str:
    value = str(value).replace("\r", " ").replace("\n", " ")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def write_env_updates(path: Path, updates: Dict[str, str], backup_dir: Optional[Path] = None) -> None:
    """Updates KEY=value lines in place, keeping comments, order and unknown keys."""
    lines: List[str] = []
    if path.exists():
        lines = path.read_text().splitlines()
        if backup_dir is not None:
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup = backup_dir / "env.backup"
            shutil.copyfile(path, backup)
            os.chmod(backup, 0o600)

    remaining = dict(updates)
    out: List[str] = []
    for line in lines:
        match = _ENV_LINE_RE.match(line)
        if match and match.group(1) in remaining:
            key = match.group(1)
            out.append(f"{key}={quote_env_value(remaining.pop(key))}")
        else:
            out.append(line)

    if remaining:
        if out and out[-1].strip():
            out.append("")
        out.append("# -- Added by the Synk app --")
        for key, value in remaining.items():
            out.append(f"{key}={quote_env_value(value)}")

    path.write_text("\n".join(out) + "\n")
    os.chmod(path, 0o600)


# --- APP STATE -------------------------------------------------------------

class AppState:
    """Small JSON store for app-only preferences (not part of .env)."""

    DEFAULTS = {"reminder": {"enabled": True, "threshold_minutes": 15}}

    def __init__(self, path: Path = STATE_DIR / "settings.json"):
        self.path = path
        self._lock = threading.Lock()
        self.data = json.loads(json.dumps(self.DEFAULTS))
        try:
            stored = json.loads(self.path.read_text())
            for section, values in stored.items():
                if isinstance(values, dict):
                    self.data.setdefault(section, {}).update(values)
        except (OSError, ValueError):
            pass

    def update(self, section: str, values: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            self.data.setdefault(section, {}).update(values)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=2))
            return dict(self.data[section])


class ProjectColors:
    """Gives every project a fixed slot in the UI's color palette.

    A project keeps its slot across days, weeks and app restarts (stored in
    AppState). New projects take the least-used slot, so two projects only
    share a color once there are more projects than palette colors.
    """

    PALETTE_SIZE = 12
    SECTION = "project_colors"

    def __init__(self, state: AppState):
        self.state = state
        self._lock = threading.Lock()

    @staticmethod
    def key(entry: Dict[str, Any]) -> str:
        pid = entry.get("project_id")
        return str(pid) if pid is not None else f"name:{entry.get('project') or ''}"

    def assign(self, entries: List[Dict[str, Any]]) -> None:
        """Adds a `color` palette index to each entry, assigning new projects a slot."""
        with self._lock:
            known: Dict[str, int] = dict(self.state.data.get(self.SECTION, {}))
            new: Dict[str, int] = {}
            for entry in entries:
                k = self.key(entry)
                if k not in known:
                    used = [0] * self.PALETTE_SIZE
                    for idx in known.values():
                        if isinstance(idx, int) and 0 <= idx < self.PALETTE_SIZE:
                            used[idx] += 1
                    slot = used.index(min(used))
                    known[k] = new[k] = slot
                entry["color"] = known[k]
            if new:
                try:
                    self.state.update(self.SECTION, new)
                except OSError:
                    pass  # colors still work for this session


# --- SERVICE ---------------------------------------------------------------

class SynkService:
    SECRET_PLACEHOLDER_KEYS = ("MOCO_API_KEY",)

    def __init__(self, env_path: Path = ENV_PATH, state_dir: Path = STATE_DIR,
                 app_state: Optional[AppState] = None):
        self.env_path = Path(env_path)
        self.state_dir = Path(state_dir)
        self.app_state = app_state or AppState(self.state_dir / "settings.json")
        self.colors = ProjectColors(self.app_state)
        self._lock = threading.RLock()
        self._loaded_env_keys: set = set()
        self.config: Optional[Dict[str, Any]] = None
        self.tracker: Optional[TimeTracker] = None
        self.connecting = False
        self.connect_error: Optional[str] = None
        self.user: Optional[Dict[str, Any]] = None
        self._projects_cache: Dict[str, Dict[str, Any]] = {}
        self._project_by_id: Dict[int, Dict[str, Any]] = {}

    # -- connection -------------------------------------------------------

    def _load_env(self) -> None:
        for key in self._loaded_env_keys:
            os.environ.pop(key, None)
        values = dotenv_values(self.env_path) if self.env_path.exists() else {}
        loaded = set()
        for key, value in values.items():
            if value is not None:
                os.environ[key] = value
                loaded.add(key)
        self._loaded_env_keys = loaded

    def connect(self) -> Dict[str, Any]:
        with self._lock:
            self.connecting = True
            self.config = None
            self.tracker = None
            self.user = None
            self._projects_cache.clear()
            self._project_by_id.clear()
            try:
                if not self.env_path.exists():
                    self.connect_error = "Synk isn't configured yet. Add your Moco details in Settings."
                    return self.status()
                self._load_env()
                config = track_time.setup_clients(_NullConsole(), is_preview=True)
                self.config = config
                self.tracker = TimeTracker(config)
                self.connect_error = None
                self.user = self._fetch_user()
            except SynkError as e:
                self.connect_error = str(e)
            except Exception as e:  # network errors, JIRA client errors, ...
                traceback.print_exc()
                self.connect_error = f"Could not connect: {e}"
            finally:
                self.connecting = False
        return self.status()

    def connect_async(self) -> None:
        self.connecting = True
        threading.Thread(target=self.connect, name="synk-connect", daemon=True).start()

    def _fetch_user(self) -> Optional[Dict[str, Any]]:
        try:
            user = moco_get(self.tracker.moco_session, self.tracker.moco_subdomain,
                            f"users/{self.tracker.moco_user_id}")
            return {"firstname": user.get("firstname"), "lastname": user.get("lastname")}
        except Exception:
            return None

    def _require(self) -> TimeTracker:
        if self.tracker is None:
            if self.connecting:
                raise ApiError("Still connecting to Moco…", 503)
            raise ApiError(self.connect_error or "Not connected.", 503)
        return self.tracker

    def status(self) -> Dict[str, Any]:
        cfg = self.config or {}
        return {
            "configured": self.env_path.exists(),
            "connecting": self.connecting,
            "connected": self.tracker is not None,
            "error": self.connect_error,
            "user": self.user,
            "moco_subdomain": cfg.get("moco_subdomain"),
            "jira_instances": sorted(cfg.get("jira_instances", {}).keys()),
            "warn_over_plan": bool(cfg.get("warn_over_plan")),
            "rules": {
                "min_minutes": cfg.get("min_duration_minutes"),
                "max_minutes": cfg.get("max_duration_minutes"),
                "rounding_hours": cfg.get("duration_rounding_increment"),
            },
        }

    # -- entries ------------------------------------------------------------

    def _planning(self, tracker: TimeTracker, start: date, end: date) -> Dict[str, Any]:
        """Planned hours per project for start..end, one value per day.

        Planning is optional: if Moco refuses or fails, the error is returned
        so the UI can still show the booked hours.
        """
        try:
            raw = tracker.get_planning_entries(start, end)
        except Exception as e:  # SynkError, network errors, unexpected payloads
            return {"projects": [], "error": str(e)}
        per_day = planned_hours_by_day(raw, start, end)
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        names: Dict[int, Dict[str, Any]] = {}
        for entry in raw:
            project = entry.get("project") or {}
            if project.get("id") is not None:
                names.setdefault(project["id"], project)
        projects = []
        for pid in sorted({p for hours in per_day.values() for p in hours}):
            per = [round(per_day.get(d, {}).get(pid, 0), 4) for d in days]
            info = names.get(pid, {})
            projects.append({
                "project_id": pid,
                "project": info.get("name", "N/A"),
                "customer": info.get("customer_name"),
                "hours": round(sum(per), 4),
                "per_day": per,
            })
        self.colors.assign(projects)
        return {"projects": projects, "error": None}

    def day(self, day: date) -> Dict[str, Any]:
        tracker = self._require()
        activities = tracker.get_daily_entries(day)
        last = max(activities, key=lambda a: a.get("id", 0)) if activities else None
        entries = [format_activity(a) for a in activities]
        self.colors.assign(entries)
        planning = self._planning(tracker, day, day)
        planned = [{k: v for k, v in p.items() if k != "per_day"} for p in planning["projects"]]
        return {
            "date": day.isoformat(),
            "entries": entries,
            "total_hours": round(sum(e["hours"] for e in entries), 4),
            "planned": planned,
            "planned_total": round(sum(p["hours"] for p in planned), 4),
            "planning_error": planning["error"],
            "last_end": tracker.get_start_time_suggestion(last),
        }

    def week(self, day: date) -> Dict[str, Any]:
        tracker = self._require()
        monday = day - timedelta(days=day.weekday())
        sunday = monday + timedelta(days=6)
        params = {"user_id": tracker.moco_user_id, "from": monday.isoformat(), "to": sunday.isoformat()}
        activities = moco_get(tracker.moco_session, tracker.moco_subdomain, "activities", params=params)
        by_day: Dict[str, List[Dict[str, Any]]] = {}
        for activity in activities:
            by_day.setdefault(activity.get("date"), []).append(activity)
        planning = self._planning(tracker, monday, sunday)
        days = []
        for i in range(7):
            current = (monday + timedelta(days=i)).isoformat()
            items = sorted(by_day.get(current, []), key=_activity_sort_key)
            entries = [format_activity(a) for a in items]
            self.colors.assign(entries)
            days.append({
                "date": current,
                "entries": entries,
                "total_hours": round(sum(e["hours"] for e in entries), 4),
                "planned_hours": round(sum(p["per_day"][i] for p in planning["projects"]), 4),
            })
        return {"from": monday.isoformat(), "to": sunday.isoformat(), "days": days,
                "total_hours": round(sum(d["total_hours"] for d in days), 4),
                "planned": planning["projects"],
                "planned_total": round(sum(p["hours"] for p in planning["projects"]), 4),
                "planning_error": planning["error"]}

    # -- projects & tasks ---------------------------------------------------

    def projects(self, day: date, refresh: bool = False) -> Dict[str, Any]:
        tracker = self._require()
        key = day.isoformat()
        if not refresh and key in self._projects_cache:
            return self._projects_cache[key]

        last = tracker.get_last_activity(day)
        projects, default_project = tracker.get_project_choices(day, last)
        # "Only show projects planned this week": hidden projects stay in the list, flagged,
        # so the UI can still offer them via "Show all projects".
        visible_ids = {p["id"] for p in projects}
        visible_default = default_project
        planning_error = None
        if (self.config or {}).get("hide_unplanned_projects"):
            try:
                planned_ids = tracker.get_week_planned_project_ids(day)
                visible, visible_default = split_planned_projects(projects, default_project, planned_ids)
                visible_ids = {p["id"] for p in visible}
            except Exception as e:  # planning is optional: show everything
                planning_error = str(e)
        out = []
        for project in projects:
            self._project_by_id[project["id"]] = project
            try:
                tasks, default_task = tracker.get_task_choices(project)
            except SynkError as e:
                raise ApiError(str(e))
            customer = project.get("customer") or {}
            out.append({
                "id": project["id"],
                "name": project.get("name", ""),
                "identifier": project.get("identifier"),
                "customer": customer.get("name", "No Customer"),
                "tasks": [{"id": t["id"], "name": t["display_name"].strip(),
                           "billable": t.get("billable", True)} for t in tasks],
                "default_task_id": default_task["id"] if default_task else None,
                "hidden": project["id"] not in visible_ids,
            })
        payload = {
            "projects": out,
            "default_project_id": visible_default["id"] if visible_default else None,
            "all_default_project_id": default_project["id"] if default_project else None,
            "planning_error": planning_error,
        }
        self._projects_cache[key] = payload
        return payload

    def _project(self, project_id: Any, day: date) -> Dict[str, Any]:
        try:
            pid = int(project_id)
        except (TypeError, ValueError):
            raise ApiError("Pick a project.")
        if pid not in self._project_by_id:
            self.projects(day, refresh=True)
        if pid not in self._project_by_id:
            raise ApiError("That project is no longer available. Refresh and try again.")
        return self._project_by_id[pid]

    # -- duration & saving --------------------------------------------------

    def duration(self, start: str, end: str, project_id: Any = None,
                 day: Optional[date] = None, jira_key: Optional[str] = None,
                 comment: Optional[str] = None) -> Dict[str, Any]:
        tracker = self._require()
        start_str = normalize_start(start)
        project = self._project(project_id, day or date.today()) if project_id else None
        try:
            end_str, hours = tracker.calculate_duration(start_str, normalize_end(end), project=project)
        except ValueError as e:
            raise ApiError(str(e))
        jira_id = jira_key.strip().upper() if jira_key and jira_key.strip() else None
        return {
            "start": start_str,
            "end": end_str,
            "hours": round(hours, 4),
            "description": build_description(jira_id, (comment or "").strip(), start_str, end_str),
        }

    def _entry_data(self, tracker: TimeTracker, payload: Dict[str, Any], day: date) -> Dict[str, Any]:
        """Validates the form fields and builds the entry dict that TimeTracker.save_entry expects."""
        project = self._project(payload.get("project_id"), day)
        tasks, _ = tracker.get_task_choices(project)
        task = next((t for t in tasks if str(t["id"]) == str(payload.get("task_id"))), None)
        if task is None:
            raise ApiError("Pick a task.")

        timing = self.duration(payload.get("start", ""), payload.get("end", ""), project["id"], day)

        jira_issue = jira_id = jira_client = None
        jira_key = (payload.get("jira_key") or "").strip()
        if jira_key:
            try:
                verified = tracker.verify_jira_ticket(jira_key)
            except SynkError as e:
                raise ApiError(str(e))
            if not verified:
                raise ApiError(f"JIRA ticket '{jira_key.upper()}' not found.", 404)
            jira_issue, jira_id, jira_client, _summary = verified

        return {
            "selected_project": project,
            "selected_task": task,
            "jira_issue": jira_issue,
            "jira_id": jira_id,
            "jira_client": jira_client,
            "comment": (payload.get("comment") or "").strip(),
            "start_time": timing["start"],
            "end_time": timing["end"],
            "duration_hours": timing["hours"],
        }

    def save_entry(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        tracker = self._require()
        day = parse_day(payload.get("date"))
        entry = self._entry_data(tracker, payload, day)
        jira_id = entry["jira_id"]
        timing = {"start": entry["start_time"], "end": entry["end_time"]}

        warning = None
        try:
            tracker.save_entry(day, entry)
        except SynkError as e:
            message = str(e)
            if message.startswith("Failed to add JIRA worklog"):
                warning = f"Saved to Moco, but the JIRA worklog failed: {message}"
            else:
                raise ApiError(message, 502)
        finally:
            self._projects_cache.pop(day.isoformat(), None)

        return {"saved": True, "jira_logged": bool(jira_id) and warning is None,
                "warning": warning, "start": timing["start"], "end": timing["end"]}

    def _own_activity(self, tracker: TimeTracker, activity_id: Any) -> Dict[str, Any]:
        """The Moco entry to change or delete, after checking that it is yours and not locked."""
        try:
            aid = int(activity_id)
        except (TypeError, ValueError):
            raise ApiError("Pick an entry to change.")
        try:
            activity = tracker.get_activity(aid)
        except SynkError:
            raise ApiError("That entry no longer exists in Moco. Reload the day.", 404)
        if (activity.get("user") or {}).get("id") not in (None, tracker.moco_user_id):
            raise ApiError("You can only change your own entries.", 403)
        reason = locked_reason(activity)
        if reason:
            raise ApiError(f"This entry can't be changed: {reason}", 409)
        return activity

    def update_entry(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Changes an entry (project, task, JIRA ticket, comment, times) on its own day."""
        tracker = self._require()
        activity = self._own_activity(tracker, payload.get("id"))
        day = parse_day(activity.get("date"))
        entry = self._entry_data(tracker, payload, day)
        try:
            result = tracker.update_entry(day, activity["id"], entry, previous_entry(activity))
        except SynkError as e:
            raise ApiError(str(e), 502)
        finally:
            self._projects_cache.pop(day.isoformat(), None)
        return {"saved": True, "start": entry["start_time"], "end": entry["end_time"],
                "notes": result["notes"], "warning": " ".join(result["warnings"]) or None}

    def delete_entry(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Deletes an entry and the JIRA worklog Synk added for it."""
        tracker = self._require()
        activity = self._own_activity(tracker, payload.get("id"))
        day = parse_day(activity.get("date"))
        try:
            result = tracker.delete_entry(day, activity["id"], previous_entry(activity))
        except SynkError as e:
            raise ApiError(str(e), 502)
        finally:
            self._projects_cache.pop(day.isoformat(), None)
        return {"deleted": True, "notes": result["notes"], "warning": " ".join(result["warnings"]) or None}

    # -- JIRA ------------------------------------------------------------------

    def jira_recent(self) -> List[Dict[str, Any]]:
        tracker = self._require()
        issues = tracker.search_recent_jira_issues()
        return [{"key": i["key"], "summary": i.get("fields", {}).get("summary", ""),
                 "instance": i.get("instance_name")} for i in issues]

    def jira_verify(self, key: str) -> Dict[str, Any]:
        tracker = self._require()
        key = (key or "").strip()
        if not key:
            raise ApiError("Enter a ticket key, e.g. PROJ-123.")
        try:
            verified = tracker.verify_jira_ticket(key)
        except SynkError as e:
            raise ApiError(str(e))
        if not verified:
            raise ApiError(f"JIRA ticket '{key.upper()}' not found.", 404)
        _issue, jira_id, _client, summary = verified
        return {"key": jira_id, "summary": summary}

    # -- settings (.env) -------------------------------------------------------

    def get_settings(self) -> Dict[str, Any]:
        values = dotenv_values(self.env_path) if self.env_path.exists() else {}
        get = lambda k: values.get(k) or ""  # noqa: E731
        instances = [n.strip() for n in get("JIRA_INSTANCES").split(",") if n.strip()]
        return {
            "configured": self.env_path.exists(),
            "moco_subdomain": get("MOCO_SUBDOMAIN"),
            "moco_api_key_set": bool(get("MOCO_API_KEY")),
            "jira": [{
                "name": name,
                "server": get(f"JIRA_{name.upper()}_SERVER"),
                "email": get(f"JIRA_{name.upper()}_USER_EMAIL"),
                "token_set": bool(get(f"JIRA_{name.upper()}_API_TOKEN")),
                "keys": get(f"JIRA_{name.upper()}_PROJECT_KEYS"),
            } for name in instances],
            "default_task_name": get("DEFAULT_TASK_NAME"),
            "task_filter_regex": get("TASK_FILTER_REGEX"),
            "hide_unplanned_projects": track_time.parse_flag(get("HIDE_UNPLANNED_PROJECTS"), default=True),
            "warn_over_plan": track_time.parse_flag(get("WARN_OVER_PLAN"), default=True),
            "min_duration_minutes": get("MIN_DURATION_MINUTES"),
            "max_duration_minutes": get("MAX_DURATION_MINUTES"),
            "duration_rounding_increment": get("DURATION_ROUNDING_INCREMENT"),
            "project_duration_rules": get("PROJECT_DURATION_RULES"),
        }

    def save_settings(self, data: Dict[str, Any]) -> Dict[str, Any]:
        current = dotenv_values(self.env_path) if self.env_path.exists() else {}
        text = lambda k: str(data.get(k) or "").strip()  # noqa: E731
        updates: Dict[str, str] = {}

        subdomain = text("moco_subdomain")
        if not subdomain:
            raise ApiError("Moco subdomain is required.")
        updates["MOCO_SUBDOMAIN"] = subdomain
        api_key = text("moco_api_key")
        if api_key:
            updates["MOCO_API_KEY"] = api_key
        elif not current.get("MOCO_API_KEY"):
            raise ApiError("Moco API key is required.")

        names: List[str] = []
        for instance in data.get("jira") or []:
            name = re.sub(r"[^A-Za-z0-9_]", "", str(instance.get("name") or "")).strip()
            if not name:
                raise ApiError("Every JIRA instance needs a short name (letters, digits, _).")
            if name.upper() in (n.upper() for n in names):
                raise ApiError(f"Duplicate JIRA instance name '{name}'.")
            names.append(name)
            prefix = f"JIRA_{name.upper()}_"
            for field, key in (("server", "SERVER"), ("email", "USER_EMAIL")):
                value = str(instance.get(field) or "").strip()
                if not value:
                    raise ApiError(f"JIRA '{name}': {field} is required.")
                updates[prefix + key] = value
            updates[prefix + "PROJECT_KEYS"] = str(instance.get("keys") or "").strip().upper()
            token = str(instance.get("token") or "").strip()
            if token:
                updates[prefix + "API_TOKEN"] = token
            elif not current.get(prefix + "API_TOKEN"):
                raise ApiError(f"JIRA '{name}': API token is required.")
        updates["JIRA_INSTANCES"] = ",".join(names)

        for field, key in (("default_task_name", "DEFAULT_TASK_NAME"), ("task_filter_regex", "TASK_FILTER_REGEX")):
            value = text(field)
            if value:
                try:
                    re.compile(value)
                except re.error as e:
                    raise ApiError(f"{key} is not a valid regex: {e}")
            updates[key] = value

        updates["HIDE_UNPLANNED_PROJECTS"] = "true" if data.get("hide_unplanned_projects") else "false"
        updates["WARN_OVER_PLAN"] = "true" if data.get("warn_over_plan") else "false"

        for field, key in (("min_duration_minutes", "MIN_DURATION_MINUTES"), ("max_duration_minutes", "MAX_DURATION_MINUTES")):
            value = text(field)
            if value and not value.isdigit():
                raise ApiError(f"{key} must be a whole number of minutes.")
            updates[key] = value

        rounding = text("duration_rounding_increment").replace(",", ".")
        if rounding:
            try:
                if float(rounding) <= 0:
                    raise ValueError
            except ValueError:
                raise ApiError("Rounding increment must be a positive number of hours, e.g. 0.25.")
        updates["DURATION_ROUNDING_INCREMENT"] = rounding

        rules = text("project_duration_rules")
        if rules:
            try:
                parsed = json.loads(rules)
                if not isinstance(parsed, dict):
                    raise ValueError("must be a JSON object")
            except ValueError as e:
                raise ApiError(f"Project duration rules must be a JSON object: {e}")
            rules = json.dumps(parsed, ensure_ascii=False)
        updates["PROJECT_DURATION_RULES"] = rules

        write_env_updates(self.env_path, updates, backup_dir=self.state_dir)
        return self.connect()


# --- REMINDER ----------------------------------------------------------------

def send_notification(title: str, message: str, subtitle: str = "") -> None:
    """macOS notification; uses pync (already a Synk dependency) when available."""
    try:
        import pync  # type: ignore
        pync.notify(message, title=title, subtitle=subtitle or None, activate=BUNDLE_ID, group="synk")
        return
    except Exception:
        pass
    if sys.platform == "darwin":
        script = f"display notification {json.dumps(message)} with title {json.dumps(title)}"
        if subtitle:
            script += f" subtitle {json.dumps(subtitle)}"
        subprocess.run(["osascript", "-e", script], check=False)


class Reminder:
    """In-app version of watcher.py: nudges you when you haven't logged time for a while."""

    CHECK_SECONDS = 300

    def __init__(self, service: SynkService, state: AppState, notify=send_notification):
        self.service = service
        self.state = state
        self.notify = notify
        self.last_notified: Optional[datetime] = None
        self.info: Dict[str, Any] = {"state": "unknown"}
        self._wake = threading.Event()

    @property
    def settings(self) -> Dict[str, Any]:
        return dict(self.state.data["reminder"])

    def update(self, values: Dict[str, Any]) -> Dict[str, Any]:
        clean: Dict[str, Any] = {}
        if "enabled" in values:
            clean["enabled"] = bool(values["enabled"])
        if "threshold_minutes" in values:
            try:
                minutes = int(values["threshold_minutes"])
            except (TypeError, ValueError):
                raise ApiError("Reminder threshold must be a number of minutes.")
            if not 5 <= minutes <= 480:
                raise ApiError("Reminder threshold must be between 5 and 480 minutes.")
            clean["threshold_minutes"] = minutes
        self.state.update("reminder", clean)
        self._wake.set()
        return self.snapshot()

    def snapshot(self) -> Dict[str, Any]:
        return {**self.settings, **self.info}

    def check(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        now = now or datetime.now()
        tracker = self.service.tracker
        if tracker is None:
            self.info = {"state": "offline"}
            return self.info
        try:
            last = tracker.get_last_activity(now.date())
        except Exception:
            self.info = {"state": "error"}
            return self.info
        end = tracker.get_start_time_suggestion(last)
        if not end:
            self.info = {"state": "no_entries"}
            return self.info
        end_dt = datetime.combine(now.date(), datetime.strptime(end, "%H:%M").time())
        if end_dt > now:
            self.info = {"state": "ongoing", "last_end": end, "minutes_since": 0}
            return self.info
        minutes = int((now - end_dt).total_seconds() // 60)
        threshold = self.settings["threshold_minutes"]
        overdue = minutes > threshold
        self.info = {"state": "overdue" if overdue else "ok", "last_end": end, "minutes_since": minutes}
        if overdue and self.settings["enabled"]:
            due = self.last_notified is None or (now - self.last_notified) >= timedelta(minutes=threshold)
            if due:
                self.notify("Time to Synk?", f"Your last entry ended at {end} ({minutes} min ago).",
                            "Don't forget to log your time!")
                self.last_notified = now
        return self.info

    def run_forever(self) -> None:
        while True:
            try:
                self.check()
            except Exception:
                traceback.print_exc()
            self._wake.wait(self.CHECK_SECONDS)
            self._wake.clear()

    def start(self) -> None:
        threading.Thread(target=self.run_forever, name="synk-reminder", daemon=True).start()

    def poke(self) -> None:
        self._wake.set()
