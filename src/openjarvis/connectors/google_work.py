"""Second Google account ("work") alongside the primary Google sign-in.

Every primary Google connector gets a ``*_work`` twin (``gmail_work``,
``gcalendar_work``, ...) with its own credentials, sync checkpoint, and
knowledge source, so the two accounts never overwrite each other.

The twins request read-only scopes. Actions that change mail or calendars
(see ``proactive_tools``) stay limited to the primary account.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterator, List, Sequence, Type
from urllib.parse import quote

import httpx

from openjarvis.connectors._stubs import BaseConnector, Document
from openjarvis.connectors.gcalendar import GCalendarConnector
from openjarvis.connectors.gcontacts import GContactsConnector
from openjarvis.connectors.gdrive import GDriveConnector
from openjarvis.connectors.gmail import GmailConnector
from openjarvis.connectors.google_auth import GoogleAuthError, call_with_refresh
from openjarvis.connectors.google_tasks import GoogleTasksConnector
from openjarvis.connectors.oauth import (
    GOOGLE_READONLY_SCOPES,
    build_google_auth_url,
    load_tokens,
)
from openjarvis.core.config import DEFAULT_CONFIG_DIR
from openjarvis.core.registry import ConnectorRegistry
from openjarvis.tools._stubs import ToolSpec

logger = logging.getLogger(__name__)

WORK_SUFFIX = "_work"
_GMAIL_PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"


def base_source(source: str) -> str:
    """Return the primary connector id behind a work id (others unchanged)."""
    return source.removesuffix(WORK_SUFFIX) if source in WORK_CONNECTORS else source


def with_work_sources(sources: Sequence[str]) -> List[str]:
    """Add the connected work twin after each Google source in *sources*."""
    result: List[str] = []
    for source in sources:
        if source not in result:
            result.append(source)
        work_cls = WORK_CONNECTORS.get(f"{source}{WORK_SUFFIX}")
        if (
            work_cls is not None
            and work_cls.connector_id not in sources
            and work_cls().is_connected()
        ):
            result.append(work_cls.connector_id)
    return result


def _fetch_mailbox_address(token: str) -> Dict[str, Any]:
    resp = httpx.get(
        _GMAIL_PROFILE_URL,
        headers={"Authorization": f"Bearer {token}"},
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


class _WorkAccountMixin:
    """Point a Google connector at the work account's own credential file."""

    connector_id: str
    _credentials_path: Any

    def __init__(self, credentials_path: str = "") -> None:
        path = credentials_path or str(
            DEFAULT_CONFIG_DIR / "connectors" / f"{self.connector_id}.json"
        )
        super().__init__(credentials_path=path)
        # The base class falls back to the shared google.json, which holds the
        # *primary* account. Never let the work connector read that one.
        self._credentials_path = type(self._credentials_path)(path)

    def auth_url(self) -> str:
        tokens = load_tokens(str(self._credentials_path)) or {}
        return build_google_auth_url(
            client_id=tokens.get("client_id", ""), scopes=GOOGLE_READONLY_SCOPES
        )

    def sync(self, **kwargs: Any) -> Iterator[Document]:
        for doc in super().sync(**kwargs):  # type: ignore[misc]
            doc.source = self.connector_id
            # The same meeting or shared file has one id in both accounts, so
            # the prefix is what keeps the two copies apart.
            doc.doc_id = f"{self.connector_id}:{self._bare_id(doc.doc_id)}"
            yield doc

    @staticmethod
    def _bare_id(doc_id: str) -> str:
        return doc_id.split(":", 1)[-1].removeprefix("gtasks-")

    def mcp_tools(self) -> List[ToolSpec]:
        # Tool names must differ from the primary account's.
        tools = super().mcp_tools()  # type: ignore[misc]
        for tool in tools:
            tool.name = f"{tool.name}{WORK_SUFFIX}"
            tool.description = f"[Work account] {tool.description}"
        return tools


class GmailWorkConnector(_WorkAccountMixin, GmailConnector):
    connector_id = "gmail_work"
    display_name = "Gmail (work)"

    def sync(self, **kwargs: Any) -> Iterator[Document]:
        if not self.is_connected():
            return
        try:
            address = call_with_refresh(
                _fetch_mailbox_address, str(self._credentials_path)
            ).get("emailAddress", "")
        except (httpx.HTTPError, GoogleAuthError) as exc:
            logger.warning("Could not look up the work mailbox address: %s", exc)
            address = ""
        for doc in super().sync(**kwargs):
            # /u/0/ is whichever account signed in first, usually personal.
            doc.url = (
                f"https://mail.google.com/mail/?authuser={quote(address)}"
                f"#all/{doc.source_id}"
                if address
                else None
            )
            yield doc

    def delete_message(self, msg_id: str) -> None:
        raise PermissionError("The work Google account is connected read-only")

    def archive_message(self, msg_id: str) -> None:
        raise PermissionError("The work Google account is connected read-only")


class GCalendarWorkConnector(_WorkAccountMixin, GCalendarConnector):
    connector_id = "gcalendar_work"
    display_name = "Google Calendar (work)"

    def accept_event(self, event_id: str, calendar_id: str = "primary") -> None:
        raise PermissionError("The work Google account is connected read-only")

    def decline_event(self, event_id: str, calendar_id: str = "primary") -> None:
        raise PermissionError("The work Google account is connected read-only")


class GDriveWorkConnector(_WorkAccountMixin, GDriveConnector):
    connector_id = "gdrive_work"
    display_name = "Google Drive (work)"


class GContactsWorkConnector(_WorkAccountMixin, GContactsConnector):
    connector_id = "gcontacts_work"
    display_name = "Google Contacts (work)"


class GoogleTasksWorkConnector(_WorkAccountMixin, GoogleTasksConnector):
    connector_id = "google_tasks_work"
    display_name = "Google Tasks (work)"


WORK_CONNECTORS: Dict[str, Type[BaseConnector]] = {
    cls.connector_id: cls
    for cls in (
        GmailWorkConnector,
        GCalendarWorkConnector,
        GDriveWorkConnector,
        GContactsWorkConnector,
        GoogleTasksWorkConnector,
    )
}

for _connector_id, _cls in WORK_CONNECTORS.items():
    ConnectorRegistry.register(_connector_id)(_cls)


__all__ = ["WORK_CONNECTORS", "WORK_SUFFIX", "base_source", "with_work_sources"]
