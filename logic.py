import os
import re
from datetime import datetime, timedelta, date
from typing import Optional, List, Dict, Any, Tuple

import requests

from connectors import Booking, Connector, SyncResult, connector_class, description_prefixes, read_links
from errors import SynkError  # noqa: F401  (re-exported: the CLI, the app and the tests import it from here)

# --- API HELPER FUNCTIONS ---
def moco_get(session, moco_subdomain, endpoint, params=None):
    """Generic GET request handler for Moco API."""
    url = f"https://{moco_subdomain}.mocoapp.com/api/v1/{endpoint}"
    try:
        response = session.get(url, params=params)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        raise SynkError(f"Moco API Error on GET {endpoint}: {e}") from e

def moco_post(session, moco_subdomain, endpoint, data):
    """Generic POST request handler for Moco API."""
    url = f"https://{moco_subdomain}.mocoapp.com/api/v1/{endpoint}"
    try:
        response = session.post(url, json=data)
        response.raise_for_status()
        return response
    except requests.exceptions.RequestException as e:
        error_text = e.response.text if e.response else str(e)
        raise SynkError(f"Moco API Error creating entry: {error_text}") from e

def _moco_error_text(e: requests.exceptions.RequestException) -> str:
    """Moco's own error message when it sent one (e.g. why an entry is locked), else the exception."""
    response = getattr(e, "response", None)
    return response.text if response is not None and response.text else str(e)

def moco_put(session, moco_subdomain, endpoint, data):
    """Generic PUT request handler for Moco API."""
    url = f"https://{moco_subdomain}.mocoapp.com/api/v1/{endpoint}"
    try:
        response = session.put(url, json=data)
        response.raise_for_status()
        return response
    except requests.exceptions.RequestException as e:
        raise SynkError(f"Moco API Error updating entry: {_moco_error_text(e)}") from e

def moco_delete(session, moco_subdomain, endpoint):
    """Generic DELETE request handler for Moco API."""
    url = f"https://{moco_subdomain}.mocoapp.com/api/v1/{endpoint}"
    try:
        response = session.delete(url)
        response.raise_for_status()
        return response
    except requests.exceptions.RequestException as e:
        raise SynkError(f"Moco API Error deleting entry: {_moco_error_text(e)}") from e

def format_hours(hours: float) -> str:
    """Formats decimal hours as H:MM, e.g. 1.5 -> "1:30"."""
    minutes = int(round((hours or 0) * 60))
    return f"{minutes // 60}:{minutes % 60:02d}"

