"""Tests for the second ("work") Google account."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from openjarvis.connectors import google_work, oauth
from openjarvis.connectors._stubs import Document
from openjarvis.connectors.google_work import (
    WORK_CONNECTORS,
    GCalendarWorkConnector,
    GmailWorkConnector,
    with_work_sources,
)


@pytest.fixture
def connectors_dir(tmp_path, monkeypatch):
    path = tmp_path / "connectors"
    path.mkdir()
    monkeypatch.setattr(google_work, "DEFAULT_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_CONNECTORS_DIR", path)
    monkeypatch.setattr(
        oauth, "_SHARED_GOOGLE_CREDENTIALS_PATH", str(path / "google.json")
    )
    return path


def _write(path, token):
    path.write_text(json.dumps({"access_token": token}))


def _doc(doc_id, source):
    return Document(
        doc_id=doc_id,
        source=source,
        source_id="abc",
        doc_type="x",
        content="",
        title="Standup",
        timestamp=datetime.now(timezone.utc),
        url="https://mail.google.com/mail/u/0/#all/abc",
    )


@pytest.mark.parametrize("connector_id", sorted(WORK_CONNECTORS))
def test_never_falls_back_to_the_personal_account(connectors_dir, connector_id):
    _write(connectors_dir / "google.json", "personal")
    connector = WORK_CONNECTORS[connector_id]()
    assert not connector.is_connected()

    _write(connectors_dir / f"{connector_id}.json", "work")
    assert connector.is_connected()

    connector.disconnect()
    assert (connectors_dir / "google.json").exists()


def test_work_sign_in_leaves_personal_tokens_alone(connectors_dir):
    personal = oauth.OAUTH_PROVIDERS["google"]
    for name in personal.credential_files:
        (connectors_dir / name).write_text(
            json.dumps(
                {"access_token": "personal", "client_id": "c", "client_secret": "s"}
            )
        )
    with (
        patch.object(oauth, "open_browser") as browser,
        patch.object(oauth, "_wait_for_callback_code", return_value="code"),
        patch.object(oauth, "_exchange_token", return_value={"access_token": "work"}),
    ):
        # No client credentials given: the primary OAuth client is reused.
        oauth.run_connector_oauth("gdrive_work")

    url = browser.call_args[0][0]
    assert "select_account" in url
    assert "gmail.modify" not in url
    for name in personal.credential_files:
        assert json.loads((connectors_dir / name).read_text())["access_token"] == (
            "personal"
        )
    assert all(cls().is_connected() for cls in WORK_CONNECTORS.values())


def test_shared_meeting_keeps_separate_ids(connectors_dir):
    with patch.object(
        google_work.GCalendarConnector,
        "sync",
        return_value=iter([_doc("gcalendar:evt1", "gcalendar")]),
    ):
        (doc,) = GCalendarWorkConnector().sync()
    assert (doc.source, doc.doc_id) == ("gcalendar_work", "gcalendar_work:evt1")


def test_work_mail_links_open_the_work_mailbox(connectors_dir):
    _write(connectors_dir / "gmail_work.json", "work")
    with (
        patch.object(
            google_work.GmailConnector,
            "sync",
            return_value=iter([_doc("gmail:abc", "gmail")]),
        ),
        patch.object(
            google_work,
            "_fetch_mailbox_address",
            return_value={"emailAddress": "me@work.example"},
        ),
    ):
        (doc,) = GmailWorkConnector().sync()
    assert doc.doc_id == "gmail_work:abc"
    assert doc.url == "https://mail.google.com/mail/?authuser=me%40work.example#all/abc"


def test_work_account_is_read_only(connectors_dir):
    with pytest.raises(PermissionError):
        GmailWorkConnector().delete_message("abc")
    with pytest.raises(PermissionError):
        GCalendarWorkConnector().accept_event("evt1")
    assert not any("modify" in s for s in oauth.OAUTH_PROVIDERS["google_work"].scopes)


def test_tool_names_do_not_clash(connectors_dir):
    for connector_id, cls in WORK_CONNECTORS.items():
        base = cls.__mro__[2]
        primary = {t.name for t in base().mcp_tools()}
        assert primary.isdisjoint(t.name for t in cls().mcp_tools()), connector_id


def test_sources_expand_only_when_work_is_connected(connectors_dir):
    assert with_work_sources(["gmail", "slack"]) == ["gmail", "slack"]
    _write(connectors_dir / "gmail_work.json", "work")
    assert with_work_sources(["gmail", "slack"]) == ["gmail", "gmail_work", "slack"]
    assert with_work_sources(["gmail", "gmail_work"]) == ["gmail", "gmail_work"]


def test_digest_labels_work_items():
    from openjarvis.tools.digest_collect import _CONNECTOR_TO_SECTION, _format_doc

    line = _format_doc("gmail_work", _doc("gmail_work:abc", "gmail_work"))
    assert line.startswith("[gmail_work id=gmail_work:abc]")
    line = _format_doc("google_tasks_work", _doc("x", "google_tasks_work"))
    assert line.startswith("[google_tasks_work]")
    assert _CONNECTOR_TO_SECTION["gcalendar_work"] == "CALENDAR"


def test_calendar_questions_cover_both_accounts():
    from openjarvis.connectors.hybrid_search import HybridSearch

    scope = HybridSearch._normalise_calendar_timeline_scope
    query = "what are my upcoming calendar events"
    assert scope(None, query, None, None)[1] == ["gcalendar", "gcalendar_work"]
    assert scope(None, query, None, ["gcalendar_work"])[1] == ["gcalendar_work"]
