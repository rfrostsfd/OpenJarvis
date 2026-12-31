"""Find email conversations that need a follow-up.

Reads Gmail live and only looks at message headers (sender, recipients,
subject, date). Message bodies are never requested, no language model is
involved, and nothing in the mailbox is changed.

A conversation lands in one of three groups, based on its latest message that
a person wrote:

``needs_reply``
    Someone outside the business wrote last.
``gone_quiet``
    The mailbox owner wrote last and nobody has answered for a while.
``not_delivered``
    The owner's latest message bounced.
"""

from __future__ import annotations

import email.utils
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import quote

from openjarvis.connectors.gmail import (
    _GMAIL_API_BASE,
    _extract_header,
    _gmail_get,
    _normalize_addresses,
    _raise_for_gmail_status,
)
from openjarvis.connectors.google_auth import call_with_refresh

NEEDS_REPLY = "needs_reply"
GONE_QUIET = "gone_quiet"
NOT_DELIVERED = "not_delivered"

_HEADERS = (
    "From",
    "To",
    "Cc",
    "Subject",
    "Auto-Submitted",
    "Precedence",
    "List-Id",
    "List-Unsubscribe",
)
_IGNORED_LABELS = {"DRAFT", "SPAM", "TRASH", "CHAT"}
_BOUNCE_SENDERS = ("mailer-daemon@", "postmaster@")
_AUTOMATED_SENDER = re.compile(
    r"^(no[-_.]?reply|do[-_.]?not[-_.]?reply|notifications?|alerts?|bounces?)"
    r"([-_.+].*)?@"
)
# Domains where a shared domain says nothing about being colleagues.
_PUBLIC_DOMAINS = {
    "aol.com",
    "gmail.com",
    "googlemail.com",
    "hotmail.com",
    "icloud.com",
    "live.com",
    "me.com",
    "msn.com",
    "outlook.com",
    "yahoo.com",
}