def planned_hours_by_day(entries: List[Dict[str, Any]], start: date, end: date) -> Dict[date, Dict[int, float]]:
    """
    Spreads Moco planning entries over the days they cover: {day: {project_id: hours}}.
    An entry adds `hours_per_day` to every weekday (Mon-Fri) from starts_on to ends_on that
    falls within start..end; an entry that covers only weekend days counts on those days.
    Entries planned on a deal instead of a project are skipped, since time can't be booked on them.
    """
    out: Dict[date, Dict[int, float]] = {}
    for entry in entries:
        project_id = (entry.get('project') or {}).get('id')
        try:
            first = date.fromisoformat(entry['starts_on'])
            last = date.fromisoformat(entry['ends_on'])
            hours = float(entry.get('hours_per_day') or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if project_id is None or hours <= 0:
            continue
        covered = [first + timedelta(days=i) for i in range((last - first).days + 1)]
        for day in [d for d in covered if d.weekday() < 5] or covered:
            if start <= day <= end:
                per_project = out.setdefault(day, {})
                per_project[project_id] = per_project.get(project_id, 0) + hours
    return out

def over_plan_hours(planned: float, booked: float, new_hours: float) -> float:
    """
    How far booking new_hours (on top of booked) goes over the hours planned for that day.
    Returns 0 if it stays within the plan or nothing is planned (unplanned projects never warn).
    """
    if not planned or planned <= 0:
        return 0.0
    over = (booked or 0) + (new_hours or 0) - planned
    return over if over > 1e-6 else 0.0

def split_planned_projects(projects: List[Dict[str, Any]], default_project: Optional[Dict[str, Any]],
                           planned_ids: set) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """
    Keeps only the projects in planned_ids (order unchanged) for the "hide unplanned projects" setting.
    The default project is dropped if it is hidden. If nothing at all would be left (no planning
    this week), all projects are kept so the selection is never empty.
    """
    visible = [p for p in projects if p.get('id') in planned_ids]
    if not visible:
        return projects, default_project
    if default_project is not None and default_project.get('id') not in planned_ids:
        default_project = None
    return visible, default_project

def week_bounds(day: date) -> Tuple[date, date]:
    """Monday and Sunday of the week that contains day."""
    monday = day - timedelta(days=day.weekday())
    return monday, monday + timedelta(days=6)

def booked_hours_by_project(activities: List[Dict[str, Any]]) -> Dict[int, float]:
    """Sums the hours of Moco activities per project id."""
    out: Dict[int, float] = {}
    for activity in activities:
        project_id = (activity.get('project') or {}).get('id')
        if project_id is not None:
            out[project_id] = out.get(project_id, 0) + (activity.get('hours') or 0)
    return out

def parse_and_validate_time_input(time_str: str) -> Optional[str]:
    """
    Parses and validates a time string in (h)hmm format.
    Returns a "HH:mm" string if valid, otherwise None.
    """
    if not time_str.isdigit() or not 3 <= len(time_str) <= 4:
        return None

    time_str = time_str.zfill(4)  # Pad with leading zero if needed, e.g., "800" -> "0800"

    try:
        hour, minute = int(time_str[:2]), int(time_str[2:])
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"
    except ValueError:
        return None
    return None


MAX_DAYS_BACK = 7

def parse_work_date_input(date_str: str, today: Optional[date] = None) -> Optional[date]:
    """
    Parses the date prompt answer: empty for today, "-1".."-7" for that many
    days ago, or a YYYY-MM-DD date. Returns None if the input is invalid.
    """
    today = today or date.today()
    date_str = date_str.strip()
    if not date_str:
        return today
    if re.fullmatch(r"-\d+", date_str):
        days_ago = int(date_str[1:])
        if 1 <= days_ago <= MAX_DAYS_BACK:
            return today - timedelta(days=days_ago)
        return None
    try:
        return date.fromisoformat(date_str)
    except ValueError:
        return None


class TimeTracker:
    """Encapsulates the business logic for time tracking."""

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.moco_session = config["moco_session"]
        self.moco_subdomain = config["moco_subdomain"]
        self.moco_user_id = config["moco_user_id"]
        # The connected connectors (JIRA, ...), in the order of connectors.CONNECTORS.
        self.connectors: List[Connector] = list(config.get("connectors") or [])

    def get_last_activity(self, for_date: date) -> Optional[Dict[str, Any]]:
        """Fetch the entire object of the last recorded entry for the user on a specific date."""
        params = {'user_id': self.moco_user_id, 'from': for_date.isoformat(), 'to': for_date.isoformat()}
        activities = moco_get(self.moco_session, self.moco_subdomain, "activities", params=params)
        if not activities:
            return None

        activities.sort(key=lambda x: x.get('id', 0), reverse=True)
        return activities[0]

    def get_daily_entries(self, work_date: date) -> List[Dict[str, Any]]:
        """Fetches and sorts all entries for a given date."""
        params = {'user_id': self.moco_user_id, 'from': work_date.isoformat(), 'to': work_date.isoformat()}
        activities = moco_get(self.moco_session, self.moco_subdomain, "activities", params=params)

        def get_sort_key(activity: dict) -> tuple:
            """Sort key for activities: time-based entries first, then others by ID."""
            description = activity.get("description", "")
            match = re.search(r'\((\d{4})-(\d{4})\)', description)
            if match:
                start_time_hhmm = match.group(1)
                return (0, f"{start_time_hhmm[:2]}:{start_time_hhmm[2:]}")
            return (1, activity.get('id'))

        activities.sort(key=get_sort_key)
        return activities

    PLANNING_PAGE_SIZE = 100  # Moco's default page size
    PLANNING_MAX_PAGES = 20

    def get_planning_entries(self, start: date, end: date) -> List[Dict[str, Any]]:
        """Fetches the user's planning entries that overlap start..end (all pages)."""
        entries: List[Dict[str, Any]] = []
        params = {'user_id': self.moco_user_id, 'period': f"{start.isoformat()}:{end.isoformat()}"}
        for page in range(1, self.PLANNING_MAX_PAGES + 1):
            batch = moco_get(self.moco_session, self.moco_subdomain, "planning_entries",
                             params={**params, 'page': page}) or []
            entries.extend(batch)
            if len(batch) < self.PLANNING_PAGE_SIZE:
                break
        return entries

    def get_week_planned_project_ids(self, work_date: date) -> set:
        """Ids of the projects the user is planned on in the week (Mon-Sun) of work_date."""
        monday, sunday = week_bounds(work_date)
        per_day = planned_hours_by_day(self.get_planning_entries(monday, sunday), monday, sunday)
        return {pid for hours in per_day.values() for pid in hours}

    def get_day_hours_by_project(self, work_date: date, activities: List[Dict[str, Any]]) -> Dict[int, Dict[str, float]]:
        """Planned (from Moco planning) and booked hours per project id for one day."""
        planned = planned_hours_by_day(self.get_planning_entries(work_date, work_date), work_date, work_date).get(work_date, {})
        booked = booked_hours_by_project(activities)
        return {pid: {'planned': planned.get(pid, 0), 'booked': booked.get(pid, 0)}
                for pid in set(planned) | set(booked)}

    def get_project_choices(self, work_date: date, last_activity: Optional[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """
        Fetches and prepares the list of projects for user selection, sorted by client usage,
        then client name, then project usage, and finally project name.
        Predicts the default project based on same-weekday usage over the last 4 weeks.
        """
        # --- Step 1: Fetch all recent activities for overall sorting ---
        from_date = date.today() - timedelta(days=28)  # 4 weeks back
        to_date = date.today()
        params = {'user_id': self.moco_user_id, 'from': from_date.isoformat(), 'to': to_date.isoformat()}
        recent_activities = moco_get(self.moco_session, self.moco_subdomain, "activities", params=params)
        
        project_usage_counts = {}
        for activity in recent_activities:
            project_id = activity.get('project', {}).get('id')
            if project_id:
                project_usage_counts[project_id] = project_usage_counts.get(project_id, 0) + 1

        # --- Step 2: Fetch and filter all assigned projects ---
        all_assigned_projects = moco_get(self.moco_session, self.moco_subdomain, "projects/assigned")
        assigned_projects = [p for p in all_assigned_projects if p.get('active', False) and any(t.get('active', False) for t in p.get('tasks', []))]
        for p in assigned_projects:
            p['tasks'] = [t for t in p.get('tasks', []) if t.get('active', False)]

        # Calculate total usage per client to sort clients by usage
        client_usage_counts = {}
        for p in assigned_projects:
            client_id = p.get('customer', {}).get('id')
            if client_id:
                usage = project_usage_counts.get(p['id'], 0)
                client_usage_counts[client_id] = client_usage_counts.get(client_id, 0) + usage

        # --- Step 3: Sort the full list by general recent usage ---
        assigned_projects.sort(key=lambda p: (
            -client_usage_counts.get(p.get('customer', {}).get('id'), 0),
            p.get('customer', {}).get('name', '').lower(),
            -project_usage_counts.get(p['id'], 0),
            p.get('name', '').lower()
        ))

        # --- Step 4: Predict the default project ---
        # Filter recent activities to only include those on the same weekday as work_date
        target_weekday = work_date.weekday()
        weekday_specific_activities = [
            act for act in recent_activities
            if date.fromisoformat(act['date']).weekday() == target_weekday
        ]

        # Calculate project frequency based on this weekday-specific data
        weekday_project_counts = {}
        for activity in weekday_specific_activities:
            project_id = activity.get('project', {}).get('id')
            if project_id:
                weekday_project_counts[project_id] = weekday_project_counts.get(project_id, 0) + 1

        # 1. Predict based on highest frequency for that weekday.
        predicted_project_id = max(weekday_project_counts, key=weekday_project_counts.get) if weekday_project_counts else None

        # 2. If there's a last activity on the same day, prioritize it for continuity.
        last_project_id = last_activity.get('project', {}).get('id') if last_activity else None

        # Determine the final default project ID to use.
        default_project_id = last_project_id or predicted_project_id

        default_project = None
        if default_project_id:
            project_to_make_default = next((p for p in assigned_projects if p['id'] == default_project_id), None)
            if project_to_make_default:
                assigned_projects.remove(project_to_make_default)
                assigned_projects.insert(0, project_to_make_default)
                default_project = project_to_make_default

        return assigned_projects, default_project

    def get_task_choices(self, selected_project_data: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Filters and prepares the list of tasks for a project."""
        tasks_original = selected_project_data.get('tasks', [])
        task_filter_regex = self.config.get("task_filter_regex")

        if task_filter_regex:
            try:
                tasks_original = [
                    t for t in tasks_original
                    if not re.search(task_filter_regex, t.get('name', ''))
                ]
            except re.error as e:
                raise SynkError(f"Invalid TASK_FILTER_REGEX in .env file: {e}")

        tasks_display = []
        for t in tasks_original:
            task_item = t.copy()
            base_name = t.get('name', '').split('|')[0].strip()
            task_item['display_name'] = base_name if t.get('billable', True) else f" ({base_name})"
            tasks_display.append(task_item)

        tasks_display.sort(key=lambda t: (not t.get('billable', True), t['display_name'].lower()))

        default_task_name = self.config.get("default_task_name")
        default_task = next((t for t in tasks_display if default_task_name and re.search(default_task_name, t.get('name', ''))), None)

        return tasks_display, default_task

    def get_start_time_suggestion(self, last_activity: Optional[Dict[str, Any]]) -> Optional[str]:
        """Determines the suggested start time based on the last activity."""
        if last_activity:
            match = re.search(r'\((\d{4})-(\d{4})\)', last_activity.get("description", ""))
            if match:
                end_time_hhmm = match.group(2)
                return f"{end_time_hhmm[:2]}:{end_time_hhmm[2:]}"
        return None

    def calculate_duration(self, start_time_str: str, end_input: str, project: Optional[Dict[str, Any]] = None) -> Tuple[str, float]:
        """Calculates duration and end time from user input, applying rounding if configured."""
        start_time_dt = datetime.strptime(start_time_str, "%H:%M")

        parsed_end_time = parse_and_validate_time_input(end_input)

        if parsed_end_time:
            end_time_dt = datetime.strptime(parsed_end_time, "%H:%M")
            if end_time_dt <= start_time_dt:
                raise ValueError("End time must be after start time.")
            duration_hours = (end_time_dt - start_time_dt).total_seconds() / 3600
        else:
            try:
                duration_hours = float(end_input)
                if duration_hours <= 0:
                    raise ValueError("Duration must be positive.")
            except ValueError:
                raise ValueError("Invalid format. Use (h)hmm or a decimal number (e.g., 1.5).")

        # --- Rounding Logic ---
        rounding_increment = self.config.get("duration_rounding_increment")
        if rounding_increment and rounding_increment > 0:
            original_duration = duration_hours
            duration_hours = round(duration_hours / rounding_increment) * rounding_increment
            # If rounding to 0, but original duration was positive, round up to the smallest increment.
            if duration_hours == 0 and original_duration > 0:
                duration_hours = rounding_increment

        # Recalculate end time based on final (potentially rounded) duration
        end_time_dt = start_time_dt + timedelta(hours=duration_hours)
        end_time_str = end_time_dt.strftime("%H:%M")

        # --- Duration Validation ---
        self.validate_duration_rules(duration_hours, project)

        return end_time_str, duration_hours

    def validate_duration_rules(self, duration_hours: float, project: Optional[Dict[str, Any]]):
        """
        Validates a given duration in hours against global and project-specific rules.
        Raises ValueError if a rule is violated.
        """
        min_duration_minutes = self.config.get("min_duration_minutes")
        max_duration_minutes = self.config.get("max_duration_minutes")

        if project and self.config.get("project_duration_rules"):
            customer_name = project.get('customer', {}).get('name', 'No Customer')
            project_name = project['name']
            # The key must match the display format in `ask_for_project`
            project_key = f"{customer_name} / {project_name}"

            project_rules = self.config["project_duration_rules"].get(project_key)
            if project_rules:
                # Project rules override global rules if they exist
                min_duration_minutes = project_rules.get("min", min_duration_minutes)
                max_duration_minutes = project_rules.get("max", max_duration_minutes)

        duration_minutes = duration_hours * 60

        if min_duration_minutes is not None and duration_minutes < min_duration_minutes:
            raise ValueError(f"Duration must be at least {min_duration_minutes} minutes.")

        if max_duration_minutes is not None and duration_minutes > max_duration_minutes:
            raise ValueError(f"Duration must not exceed {max_duration_minutes} minutes ({max_duration_minutes/60:.1f} hours).")

    # --- Saving, changing and deleting entries ---
    #
    # An entry is written to Moco first; Moco is the source of truth. Each connector (JIRA, ...) then
    # mirrors it. A connector's problems never undo the Moco change: they come back as warnings.
    #
    # entry_data holds selected_project, selected_task, comment, start_time, end_time, duration_hours
    # and links: {connector id: values}, e.g. {"jira": {"jira_key": "PROJ-1"}}, as resolved by the
    # connectors. previous describes an entry before a change: start_time, end_time, hours, comment and
    # links, as read back from its Moco description (see describe_activity).

    def connector(self, connector_id: str) -> Optional[Connector]:
        return next((c for c in self.connectors if c.id == connector_id), None)

    @staticmethod
    def entry_description(entry_data: Dict[str, Any]) -> Tuple[str, str]:
        """The Moco description of an entry, e.g. "PROJ-1 Fix login (0900-1000)", and its time part "(0900-1000)"."""
        time_part = time_part_of(entry_data.get('start_time'), entry_data.get('end_time'))
        desc_parts = [*description_prefixes(entry_data.get('links')), entry_data.get('comment'), time_part]
        return " ".join(part for part in desc_parts if part), time_part

    @staticmethod
    def _moco_payload(work_date: date, entry_data: Dict[str, Any], description: str) -> Dict[str, Any]:
        return {
            "date": work_date.isoformat(),
            "project_id": entry_data["selected_project"]['id'],
            "task_id": entry_data["selected_task"]['id'],
            "hours": round(entry_data["duration_hours"], 4),
            "description": description
        }

    @staticmethod
    def booking(work_date: date, entry_data: Dict[str, Any]) -> Booking:
        """What connectors are told about an entry."""
        return Booking(work_date=work_date, start_time=entry_data.get('start_time'), end_time=entry_data.get('end_time'),
                       hours=entry_data.get('duration_hours') or 0, comment=entry_data.get('comment') or '',
                       project=entry_data.get('selected_project'), task=entry_data.get('selected_task'))

    @staticmethod
    def previous_booking(work_date: date, previous: Dict[str, Any]) -> Booking:
        return Booking(work_date=work_date, start_time=previous.get('start_time'), end_time=previous.get('end_time'),
                       hours=previous.get('hours') or 0, comment=previous.get('comment') or '')

    def _sync(self, connector_id: str, action, result: SyncResult) -> None:
        """Runs one connector's part; any error it lets through becomes a warning, so the others still run."""
        connector = self.connector(connector_id)
        if connector is None:
            cls = connector_class(connector_id)
            name = cls.name if cls else connector_id
            result.warnings.append(f"{name} isn't set up in Synk, so it wasn't changed; check it yourself.")
            return
        try:
            result.extend(action(connector))
        except Exception as e:  # a connector must never break the Moco booking
            result.warnings.append(f"{connector.name}: {getattr(e, 'text', None) or e}")

    def save_entry(self, work_date: date, entry_data: Dict[str, Any]) -> Dict[str, List[str]]:
        """Saves the entry to Moco, then to each linked connector. Moco errors raise SynkError."""
        description, _ = self.entry_description(entry_data)
        moco_post(self.moco_session, self.moco_subdomain, "activities",
                  data=self._moco_payload(work_date, entry_data, description))

        result = SyncResult()
        booking = self.booking(work_date, entry_data)
        for connector_id, values in (entry_data.get('links') or {}).items():
            self._sync(connector_id, lambda c, v=values: c.create(booking, v), result)
        return {"notes": result.notes, "warnings": result.warnings}

    def get_activity(self, activity_id: int) -> Dict[str, Any]:
        """Fetches one Moco entry by id."""
        return moco_get(self.moco_session, self.moco_subdomain, f"activities/{int(activity_id)}")

    def update_entry(self, work_date: date, activity_id: int, entry_data: Dict[str, Any],
                     previous: Dict[str, Any]) -> Dict[str, List[str]]:
        """
        Changes an existing Moco entry and keeps every connector in step: those linked before or after
        the change. Moco errors raise SynkError; connector problems come back as warnings.
        """
        description, _ = self.entry_description(entry_data)
        moco_put(self.moco_session, self.moco_subdomain, f"activities/{int(activity_id)}",
                 data=self._moco_payload(work_date, entry_data, description))

        result = SyncResult()
        booking = self.booking(work_date, entry_data)
        before = self.previous_booking(work_date, previous)
        new_links = entry_data.get('links') or {}
        old_links = previous.get('links') or {}
        for connector_id in dict.fromkeys([*old_links, *new_links]):
            self._sync(connector_id, lambda c, cid=connector_id: c.update(
                booking, new_links.get(cid), before, old_links.get(cid)), result)
        return {"notes": result.notes, "warnings": result.warnings}

    def delete_entry(self, work_date: date, activity_id: int, previous: Dict[str, Any]) -> Dict[str, List[str]]:
        """Deletes a Moco entry and what the connectors added for it (see update_entry for previous)."""
        moco_delete(self.moco_session, self.moco_subdomain, f"activities/{int(activity_id)}")
        result = SyncResult()
        before = self.previous_booking(work_date, previous)
        for connector_id, values in (previous.get('links') or {}).items():
            self._sync(connector_id, lambda c, v=values: c.delete(before, v), result)
        return {"notes": result.notes, "warnings": result.warnings}


# --- READING MOCO DESCRIPTIONS ---

TIME_PART_RE = re.compile(r"\((\d{4})-(\d{4})\)")
TIME_PART_TRAILING_RE = re.compile(r"\s*\(\d{4}-\d{4}\)$")


def time_part_of(start_time: Optional[str], end_time: Optional[str]) -> str:
    """The "(0900-1000)" part Synk adds to descriptions."""
    return f"({(start_time or 'N/A').replace(':', '')}-{(end_time or 'N/A').replace(':', '')})"


def build_description(links: Optional[Dict[str, Dict[str, Any]]], comment: Optional[str], start: str, end: str) -> str:
    """The description TimeTracker.save_entry writes, e.g. "PROJ-1 Fix login (0900-1000)"."""
    return TimeTracker.entry_description({"links": links, "comment": comment, "start_time": start, "end_time": end})[0]


def describe_activity(activity: Dict[str, Any]) -> Dict[str, Any]:
    """
    Reads a Moco entry's description back: start and end ("09:00"), the description without its time
    part, the comment (without what connectors put in front) and links: {connector id: values}.
    """
    description = activity.get("description") or ""
    start = end = None
    match = TIME_PART_RE.search(description)
    if match:
        s, e = match.groups()
        start, end = f"{s[:2]}:{s[2:]}", f"{e[:2]}:{e[2:]}"
    clean = TIME_PART_TRAILING_RE.sub("", description).strip()
    links, comment = read_links(clean)
    return {"start_time": start, "end_time": end, "description": clean, "comment": comment, "links": links}


def previous_entry(activity: Dict[str, Any]) -> Dict[str, Any]:
    """What TimeTracker.update_entry/delete_entry need to know about a Moco entry before the change."""
    described = describe_activity(activity)
    return {"start_time": described["start_time"], "end_time": described["end_time"],
            "hours": activity.get("hours") or 0, "comment": described["comment"], "links": described["links"]}
