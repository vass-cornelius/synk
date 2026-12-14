"""
The contract between Synk and the systems it books time to next to Moco (see docs/design/connectors.md).

Moco stays the source of truth: every entry is written there first. A connector then mirrors the entry
into its own system. It asks for its own fields per entry (a JIRA ticket, a Vertec phase, ...), and the
terminal tool and the desktop app render those fields from the descriptions below, without knowing the
connector.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from datetime import date
from typing import Any, Dict, List, Mapping, Optional, Tuple

from errors import SynkError


@dataclass
class SettingField:
    """One setting of a connector, e.g. a server URL or an API token. Stored in .env (see Connector.env_key)."""
    name: str
    label: str
    kind: str = "text"                    # text | url | email | secret (never sent back to the form)
    env: str = ""                         # the .env name part; defaults to the name in capitals
    placeholder: str = ""
    required: bool = True
    uppercase: bool = False
    hint: str = ""

    @property
    def env_name(self) -> str:
        return self.env or self.name.upper()

    def to_dict(self) -> Dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if k != "env"}


@dataclass
class SettingsForm:
    """
    How a connector is set up, for the settings form. A repeatable form holds several named sets, e.g. one
    per JIRA instance: each has a name (letters, digits, _) besides the fields.
    """
    fields: List[SettingField]
    description: str = ""
    repeatable: bool = False
    item_label: str = "instance"          # "Add instance", "Remove instance"
    name_placeholder: str = "work"

    def to_dict(self) -> Dict[str, Any]:
        return {**asdict(self), "fields": [f.to_dict() for f in self.fields]}


SECRET_KINDS = {"secret"}
ITEM_NAME_RE = re.compile(r"[^A-Za-z0-9_]")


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

    # -- settings ------------------------------------------------------------------
    #
    # A connector declares its settings with settings_form(). The base class stores them in .env:
    #   single:     <ID>_<FIELD>                    e.g. VERTEC_API_TOKEN
    #   repeatable: <ID>_INSTANCES="a,b" and <ID>_<NAME>_<FIELD>   e.g. JIRA_WORK_API_TOKEN
    # load_settings() reads them back for from_env(); read_settings() and settings_updates() serve the
    # settings form. Secrets never leave .env: the form only learns whether one is set.

    @classmethod
    def settings_form(cls) -> Optional[SettingsForm]:
        """The connector's settings, or None if it has none."""
        return None

    @classmethod
    def env_key(cls, setting: SettingField, item: Optional[str] = None) -> str:
        middle = f"{item.upper()}_" if item else ""
        return f"{cls.id.upper()}_{middle}{setting.env_name}"

    @classmethod
    def instances_key(cls) -> str:
        return f"{cls.id.upper()}_INSTANCES"

    @classmethod
    def _item_names(cls, env: Mapping[str, str]) -> List[str]:
        return [n.strip() for n in (env.get(cls.instances_key()) or "").split(",") if n.strip()]

    @classmethod
    def _read_item(cls, env: Mapping[str, str], item: Optional[str]) -> Dict[str, str]:
        out = {}
        for setting in cls.settings_form().fields:
            value = (env.get(cls.env_key(setting, item)) or "").strip()
            out[setting.name] = value.upper() if setting.uppercase else value
        return out

    @classmethod
    def load_settings(cls, env: Mapping[str, str]) -> Any:
        """
        The settings from env, secrets included: a list of dicts (with "name") for a repeatable form, else a
        dict, or None if nothing is set up. Raises SynkError if a required setting is missing.
        """
        form = cls.settings_form()
        if form is None:
            return None
        if form.repeatable:
            items = []
            for name in cls._item_names(env):
                values = cls._read_item(env, name)
                if any(not values[f.name] for f in form.fields if f.required):
                    raise SynkError(f"Missing configuration for {cls.name} {form.item_label} '{name}'. Check your .env file.")
                items.append({"name": name, **values})
            return items or None
        values = cls._read_item(env, None)
        if not any(values.values()):
            return None
        missing = [f.label for f in form.fields if f.required and not values[f.name]]
        if missing:
            raise SynkError(f"Missing configuration for {cls.name}: {', '.join(missing)}. Check your .env file.")
        return values

    @classmethod
    def settings_keys(cls, env: Mapping[str, str]) -> List[str]:
        """The .env keys of this connector's settings that are in env: what removing the connector deletes."""
        form = cls.settings_form()
        if form is None:
            return []
        if form.repeatable:
            keys = [cls.instances_key()] + [cls.env_key(f, name) for name in cls._item_names(env) for f in form.fields]
        else:
            keys = [cls.env_key(f) for f in form.fields]
        return [k for k in keys if k in env]

    @classmethod
    def is_configured(cls, env: Mapping[str, str]) -> bool:
        """Whether the connector is set up in env, i.e. in use. Only set-up connectors are connected and shown."""
        form = cls.settings_form()
        if form is None:
            return False
        if form.repeatable:
            return bool(cls._item_names(env))
        return any((env.get(cls.env_key(f)) or "").strip() for f in form.fields)

    @classmethod
    def read_settings(cls, env: Mapping[str, str]) -> Any:
        """The settings for the form: like load_settings, but each secret is replaced by "<name>_set": bool."""
        form = cls.settings_form()
        if form is None:
            return None

        def masked(item: Optional[str]) -> Dict[str, Any]:
            out: Dict[str, Any] = {}
            for setting in form.fields:
                value = (env.get(cls.env_key(setting, item)) or "").strip()
                if setting.kind in SECRET_KINDS:
                    out[f"{setting.name}_set"] = bool(value)
                else:
                    out[setting.name] = value
            return out

        if form.repeatable:
            return [{"name": name, **masked(name)} for name in cls._item_names(env)]
        return masked(None)

    @classmethod
    def form_is_empty(cls, data: Any) -> bool:
        """Whether the form was sent without any value: the user doesn't use this connector."""
        form = cls.settings_form()
        if form is None or form.repeatable:
            return not data
        return not any(str(v or "").strip() for v in (data or {}).values())

    @classmethod
    def settings_updates(cls, data: Any, current: Mapping[str, str]) -> Dict[str, str]:
        """
        The .env updates for what the form sent. An empty secret keeps the saved one. A form left empty
        (form_is_empty) gives no updates: the caller removes the connector's keys (settings_keys).
        Raises ValueError with a message for the user.
        """
        form = cls.settings_form()
        if form is None:
            return {}

        def item_updates(values: Mapping[str, Any], item: Optional[str], who: str) -> Dict[str, str]:
            updates = {}
            for setting in form.fields:
                key = cls.env_key(setting, item)
                value = str(values.get(setting.name) or "").strip()
                if setting.uppercase:
                    value = value.upper()
                if setting.kind in SECRET_KINDS and not value:
                    if setting.required and not current.get(key):
                        raise ValueError(f"{who}: {setting.label} is required.")
                    continue  # keep the saved secret
                if setting.required and not value:
                    raise ValueError(f"{who}: {setting.label} is required.")
                updates[key] = value
            return updates

        if cls.form_is_empty(data):
            return {}
        if not form.repeatable:
            return item_updates(data, None, cls.name)

        updates: Dict[str, str] = {}
        names: List[str] = []
        for values in data or []:
            name = ITEM_NAME_RE.sub("", str(values.get("name") or "")).strip()
            if not name:
                raise ValueError(f"Every {cls.name} {form.item_label} needs a short name (letters, digits, _).")
            if name.upper() in (n.upper() for n in names):
                raise ValueError(f"Duplicate {cls.name} {form.item_label} name '{name}'.")
            names.append(name)
            updates.update(item_updates(values, name, f"{cls.name} '{name}'"))
        updates[cls.instances_key()] = ",".join(names)
        return updates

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

