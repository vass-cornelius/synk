"""Errors shared by the core (logic.py) and the connectors."""


class SynkError(Exception):
    """Custom exception for application-specific errors to allow for graceful exit."""
    pass
