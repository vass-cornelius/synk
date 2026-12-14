# Writing a connector

A connector books an entry in another system next to Moco: JIRA today, Vertec or SAP tomorrow. You write one
Python class. The terminal tool, the desktop app's entry form and its settings form pick it up from what the
class declares; neither needs a change.

The JIRA connector ([`connectors/jira.py`](../connectors/jira.py)) is the reference: copy from it. The contract
is [`connectors/base.py`](../connectors/base.py); the reasoning behind it is in
[the concept](design/connectors.md).

## How an entry flows

1. The user picks a project and task, and fills in your fields (e.g. a Vertec phase).
2. `resolve()` checks what they entered and returns the values to book, or `None` to skip your system.
3. Synk writes the entry to Moco. **Moco is the source of truth** and is always written first.
4. Synk calls your `create()`. Later, changing or deleting the entry calls `update()` or `delete()`.

What you return in a `SyncResult` is shown to the user: `notes` for what you did, `warnings` for anything they
should check themselves. A warning never undoes the Moco entry. An exception you let through becomes a
warning too, so a broken connector can't break booking, but catch the errors you expect and say what went
wrong in plain words.

## A minimal connector

```python
# connectors/example.py
from connectors.base import Booking, Connector, Field, SettingField, SettingsForm, SyncResult


class ExampleConnector(Connector):
    id = "example"            # also the .env prefix and the QUESTION_ORDER step
    name = "Example"

    def __init__(self, settings):
        self.settings = settings  # what load_settings() read: {"url": ..., "token": ...}

    # 1. Settings: declared once; the app renders them and stores them in .env.
    @classmethod
    def settings_form(cls):
        return SettingsForm(
            description="Books entries in Example. Create a token under Profile → API.",
            fields=[
                SettingField("url", "Server URL", kind="url", placeholder="https://example.com"),
                SettingField("token", "API token", kind="secret"),
            ],
        )

    @classmethod
    def from_env(cls, env):
        settings = cls.load_settings(env)   # None if not set up; SynkError if half set up
        return cls(settings) if settings else None

    def connect(self):
        ...  # check the connection; raise SynkError if it fails
        return ["Example connection successful."]

    # 2. Which projects it applies to, and what it asks per entry.
    def applies_to(self, project):
        return True

    def fields(self, project=None):
        return [Field(name="phase", label="Example phase", optional=False)]

    # 3. Booking.
    def create(self, booking: Booking, values):
        ...  # booking.work_date, start_time, end_time, hours, comment, project, task
        return SyncResult(notes=[f"Booked in Example ({values['phase']})"])

    def update(self, booking, values, previous, previous_values):
        ...
        return SyncResult()

    def delete(self, previous, previous_values):
        ...
        return SyncResult()
```

Then list it in [`connectors/__init__.py`](../connectors/__init__.py):

```python
CONNECTORS = [JiraConnector, ExampleConnector]
```

That's it: the settings view shows an "Example" panel, the entry form shows "Example phase" for the projects
it applies to, and the terminal tool asks for it after the task.

## How users choose their connectors

A connector is in use when it is set up, and only then. Synk connects only the connectors whose settings
are in `.env` (`is_configured()`), so someone who only needs JIRA sees only JIRA: in the entry form, in the
terminal tool and in the connection status.

In the app's settings, only connectors in use have a panel. The others are offered under "Add a connector".
"Remove" on a panel deletes the connector's settings from `.env` on save, tokens included. A single (not
repeatable) form left empty counts as removed too.

Within a connector in use, `applies_to(project)` decides per Moco project whether its fields are shown, and an
optional field left empty skips the entry for that system.

## Settings

`settings_form()` returns a `SettingsForm` of `SettingField`s. The base class does the rest:

| You declare | Synk does |
| --- | --- |
| `kind="secret"` | stores it, never sends it back to the form; an empty field keeps the saved value |
| `kind="url"` / `"email"` | the matching input type |
| `required=False` | marks the field optional; otherwise saving without it fails with a message |
| `uppercase=True` | stores the value in capitals |
| `repeatable=True` | several named sets, e.g. one per instance, with "Add" and "Remove" buttons |

They are stored in `.env` as `<ID>_<FIELD>` (e.g. `EXAMPLE_TOKEN`), or for a repeatable form as
`<ID>_INSTANCES="work,client"` and `<ID>_<NAME>_<FIELD>` (e.g. `JIRA_WORK_API_TOKEN`). Use `env=` on a field to
pick another name part, as JIRA does to keep its older names.

In `from_env()`, `load_settings(env)` gives you the values, secrets included: a dict, or for a repeatable form
a list of dicts with a `"name"`.

## Fields per entry

A `Field` is free text with optional extras, and the form and the terminal tool handle each of them:

| Attribute | Effect |
| --- | --- |
| `optional=False` | the entry can't be saved without it |
| `pattern`, `pattern_hint` | checked before anything else, with the hint as error |
| `checkable=True` | `check(field, value)` looks the value up; the form shows the returned `Option.label` |
| `has_options=True` | `options(field, project)` lists values to pick from ("Recent" in the app, `?` in the terminal) |
| `uppercase=True` | the value is put in capitals |

Return values as `Option(value, label, group)`. Raise `SynkError` with a message for the user when a value
isn't valid.

## Finding your booking again

To change or delete what you booked, you need to know it again later. Two ways:

- **Read it from Moco.** JIRA puts the ticket key in front of the Moco description (`description_prefix()`)
  and reads it back (`split_description()`), then finds its worklog by start time. Use this only for a value
  that belongs in the description.
- **Keep a record.** For values that don't (a Vertec phase, an SAP favourite), Synk will keep a local record
  of each entry's links. It isn't built yet: it comes with the first connector that needs it. Then your
  connector sets `result.ref` to the ID the system gave the booking, and gets it back in `previous_values`
  under `_ref` (keys starting with `_` are Synk's, so don't start a field id with one). The design is in
  [`design/connectors.md`](design/connectors.md#5-lokales-verknüpfungs-protokoll-geplant).

`label(values)` and `undo_note(values)` describe a link in the app, e.g. "PROJ-1" on the entry and
"Delete, with PROJ-1 worklog?".

## Tests

Test your connector on its own, with its HTTP calls mocked: see the JIRA tests in
[`test_logic.py`](../test_logic.py) (`jira_tracker`, `test_jira_*`). Run all tests with:

```bash
./venv/bin/python -m pytest test_logic.py app/tests
```
