import os
import re
from datetime import datetime, timedelta, date
from typing import Optional, List, Dict, Any, Tuple

import requests
from requests.auth import HTTPBasicAuth
from jira import JIRA, JIRAError

# --- CUSTOM EXCEPTION ---
class SynkError(Exception):
    """Custom exception for application-specific errors to allow for graceful exit."""
    pass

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

def search_jira_issues(jql, jira_server, auth, max_results=5):
    """Searches for JIRA issues using the REST API."""
    url = f"{jira_server}/rest/api/3/search/jql"
    headers = {"Accept": "application/json"}
    query = {'jql': jql, 'maxResults': max_results, 'fields': 'summary'}

    try:
        response = requests.get(url, headers=headers, params=query, auth=auth)
        response.raise_for_status()
        return response.json().get('issues', [])
    except requests.exceptions.RequestException as e:
        # This is a non-fatal error during an interactive search, so just printing is fine.
        # In a real UI, this would be a warning. In tests, we can check for it.
        print(f"[bold yellow]⚠️ JIRA Search Warning:[/bold yellow] {e}")
        return []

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

    def _jira_instance(self, jira_key: str) -> Optional[Dict[str, Any]]:
        """The configured JIRA instance whose project keys include the ticket's prefix."""
        ticket_prefix = jira_key.split('-')[0].upper()
        return next((cfg for cfg in self.config["jira_instances"].values() if ticket_prefix in cfg['keys']), None)

    def verify_jira_ticket(self, jira_id_input: str) -> Optional[Tuple[Any, str, JIRA]]:
        """Verifies a JIRA ticket ID and returns the issue object and client."""
        ticket_prefix = jira_id_input.split('-')[0].upper()
        target_instance = self._jira_instance(jira_id_input)

        if not target_instance:
            raise SynkError(f"No JIRA instance configured for project key '{ticket_prefix}'. Check your .env file.")

        search_results = search_jira_issues(f'key = "{jira_id_input.upper()}"', target_instance['server'], target_instance['auth'], max_results=1)

        if search_results:
            jira_issue_data = search_results[0]
            jira_id = jira_issue_data['key']
            jira_client = target_instance['client']
            return jira_client.issue(jira_id), jira_id, jira_client, jira_issue_data['fields']['summary']

        return None

    def search_recent_jira_issues(self) -> List[Dict[str, Any]]:
        """Searches for recent JIRA issues across all configured instances."""
        all_recent_issues = []
        for name, jira_config in self.config["jira_instances"].items():
            jql_query = 'assignee = currentUser() AND (status = "In Progress" OR updated >= -14d) ORDER BY updated DESC'
            issues = search_jira_issues(jql_query, jira_config['server'], jira_config['auth'], max_results=5)
            for issue in issues:
                issue['instance_name'] = name
            all_recent_issues.extend(issues)
        return all_recent_issues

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

    @staticmethod
    def entry_description(entry_data: Dict[str, Any]) -> Tuple[str, str]:
        """The Moco description of an entry, e.g. "PROJ-1 Fix login (0900-1000)", and its time part "(0900-1000)"."""
        start_time_hhmm = entry_data.get('start_time', 'N/A').replace(':', '')
        end_time_hhmm = entry_data.get('end_time', 'N/A').replace(':', '')
        time_part = f"({start_time_hhmm}-{end_time_hhmm})"
        desc_parts = [part for part in [entry_data.get('jira_id'), entry_data.get('comment'), time_part] if part]
        return " ".join(desc_parts), time_part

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
    def _worklog_fields(work_date: date, entry_data: Dict[str, Any], time_part: str) -> Dict[str, Any]:
        """What Synk writes to a JIRA worklog for an entry: duration, comment with the time part, local start."""
        start_dt = datetime.strptime(entry_data['start_time'], "%H:%M")
        return {
            "timeSpentSeconds": int(entry_data["duration_hours"] * 3600),
            "comment": f"{entry_data.get('comment', '')} {time_part}".strip(),
            "started": datetime.combine(work_date, start_dt.time()).astimezone(),
        }

    def save_entry(self, work_date: date, entry_data: Dict[str, Any]):
        """Saves the time entry to Moco and JIRA."""
        description, time_part = self.entry_description(entry_data)

        # Save to Moco
        moco_post(self.moco_session, self.moco_subdomain, "activities",
                  data=self._moco_payload(work_date, entry_data, description))

        # Save to JIRA
        if entry_data.get("jira_issue"):
            try:
                jira_client = entry_data["jira_client"]
                jira_client.add_worklog(issue=entry_data["jira_issue"], **self._worklog_fields(work_date, entry_data, time_part))
            except JIRAError as e:
                # Re-raise as a SynkError to be caught by the main loop
                raise SynkError(f"Failed to add JIRA worklog: {e.text}") from e

    # --- Changing and deleting entries ---

    def get_activity(self, activity_id: int) -> Dict[str, Any]:
        """Fetches one Moco entry by id."""
        return moco_get(self.moco_session, self.moco_subdomain, f"activities/{int(activity_id)}")

    def find_jira_worklog(self, jira_key: str, work_date: date, start_time: str, end_time: Optional[str] = None):
        """
        Finds the worklog Synk added for an entry: logged by you on jira_key, starting at
        work_date + start_time (local time). If several match, only the one whose comment has the
        entry's time part, e.g. "(0900-1000)", counts. Returns None if there is none or it is ambiguous.
        """
        instance = self._jira_instance(jira_key)
        if not instance:
            return None
        client = instance['client']
        me = client.myself() or {}
        my_ids = {me.get(k) for k in ('accountId', 'name', 'key')} - {None}
        expected = datetime.combine(work_date, datetime.strptime(start_time, "%H:%M").time())

        candidates = []
        for worklog in client.worklogs(jira_key):
            raw = getattr(worklog, 'raw', None) or {}
            author = raw.get('author') or {}
            if not my_ids & {author.get(k) for k in ('accountId', 'name', 'key')}:
                continue
            try:
                started = datetime.strptime(raw.get('started') or '', "%Y-%m-%dT%H:%M:%S.%f%z")
            except ValueError:
                continue
            if started.astimezone().replace(tzinfo=None, second=0, microsecond=0) == expected:
                candidates.append(worklog)

        if len(candidates) > 1 and end_time:
            time_part = f"({start_time.replace(':', '')}-{end_time.replace(':', '')})"
            candidates = [w for w in candidates if time_part in str((w.raw or {}).get('comment') or '')]
        return candidates[0] if len(candidates) == 1 else None

    def _previous_worklog(self, work_date: date, previous: Dict[str, Any], warnings: List[str]):
        """The JIRA worklog of the entry as it was before the change, or None (with a warning why)."""
        old_key = previous.get('jira_id')
        if not old_key:
            return None
        if not self._jira_instance(old_key):
            warnings.append(f"No JIRA instance is configured for {old_key}; check its worklog in JIRA yourself.")
            return None
        if not previous.get('start_time'):
            warnings.append(f"This entry had no start time, so its worklog on {old_key} can't be found; check it in JIRA yourself.")
            return None
        try:
            worklog = self.find_jira_worklog(old_key, work_date, previous['start_time'], previous.get('end_time'))
        except (JIRAError, requests.exceptions.RequestException) as e:
            warnings.append(f"Could not read the worklogs of {old_key}: {getattr(e, 'text', None) or e}")
            return None
        if worklog is None:
            warnings.append(f"Could not find your worklog on {old_key} starting at {previous['start_time']}; check it in JIRA yourself.")
        return worklog

    def update_entry(self, work_date: date, activity_id: int, entry_data: Dict[str, Any],
                     previous: Dict[str, Any]) -> Dict[str, List[str]]:
        """
        Changes an existing Moco entry and keeps its JIRA worklog in step.

        previous describes the entry before the change: its jira_id, start_time and end_time
        (as parsed from its Moco description). The worklog is updated in place if the ticket stays
        the same, or moved (deleted on the old ticket, added on the new one) if it changes.
        A worklog that can't be found is never added a second time, to avoid double booking.

        Moco errors raise SynkError. JIRA problems don't undo the Moco change: they are returned
        as warnings, next to notes on what was done in JIRA.
        """
        description, time_part = self.entry_description(entry_data)
        moco_put(self.moco_session, self.moco_subdomain, f"activities/{int(activity_id)}",
                 data=self._moco_payload(work_date, entry_data, description))

        notes: List[str] = []
        warnings: List[str] = []
        old_key = (previous.get('jira_id') or '').upper() or None
        new_key = entry_data.get('jira_id')
        worklog = self._previous_worklog(work_date, previous, warnings)
        fields = self._worklog_fields(work_date, entry_data, time_part) if new_key else None

        if new_key and old_key == new_key.upper():
            if worklog is not None:
                try:
                    worklog.update(fields={**fields, "started": fields["started"].strftime("%Y-%m-%dT%H:%M:%S.000%z")})
                    notes.append(f"JIRA worklog on {new_key} updated")
                except (JIRAError, requests.exceptions.RequestException) as e:
                    warnings.append(f"Could not update the worklog on {new_key}: {getattr(e, 'text', None) or e}")
            return {"notes": notes, "warnings": warnings}

        if worklog is not None:
            try:
                worklog.delete()
                notes.append(f"JIRA worklog on {old_key} removed")
            except (JIRAError, requests.exceptions.RequestException) as e:
                warnings.append(f"Could not remove the worklog on {old_key}: {getattr(e, 'text', None) or e}")
        if new_key and entry_data.get("jira_issue"):
            try:
                entry_data["jira_client"].add_worklog(issue=entry_data["jira_issue"], **fields)
                notes.append(f"JIRA worklog added on {new_key}")
            except JIRAError as e:
                warnings.append(f"Could not add the worklog on {new_key}: {e.text}")
        return {"notes": notes, "warnings": warnings}

    def delete_entry(self, work_date: date, activity_id: int, previous: Dict[str, Any]) -> Dict[str, List[str]]:
        """Deletes a Moco entry and the JIRA worklog Synk added for it (see update_entry for previous)."""
        moco_delete(self.moco_session, self.moco_subdomain, f"activities/{int(activity_id)}")
        notes: List[str] = []
        warnings: List[str] = []
        worklog = self._previous_worklog(work_date, previous, warnings)
        if worklog is not None:
            try:
                worklog.delete()
                notes.append(f"JIRA worklog on {previous['jira_id']} removed")
            except (JIRAError, requests.exceptions.RequestException) as e:
                warnings.append(f"Could not remove the worklog on {previous['jira_id']}: {getattr(e, 'text', None) or e}")
        return {"notes": notes, "warnings": warnings}