@dataclass
class FollowUp:
    """One conversation that needs attention."""

    kind: str
    thread_id: str
    last_message_id: str
    contact: str
    address: str
    subject: str
    last_message_at: datetime
    days_waiting: float
    url: str

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable copy."""
        return {**asdict(self), "last_message_at": self.last_message_at.isoformat()}


@dataclass
class FollowUpReport:
    """Result of one check."""

    account: str
    items: List[FollowUp] = field(default_factory=list)
    threads_checked: int = 0
    # True when the mailbox held more conversations than were checked.
    truncated: bool = False

    def of_kind(self, kind: str) -> List[FollowUp]:
        """Return the items of one kind, longest wait first."""
        return sorted(
            (i for i in self.items if i.kind == kind), key=lambda i: i.last_message_at
        )


# ---------------------------------------------------------------------------
# Gmail API (read-only; easy to patch in tests)
# ---------------------------------------------------------------------------


def _api_profile(token: str) -> Dict[str, Any]:
    resp = _gmail_get(f"{_GMAIL_API_BASE}/profile", token, {})
    _raise_for_gmail_status(resp)
    return resp.json()


def _api_list_threads(token: str, *, query: str, page_token: str = "") -> Dict:
    params = {"q": query, "maxResults": "100"}
    if page_token:
        params["pageToken"] = page_token
    resp = _gmail_get(f"{_GMAIL_API_BASE}/threads", token, params)
    _raise_for_gmail_status(resp)
    return resp.json()


def _api_get_thread(token: str, thread_id: str) -> Dict[str, Any]:
    params: Any = {"format": "metadata", "metadataHeaders": list(_HEADERS)}
    resp = _gmail_get(f"{_GMAIL_API_BASE}/threads/{thread_id}", token, params)
    _raise_for_gmail_status(resp)
    return resp.json()


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def _header(message: Dict[str, Any], name: str) -> str:
    return _extract_header(message.get("payload", {}).get("headers", []), name)


def _sender(message: Dict[str, Any]) -> str:
    addresses = _normalize_addresses(_header(message, "From"))
    return addresses[0] if addresses else ""


def _sent_at(message: Dict[str, Any]) -> datetime:
    # internalDate is Gmail's own receipt time; the Date header can be wrong.
    millis = int(message.get("internalDate", 0))
    return datetime.fromtimestamp(millis / 1000, tz=timezone.utc)


def _is_bounce(message: Dict[str, Any]) -> bool:
    return _sender(message).startswith(_BOUNCE_SENDERS)


def _is_auto_reply(message: Dict[str, Any]) -> bool:
    return _header(message, "Auto-Submitted").strip().lower() not in {"", "no"}


def _is_automated(message: Dict[str, Any]) -> bool:
    """True for newsletters, notifications, and out-of-office replies."""
    return bool(
        _is_auto_reply(message)
        or _header(message, "Precedence").strip().lower() in {"bulk", "junk", "list"}
        or _header(message, "List-Id")
        or _header(message, "List-Unsubscribe")
        or _AUTOMATED_SENDER.match(_sender(message))
    )


def _is_skipped(address: str, own: str, skip: Set[str]) -> bool:
    domain = address.rpartition("@")[2]
    own_domain = own.rpartition("@")[2]
    return (
        address == own
        or (domain == own_domain and domain not in _PUBLIC_DOMAINS)
        or address in skip
        or domain in skip
    )


def _display_name(message: Dict[str, Any], address: str) -> str:
    raw = [_header(message, h) for h in ("From", "To", "Cc")]
    for name, addr in email.utils.getaddresses([r for r in raw if r]):
        if addr.lower() == address and name:
            return name
    return address


def _classify(
    thread: Dict[str, Any],
    *,
    own: str,
    now: datetime,
    reply_after: timedelta,
    quiet_after: timedelta,
    skip: Set[str],
) -> Optional[FollowUp]:
    messages = [
        m
        for m in thread.get("messages", [])
        if not _IGNORED_LABELS & set(m.get("labelIds", []))
    ]
    messages.sort(key=_sent_at)

    def is_mine(message: Dict[str, Any]) -> bool:
        return "SENT" in message.get("labelIds", []) or _sender(message) == own

    # Walk back over automatic replies to the last thing a person wrote. A
    # bounce only counts when nobody has written since.
    last: Optional[Dict[str, Any]] = None
    bounced = False
    for message in reversed(messages):
        if is_mine(message):
            if _is_auto_reply(message):
                continue  # the owner's own vacation responder is not an answer
            last = message
            break
        if _is_bounce(message):
            bounced = True
        elif not _is_automated(message):
            last = message
            break
    if last is None:
        return None

    if is_mine(last):
        people = _normalize_addresses(_header(last, "To")) + _normalize_addresses(
            _header(last, "Cc")
        )
        kind = NOT_DELIVERED if bounced else GONE_QUIET
        minimum = timedelta(0) if bounced else quiet_after
    else:
        people = [_sender(last)]
        kind = NEEDS_REPLY
        minimum = reply_after

    outside = [a for a in people if a and not _is_skipped(a, own, skip)]
    waited = now - _sent_at(last)
    if not outside or waited < minimum:
        return None

    return FollowUp(
        kind=kind,
        thread_id=thread["id"],
        last_message_id=last.get("id", ""),
        contact=_display_name(last, outside[0]),
        address=outside[0],
        subject=_header(last, "Subject") or "(no subject)",
        last_message_at=_sent_at(last),
        days_waiting=round(waited / timedelta(days=1), 1),
        url=(f"https://mail.google.com/mail/?authuser={quote(own)}#all/{thread['id']}"),
    )


# ---------------------------------------------------------------------------
# Check
# ---------------------------------------------------------------------------


def _thread_ids(
    credentials_path: str, query: str, limit: int
) -> Tuple[List[str], bool]:
    """Return up to *limit* thread ids, and whether more were left."""
    ids: List[str] = []
    page_token = ""
    while True:
        page = call_with_refresh(
            _api_list_threads, credentials_path, query=query, page_token=page_token
        )
        ids.extend(t["id"] for t in page.get("threads", []))
        page_token = page.get("nextPageToken", "")
        if len(ids) > limit or (len(ids) == limit and page_token):
            return ids[:limit], True
        if not page_token:
            return ids, False


def check_followups(
    credentials_path: str,
    *,
    lookback_days: int = 30,
    reply_after_hours: float = 0,
    quiet_after_days: float = 3,
    skip: Iterable[str] = (),
    done: Optional[Dict[str, str]] = None,
    max_threads: int = 300,
    now: Optional[datetime] = None,
) -> FollowUpReport:
    """Check a Gmail account for conversations that need a follow-up.

    Parameters
    ----------
    credentials_path:
        Token file of a connected Gmail account.
    lookback_days:
        Only conversations with a message in this many days are checked.
    reply_after_hours:
        List a message waiting for the owner's reply after this many hours.
    quiet_after_days:
        List a conversation the owner wrote last in after this many days.
    skip:
        Addresses or domains to leave out.
    done:
        Conversations marked as handled: thread id to the id of the latest
        message at that time. A newer message brings the conversation back.
    max_threads:
        Limit for each of the two searches (received and sent).
    """
    now = now or datetime.now(timezone.utc)
    own = call_with_refresh(_api_profile, credentials_path)["emailAddress"].lower()
    window = f"newer_than:{lookback_days}d -in:chats"

    received, more_received = _thread_ids(
        credentials_path,
        f"{window} -in:sent -category:promotions -category:social",
        max_threads,
    )
    sent, more_sent = _thread_ids(credentials_path, f"{window} in:sent", max_threads)

    report = FollowUpReport(account=own, truncated=more_received or more_sent)
    skip_set = {s.strip().lower().lstrip("@") for s in skip}
    for thread_id in dict.fromkeys([*received, *sent]):
        thread = call_with_refresh(_api_get_thread, credentials_path, thread_id)
        report.threads_checked += 1
        item = _classify(
            thread,
            own=own,
            now=now,
            reply_after=timedelta(hours=reply_after_hours),
            quiet_after=timedelta(days=quiet_after_days),
            skip=skip_set,
        )
        if item and (done or {}).get(item.thread_id) != item.last_message_id:
            report.items.append(item)
    return report


# ---------------------------------------------------------------------------
# Handled conversations (stored on this computer, not in Gmail)
# ---------------------------------------------------------------------------


def load_done(path: Path) -> Dict[str, str]:
    """Return the conversations marked as handled."""
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def mark_done(path: Path, items: Sequence[FollowUp]) -> None:
    """Remember *items* as handled until a new message arrives in them."""
    done = load_done(path)
    done.update({i.thread_id: i.last_message_id for i in items})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(done, indent=2), encoding="utf-8")


__all__ = [
    "GONE_QUIET",
    "NEEDS_REPLY",
    "NOT_DELIVERED",
    "FollowUp",
    "FollowUpReport",
    "check_followups",
    "load_done",
    "mark_done",
]
