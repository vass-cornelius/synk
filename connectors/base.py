"""
The contract between Synk and the systems it books time to next to Moco (see docs/design/connectors.md).

Moco stays the source of truth: every entry is written there first. A connector then mirrors the entry
into its own system. It asks for its own fields per entry (a JIRA ticket, a Vertec phase, ...), and the
terminal tool and the desktop app render those fields from the descriptions below, without knowing the
connector.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date
from typing import Any, Dict, List, Mapping, Optional, Tuple

from errors import SynkError


@dataclass
class Field:
    """One value a connector asks for per entry. Only free text with an optional check and list exists so far."""
    name: str
    label: str
    placeholder: str = ""
    optional: bool = True
    uppercase: bool = False
    pattern: Optional[str] = None        # a regex the value must match before it is checked
    pattern_hint: str = ""                # shown when it doesn't
    checkable: bool = False              # check() can look the value up, e.g. to show a ticket's summary
    has_options: bool = False            # options() can list values to pick from, e.g. recent tickets
    options_label: str = "Recent"
    options_empty: str = "Nothing to pick from."

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Option:
    """A value to pick or a checked value: the value itself, a label (e.g. a summary) and a group."""
    value: str
    label: str = ""
    group: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Booking:
    """What a connector needs to know about an entry, as written to Moco (or as it was before a change)."""
    work_date: date
    start_time: Optional[str]
    end_time: Optional[str]
    hours: float
    comment: str = ""
    project: Optional[Dict[str, Any]] = None
    task: Optional[Dict[str, Any]] = None

    @property
    def time_part(self) -> str:
        """The "(0900-1000)" part Synk adds to descriptions."""
        return f"({(self.start_time or 'N/A').replace(':', '')}-{(self.end_time or 'N/A').replace(':', '')})"


@dataclass
class SyncResult:
    """What a connector did: notes for the user, and warnings for anything they should check themselves."""
    notes: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def extend(self, other: "SyncResult") -> None:
        self.notes.extend(other.notes)
        self.warnings.extend(other.warnings)


class Connector:
    """
    Base class of all connectors. A connector instance is configured and connected; class methods work
    without a configuration, e.g. to read a connector's values back from a Moco description.

    Values are a plain dict per connector, e.g. {"jira_key": "PROJ-1"}. An entry carries them as
    links: {connector id: values}.
    """
    id: str = ""
    name: str = ""

    # -- configuration ---------------------------------------------------------

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Optional["Connector"]:
        """The connector configured in .env, or None if it isn't set up. Raises SynkError if it is set up wrongly."""
        raise NotImplementedError

    def connect(self) -> List[str]:
        """Checks the connection. Returns messages on what was checked; raises SynkError if it fails."""
        return []

    def summary(self) -> str:
        """A short label for the connection status, e.g. "2 JIRA"."""
        return self.name

    def detail(self) -> str:
        """A line with more detail for the connection status, e.g. "JIRA: work, client"."""
        return self.name

    @classmethod
    def read_settings(cls, env: Mapping[str, str]) -> Any:
        """The connector's settings for the settings form, without secrets."""
        return None

    @classmethod
    def settings_updates(cls, data: Any, current: Mapping[str, str]) -> Dict[str, str]:
        """The .env updates for settings sent by the form. Raises ValueError with a message for the user."""
        return {}

    # -- per entry ---------------------------------------------------------------

    def applies_to(self, project: Optional[Dict[str, Any]]) -> bool:
        """Whether entries on this Moco project are mirrored by this connector."""
        return True

    def fields(self, project: Optional[Dict[str, Any]] = None) -> List[Field]:
        return []

    def options(self, field_name: str, project: Optional[Dict[str, Any]] = None) -> List[Option]:
        return []

    def check(self, field_name: str, value: str) -> Option:
        """Looks a value up. Returns it normalized with a label; raises SynkError if it isn't valid."""
        return Option(value=value)

    def resolve(self, raw: Mapping[str, Any], project: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """
        Turns the values entered for an entry into the values to book, checking them. Returns None when
        nothing was entered (the entry isn't mirrored). Raises SynkError if a value isn't valid.
        """
        values = {}
        for f in self.fields(project):
            value = str(raw.get(f.name) or "").strip()
            if f.uppercase:
                value = value.upper()
            if not value:
                if not f.optional:
                    raise SynkError(f"{f.label} is required.")
                continue
            values[f.name] = self.check(f.name, value).value if f.checkable else value
        return values or None

    # -- descriptions ----------------------------------------------------------

    @classmethod
    def description_prefix(cls, values: Optional[Mapping[str, Any]]) -> str:
        """What this connector puts in front of the Moco description, e.g. the ticket key. Usually nothing."""
        return ""

    @classmethod
    def split_description(cls, text: str) -> Tuple[Optional[Dict[str, Any]], str]:
        """Reads this connector's values back from the front of a Moco description; returns them and the rest."""
        return None, text

    @classmethod
    def label(cls, values: Mapping[str, Any]) -> str:
        """A short label for an entry's link, e.g. "PROJ-1"."""
        return cls.name

    @classmethod
    def undo_note(cls, values: Mapping[str, Any]) -> str:
        """What deleting the entry also removes, e.g. "PROJ-1 worklog"."""
        return f"{cls.name} entry"

    # -- booking -----------------------------------------------------------------

    def create(self, booking: Booking, values: Dict[str, Any]) -> SyncResult:
        raise NotImplementedError

    def update(self, booking: Booking, values: Optional[Dict[str, Any]],
               previous: Booking, previous_values: Optional[Dict[str, Any]]) -> SyncResult:
        """
        Brings the mirrored entry in step after a change. values is None if the entry is no longer
        mirrored, previous_values is None if it wasn't before.
        """
        raise NotImplementedError

    def delete(self, previous: Booking, previous_values: Dict[str, Any]) -> SyncResult:
        raise NotImplementedError

