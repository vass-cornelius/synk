"""
Connectors: the systems Synk books time to next to Moco (see docs/design/connectors.md and base.py).

To add one, write a Connector subclass in its own module and list it in CONNECTORS.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Tuple

from connectors.base import Booking, Connector, Field, Option, SyncResult
from connectors.jira import JiraConnector

# In the order their fields are asked for and their prefixes appear in Moco descriptions.
CONNECTORS = [JiraConnector]

__all__ = ["Booking", "Connector", "Field", "Option", "SyncResult", "CONNECTORS",
           "from_env", "connector_class", "read_links", "description_prefixes"]


def from_env(env: Mapping[str, str]) -> List[Connector]:
    """The connectors configured in env, not yet connected."""
    return [c for c in (cls.from_env(env) for cls in CONNECTORS) if c is not None]


def connector_class(connector_id: str):
    return next((cls for cls in CONNECTORS if cls.id == connector_id), None)


def read_links(text: str) -> Tuple[Dict[str, Dict[str, Any]], str]:
    """
    Reads the connector values back from the front of a Moco description (without its time part).
    Returns {connector id: values} and the rest, i.e. the comment. Works without any configuration.
    """
    links: Dict[str, Dict[str, Any]] = {}
    rest = text or ""
    for cls in CONNECTORS:
        values, rest = cls.split_description(rest)
        if values:
            links[cls.id] = values
    return links, rest.strip()


def description_prefixes(links: Optional[Mapping[str, Mapping[str, Any]]]) -> List[str]:
    """What the connectors put in front of the Moco description for these links, in order."""
    links = links or {}
    return [p for p in (cls.description_prefix(links.get(cls.id)) for cls in CONNECTORS) if p]
