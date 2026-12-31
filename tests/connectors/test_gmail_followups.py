"""Tests for the Gmail follow-up check."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from openjarvis.connectors import gmail_followups as gf

NOW = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)
ME = "owner@studio.example"


def msg(sender, days_ago, *, to=ME, labels=("INBOX",), **headers):
    fields = {"From": sender, "To": to, "Subject": "Website quote"}
    fields.update({k.replace("_", "-"): v for k, v in headers.items()})
    sent = NOW - timedelta(days=days_ago)
    return {
        "id": f"m{days_ago}",
        "internalDate": str(int(sent.timestamp() * 1000)),
        "labelIds": list(labels),
        "payload": {"headers": [{"name": k, "value": v} for k, v in fields.items()]},
    }


def mine(days_ago, to="Ann Lee <ann@client.example>", **kwargs):
    return msg(ME, days_ago, to=to, labels=("SENT",), **kwargs)


ANN = "Ann Lee <ann@client.example>"


@pytest.fixture
def check(monkeypatch):
    """Run the check over the given conversations, one list of messages each."""

    def run(*threads, **kwargs):
        data = {f"t{i}": list(t) for i, t in enumerate(threads)}
        monkeypatch.setattr(
            gf, "call_with_refresh", lambda fn, _p, *a, **k: fn(*a, **k)
        )
        monkeypatch.setattr(gf, "_api_profile", lambda: {"emailAddress": ME})
        monkeypatch.setattr(
            gf,
            "_api_list_threads",
            lambda *, query, page_token="": {"threads": [{"id": t} for t in data]},
        )
        monkeypatch.setattr(
            gf, "_api_get_thread", lambda t: {"id": t, "messages": data[t]}
        )
        return gf.check_followups("creds.json", now=NOW, **kwargs)

    return run


def kinds(report):
    return [i.kind for i in report.items]


def test_unanswered_email_needs_a_reply(check):
    report = check([mine(3), msg(ANN, 1)])
    (item,) = report.items
    assert item.kind == gf.NEEDS_REPLY
    assert (item.contact, item.address) == ("Ann Lee", "ann@client.example")
    assert item.days_waiting == 1.0


def test_answered_email_is_not_listed_until_it_goes_quiet(check):
    assert kinds(check([msg(ANN, 3), mine(2.9)])) == []
    report = check([msg(ANN, 9), mine(4)])
    assert kinds(report) == [gf.GONE_QUIET]
    assert report.items[0].contact == "Ann Lee"


def test_thread_order_does_not_matter(check):
    assert kinds(check([msg(ANN, 1), mine(5)])) == [gf.NEEDS_REPLY]


@pytest.mark.parametrize(
    "message",
    [
        msg("News <news@shop.example>", 1, List_Unsubscribe="<mailto:x@shop.example>"),
        msg("no-reply@bank.example", 1),
        msg("notifications+abc@tool.example", 1),
        msg("Sam <sam@studio.example>", 1),
        msg(ANN, 1, labels=("SPAM",)),
    ],
)
def test_mail_that_needs_no_answer_is_ignored(check, message):
    assert kinds(check([message])) == []


def test_out_of_office_does_not_count_as_an_answer(check):
    thread = [mine(5), msg(ANN, 4.9, Auto_Submitted="auto-replied")]
    assert kinds(check(thread)) == [gf.GONE_QUIET]


def test_own_vacation_responder_does_not_count_as_an_answer(check):
    thread = [msg(ANN, 2), mine(1.9, Auto_Submitted="auto-replied")]
    assert kinds(check(thread)) == [gf.NEEDS_REPLY]


def test_draft_does_not_count_as_an_answer(check):
    thread = [msg(ANN, 2), msg(ME, 1, to=ANN, labels=("DRAFT",))]
    assert kinds(check(thread)) == [gf.NEEDS_REPLY]


def test_bounce_is_listed_right_away_unless_resent(check):
    bounce = msg(
        "Mail <mailer-daemon@googlemail.com>", 0.1, Auto_Submitted="auto-replied"
    )
    assert kinds(check([mine(0.2), bounce])) == [gf.NOT_DELIVERED]
    assert kinds(check([mine(0.2), bounce, mine(0.05)])) == []


def test_colleagues_at_a_public_domain_are_contacts(monkeypatch, check):
    monkeypatch.setattr(gf, "_PUBLIC_DOMAINS", {"studio.example"})
    assert kinds(check([msg("Sam <sam@studio.example>", 1)])) == [gf.NEEDS_REPLY]


def test_skip_and_reply_after(check):
    thread = [msg(ANN, 0.5)]
    assert kinds(check(thread, skip=["client.example"])) == []
    assert kinds(check(thread, skip=["ANN@client.example"])) == []
    assert kinds(check(thread, reply_after_hours=24)) == []


def test_done_hides_until_a_new_message(check, tmp_path):
    path = tmp_path / "done.json"
    gf.mark_done(path, check([msg(ANN, 2)]).items)
    assert kinds(check([msg(ANN, 2)], done=gf.load_done(path))) == []
    newer = [msg(ANN, 2), msg(ANN, 1)]
    assert kinds(check(newer, done=gf.load_done(path))) == [gf.NEEDS_REPLY]


def test_reports_when_the_limit_was_hit(check):
    threads = [[msg(ANN, 1)], [msg(ANN, 2)]]
    assert not check(*threads, max_threads=2).truncated
    report = check(*threads, max_threads=1)
    assert report.truncated and report.threads_checked == 1


def test_never_requests_message_bodies(monkeypatch):
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {}

    monkeypatch.setattr(
        gf, "_gmail_get", lambda url, token, params: calls.append(params) or Response()
    )
    gf._api_get_thread("token", "t1")
    assert calls[0]["format"] == "metadata"
