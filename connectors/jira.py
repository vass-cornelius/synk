"""
JIRA: logs a worklog on the ticket entered for an entry.

The ticket key is the first word of the Moco description ("PROJ-1 Fix login (0900-1000)"), so the link
between a Moco entry and its worklog can always be read back from Moco: no local record is needed. The
worklog itself is found again by its author and start time (see find_worklog).

Several JIRA instances can be configured; a ticket goes to the instance whose project keys include its
prefix.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Dict, List, Mapping, Optional, Tuple

import requests
from requests.auth import HTTPBasicAuth
from jira import JIRA, JIRAError

from errors import SynkError
from connectors.base import Booking, Connector, Field, Option, SyncResult

KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]+-\d+)\b\s*")
KEY_PATTERN = r"^[A-Za-z][A-Za-z0-9]+-\d+$"
RECENT_JQL = 'assignee = currentUser() AND (status = "In Progress" OR updated >= -14d) ORDER BY updated DESC'
INSTANCE_NAME_RE = re.compile(r"[^A-Za-z0-9_]")


def search_jira_issues(jql, jira_server, auth, max_results=5):
    """Searches for JIRA issues using the REST API. Errors give an empty list."""
    url = f"{jira_server}/rest/api/3/search/jql"
    headers = {"Accept": "application/json"}
    params = {'jql': jql, 'maxResults': max_results, 'fields': 'summary'}
    try:
        response = requests.get(url, headers=headers, params=params, auth=auth)
        response.raise_for_status()
        return response.json().get('issues', [])
    except requests.exceptions.RequestException as e:
        print(f"JIRA search warning: {e}")
        return []


def _error_text(e: Exception) -> str:
    return getattr(e, 'text', None) or str(e)


def _instance_names(env: Mapping[str, str]) -> List[str]:
    return [n.strip() for n in (env.get("JIRA_INSTANCES") or "").split(",") if n.strip()]


class JiraConnector(Connector):
    id = "jira"
    name = "JIRA"

    def __init__(self, instances: Dict[str, Dict[str, Any]]):
        """instances: name -> {"name", "server", "email", "token", "keys", and once connected "client", "auth"}."""
        self.instances = instances

    # -- configuration ---------------------------------------------------------

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Optional["JiraConnector"]:
        instances = {}
        for name in _instance_names(env):
            prefix = f"JIRA_{name.upper()}_"
            server = env.get(f"{prefix}SERVER")
            email = env.get(f"{prefix}USER_EMAIL")
            token = env.get(f"{prefix}API_TOKEN")
            keys = [k.strip().upper() for k in (env.get(f"{prefix}PROJECT_KEYS") or "").split(",") if k.strip()]
            if not all([server, email, token, keys]):
                raise SynkError(f"Missing configuration for JIRA instance '{name}'. Check your .env file.")
            instances[name] = {"name": name, "server": server, "email": email, "token": token, "keys": keys}
        return cls(instances) if instances else None

    def connect(self) -> List[str]:
        messages = []
        for name, instance in self.instances.items():
            try:
                client = JIRA(server=instance["server"], basic_auth=(instance["email"], instance["token"]))
                client.myself()
            except JIRAError as e:
                raise SynkError(f"JIRA connection failed for '{name}': {e.text}") from e
            instance["client"] = client
            instance["auth"] = HTTPBasicAuth(instance["email"], instance["token"])
            messages.append(f"JIRA connection successful for '{name}'.")
        return messages

    def summary(self) -> str:
        return f"{len(self.instances)} JIRA"

    def detail(self) -> str:
        return f"JIRA: {', '.join(sorted(self.instances))}"

    @classmethod
    def read_settings(cls, env: Mapping[str, str]) -> List[Dict[str, Any]]:
        get = lambda k: env.get(k) or ""  # noqa: E731
        return [{
            "name": name,
            "server": get(f"JIRA_{name.upper()}_SERVER"),
            "email": get(f"JIRA_{name.upper()}_USER_EMAIL"),
            "token_set": bool(get(f"JIRA_{name.upper()}_API_TOKEN")),
            "keys": get(f"JIRA_{name.upper()}_PROJECT_KEYS"),
        } for name in _instance_names(env)]

    @classmethod
    def settings_updates(cls, data: Any, current: Mapping[str, str]) -> Dict[str, str]:
        updates: Dict[str, str] = {}
        names: List[str] = []
        for instance in data or []:
            name = INSTANCE_NAME_RE.sub("", str(instance.get("name") or "")).strip()
            if not name:
                raise ValueError("Every JIRA instance needs a short name (letters, digits, _).")
            if name.upper() in (n.upper() for n in names):
                raise ValueError(f"Duplicate JIRA instance name '{name}'.")
            names.append(name)
            prefix = f"JIRA_{name.upper()}_"
            for field_name, key in (("server", "SERVER"), ("email", "USER_EMAIL")):
                value = str(instance.get(field_name) or "").strip()
                if not value:
                    raise ValueError(f"JIRA '{name}': {field_name} is required.")
                updates[prefix + key] = value
            updates[prefix + "PROJECT_KEYS"] = str(instance.get("keys") or "").strip().upper()
            token = str(instance.get("token") or "").strip()
            if token:
                updates[prefix + "API_TOKEN"] = token
            elif not current.get(prefix + "API_TOKEN"):
                raise ValueError(f"JIRA '{name}': API token is required.")
        updates["JIRA_INSTANCES"] = ",".join(names)
        return updates

    # -- per entry ---------------------------------------------------------------

    def fields(self, project: Optional[Dict[str, Any]] = None) -> List[Field]:
        return [Field(
            name="jira_key", label="JIRA ticket", placeholder="PROJ-123", uppercase=True,
            pattern=KEY_PATTERN, pattern_hint="Use the format PROJ-123.",
            checkable=True, has_options=True, options_label="Recent",
            options_empty="No in-progress or recently updated tickets assigned to you.",
        )]

    def instance_for(self, key: str) -> Optional[Dict[str, Any]]:
        """The configured JIRA instance whose project keys include the ticket's prefix."""
        prefix = key.split('-')[0].upper()
        return next((i for i in self.instances.values() if prefix in i['keys']), None)

    def options(self, field_name: str, project: Optional[Dict[str, Any]] = None) -> List[Option]:
        """Tickets assigned to you that are in progress or were updated recently, across all instances."""
        found = []
        for name, instance in self.instances.items():
            for issue in search_jira_issues(RECENT_JQL, instance['server'], instance['auth'], max_results=5):
                found.append(Option(value=issue['key'], label=issue.get('fields', {}).get('summary', ''), group=name))
        return found

    def check(self, field_name: str, value: str) -> Option:
        """Looks the ticket up; returns its key and summary."""
        key = value.strip().upper()
        instance = self.instance_for(key)
        if not instance:
            raise SynkError(f"No JIRA instance configured for project key '{key.split('-')[0]}'. Check your .env file.")
        results = search_jira_issues(f'key = "{key}"', instance['server'], instance['auth'], max_results=1)
        if not results:
            raise SynkError(f"JIRA ticket '{key}' not found.")
        return Option(value=results[0]['key'], label=results[0]['fields']['summary'], group=instance['name'])

    # -- descriptions ----------------------------------------------------------

    @classmethod
    def description_prefix(cls, values: Optional[Mapping[str, Any]]) -> str:
        return str((values or {}).get("jira_key") or "").strip().upper()

    @classmethod
    def split_description(cls, text: str) -> Tuple[Optional[Dict[str, Any]], str]:
        match = KEY_RE.match(text or "")
        if not match:
            return None, text
        return {"jira_key": match.group(1).upper()}, text[match.end():]

    @classmethod
    def label(cls, values: Mapping[str, Any]) -> str:
        return values.get("jira_key", "")

    @classmethod
    def undo_note(cls, values: Mapping[str, Any]) -> str:
        return f"{values.get('jira_key')} worklog"

    # -- worklogs ----------------------------------------------------------------

    @staticmethod
    def worklog_fields(booking: Booking) -> Dict[str, Any]:
        """What Synk writes to a JIRA worklog for an entry: duration, comment with the time part, local start."""
        start_dt = datetime.strptime(booking.start_time, "%H:%M")
        return {
            "timeSpentSeconds": int(booking.hours * 3600),
            "comment": f"{booking.comment or ''} {booking.time_part}".strip(),
            "started": datetime.combine(booking.work_date, start_dt.time()).astimezone(),
        }

    def find_worklog(self, key: str, work_date: date, start_time: str, end_time: Optional[str] = None):
        """
        Finds the worklog Synk added for an entry: logged by you on key, starting at work_date +
        start_time (local time). If several match, only the one whose comment has the entry's time part,
        e.g. "(0900-1000)", counts. Returns None if there is none or it is ambiguous.
        """
        instance = self.instance_for(key)
        if not instance:
            return None
        client = instance['client']
        me = client.myself() or {}
        my_ids = {me.get(k) for k in ('accountId', 'name', 'key')} - {None}
        expected = datetime.combine(work_date, datetime.strptime(start_time, "%H:%M").time())

        candidates = []
        for worklog in client.worklogs(key):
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

    def _previous_worklog(self, previous: Booking, key: str, result: SyncResult):
        """The worklog of the entry as it was before the change, or None (with a warning why)."""
        if not self.instance_for(key):
            result.warnings.append(f"No JIRA instance is configured for {key}; check its worklog in JIRA yourself.")
            return None
        if not previous.start_time:
            result.warnings.append(f"This entry had no start time, so its worklog on {key} can't be found; check it in JIRA yourself.")
            return None
        try:
            worklog = self.find_worklog(key, previous.work_date, previous.start_time, previous.end_time)
        except (JIRAError, requests.exceptions.RequestException) as e:
            result.warnings.append(f"Could not read the worklogs of {key}: {_error_text(e)}")
            return None
        if worklog is None:
            result.warnings.append(f"Could not find your worklog on {key} starting at {previous.start_time}; check it in JIRA yourself.")
        return worklog

    def _add(self, booking: Booking, key: str, result: SyncResult, note: str) -> None:
        instance = self.instance_for(key)
        if not instance:
            result.warnings.append(f"No JIRA instance is configured for {key}; no worklog was added.")
            return
        try:
            instance['client'].add_worklog(issue=key, **self.worklog_fields(booking))
            result.notes.append(note)
        except (JIRAError, requests.exceptions.RequestException) as e:
            result.warnings.append(f"Could not add the worklog on {key}: {_error_text(e)}")

    def create(self, booking: Booking, values: Dict[str, Any]) -> SyncResult:
        result = SyncResult()
        key = values["jira_key"]
        self._add(booking, key, result, f"JIRA worklog added on {key}")
        return result

    def update(self, booking: Booking, values: Optional[Dict[str, Any]],
               previous: Booking, previous_values: Optional[Dict[str, Any]]) -> SyncResult:
        """
        The worklog is updated in place if the ticket stays the same, or moved (deleted on the old
        ticket, added on the new one) if it changes. A worklog that can't be found is never added a
        second time, to avoid double booking.
        """
        result = SyncResult()
        old_key = ((previous_values or {}).get('jira_key') or '').upper() or None
        new_key = ((values or {}).get('jira_key') or '').upper() or None
        worklog = self._previous_worklog(previous, old_key, result) if old_key else None

        if new_key and old_key == new_key:
            if worklog is not None:
                fields = self.worklog_fields(booking)
                try:
                    worklog.update(fields={**fields, "started": fields["started"].strftime("%Y-%m-%dT%H:%M:%S.000%z")})
                    result.notes.append(f"JIRA worklog on {new_key} updated")
                except (JIRAError, requests.exceptions.RequestException) as e:
                    result.warnings.append(f"Could not update the worklog on {new_key}: {_error_text(e)}")
            return result

        if worklog is not None:
            try:
                worklog.delete()
                result.notes.append(f"JIRA worklog on {old_key} removed")
            except (JIRAError, requests.exceptions.RequestException) as e:
                result.warnings.append(f"Could not remove the worklog on {old_key}: {_error_text(e)}")
        if new_key:
            self._add(booking, new_key, result, f"JIRA worklog added on {new_key}")
        return result

    def delete(self, previous: Booking, previous_values: Dict[str, Any]) -> SyncResult:
        result = SyncResult()
        key = previous_values['jira_key']
        worklog = self._previous_worklog(previous, key, result)
        if worklog is not None:
            try:
                worklog.delete()
                result.notes.append(f"JIRA worklog on {key} removed")
            except (JIRAError, requests.exceptions.RequestException) as e:
                result.warnings.append(f"Could not remove the worklog on {key}: {_error_text(e)}")
        return result
