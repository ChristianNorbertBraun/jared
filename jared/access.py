"""The access report of Jared: which chat client may use which tool, and which credential stands behind them.

With an [access] section in config.toml the service writes the report as JSON into a directory at
every start, where an overview page of another service reads it. `python3 -m jared access` prints it.
The report itself (format, classes, what it may never contain) is agent_tool_base.access; this module
says what Jared holds.
"""
from __future__ import annotations

from agent_tool_base.access import CLASSES, SCHEMA, Credential, report, write

__all__ = ["CLASSES", "SCHEMA", "Credential", "credentials", "report", "write"]


def credentials(paths) -> list[Credential]:
    """What this service holds: the API token of the Paperless account it reads with."""
    return [Credential("paperless", "api-token", (paths.paperless_token,))]
