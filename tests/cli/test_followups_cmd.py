"""Tests for ``jarvis followups``."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openjarvis.cli import cli, followups_cmd
from openjarvis.connectors import google_work, oauth
from openjarvis.connectors.gmail_followups import (
    NEEDS_REPLY,
    FollowUp,
    FollowUpReport,
)


@pytest.fixture
def home(tmp_path, monkeypatch):
    (tmp_path / "connectors").mkdir()
    monkeypatch.setattr(followups_cmd, "DEFAULT_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(google_work, "DEFAULT_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_CONNECTORS_DIR", tmp_path / "connectors")
    return tmp_path


def _report(subject="Quote"):
    item = FollowUp(
        kind=NEEDS_REPLY,
        thread_id="t1",
        last_message_id="m1",
        contact="Ann",
        address="ann@client.example",
        subject=subject,
        last_message_at=datetime(2026, 12, 29, tzinfo=timezone.utc),
        days_waiting=1.0,
        url="https://mail.google.com/mail/#all/t1",
    )
    return FollowUpReport(account="owner@studio.example", items=[item])


def _run(home, *args, report=None):
    (home / "connectors" / "gmail_work.json").write_text('{"access_token": "x"}')
    with patch.object(
        followups_cmd, "check_followups", return_value=report or _report()
    ):
        return CliRunner().invoke(cli, ["followups", *args])


def test_says_how_to_connect(home):
    result = CliRunner().invoke(cli, ["followups"])
    assert result.exit_code != 0
    assert "jarvis followups --connect" in result.output


def test_connect_asks_only_to_read_mail(home):
    with (
        patch.object(oauth, "open_browser") as browser,
        patch.object(oauth, "_wait_for_callback_code", return_value="code"),
        patch.object(oauth, "_exchange_token", return_value={"access_token": "a"}),
    ):
        result = CliRunner().invoke(
            cli, ["followups", "--connect"], input="client\nsecret-value\n"
        )
    assert result.exit_code == 0, result.output
    assert "secret-value" not in result.output
    url = browser.call_args[0][0]
    assert "gmail.readonly" in url
    for other in ("drive", "calendar", "contacts", "tasks", "gmail.modify"):
        assert other not in url
    saved = [p.name for p in (home / "connectors").iterdir()]
    assert saved == ["gmail_work.json"]


def test_lists_and_escapes_untrusted_subjects(home):
    result = _run(home, report=_report("[bold]Hi[/bold]\x1b[2J"))
    assert result.exit_code == 0, result.output
    assert "[bold]Hi[/bold]" in result.output
    assert "\x1b[2J" not in result.output


def test_done_hides_the_item(home):
    result = _run(home, "--done", "t1", "--json")
    assert json.loads(result.output)["items"] == []
    assert json.loads((home / "followups_done.json").read_text()) == {"t1": "m1"}


def test_done_rejects_unknown_ids(home):
    result = _run(home, "--done", "nope")
    assert result.exit_code != 0
    assert not (home / "followups_done.json").exists()
