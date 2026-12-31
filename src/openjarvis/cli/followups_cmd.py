"""``jarvis followups`` — list email conversations that need a follow-up."""

from __future__ import annotations

import json
from typing import Tuple

import click
import httpx
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from openjarvis.connectors import oauth
from openjarvis.connectors.gmail_followups import (
    GONE_QUIET,
    NEEDS_REPLY,
    NOT_DELIVERED,
    FollowUpReport,
    check_followups,
    load_done,
    mark_done,
)
from openjarvis.connectors.google_auth import GoogleAuthError
from openjarvis.connectors.google_work import GmailWorkConnector
from openjarvis.core.config import DEFAULT_CONFIG_DIR

_SECTIONS = (
    (NEEDS_REPLY, "Waiting for your reply"),
    (NOT_DELIVERED, "Your email was not delivered"),
    (GONE_QUIET, "No answer to your last email"),
)


def _connect() -> None:
    """Sign in to the business Gmail account, asking only to read mail."""
    provider = oauth.GMAIL_WORK_READONLY
    client_id, client_secret = oauth.get_client_credentials(provider) or ("", "")
    if not client_id:
        click.echo("Paste the two values from your Google OAuth client.")
        client_id = click.prompt("Client ID").strip()
        client_secret = click.prompt("Client secret", hide_input=True).strip()
    click.echo("Opening Google sign-in in your browser...")
    try:
        oauth.run_connector_oauth(
            "gmail_work", client_id, client_secret, provider=provider
        )
    except (httpx.HTTPError, RuntimeError, OSError) as exc:
        raise click.ClickException(f"Google sign-in failed: {exc}") from exc
    click.echo("Connected. Run `jarvis followups` to check your mail.")


def _clean(text: str) -> str:
    """Make sender-controlled text safe to print in a terminal."""
    return escape("".join(c for c in text if c.isprintable()))


def _waiting(days: float) -> str:
    if days < 1:
        return f"{max(1, round(days * 24))}h"
    return f"{days:.0f}d"


def _print_report(report: FollowUpReport) -> None:
    console = Console()
    console.print(
        f"Checked {report.threads_checked} conversations in {_clean(report.account)}."
    )
    if report.truncated:
        console.print(
            "[yellow]Your mailbox has more conversations than were checked, so this "
            "list may be incomplete. Raise --max-threads or lower --days.[/yellow]"
        )
    for kind, title in _SECTIONS:
        items = report.of_kind(kind)
        if not items:
            continue
        table = Table(title=f"{title} ({len(items)})", title_justify="left")
        table.add_column("Waiting", no_wrap=True)
        table.add_column("Contact")
        table.add_column("Subject")
        table.add_column("ID", no_wrap=True)
        for item in items:
            contact = _clean(item.contact)
            if item.contact != item.address:
                contact += f"\n{_clean(item.address)}"
            table.add_row(
                _waiting(item.days_waiting),
                contact,
                f"[link={item.url}]{_clean(item.subject)}[/link]",
                item.thread_id,
            )
        console.print(table)
    if not report.items:
        console.print("[green]Nothing needs a follow-up.[/green]")


@click.command()
@click.option("--connect", is_flag=True, help="Sign in to Gmail (read-only) and stop.")
@click.option(
    "--days", default=30, show_default=True, help="How many days of mail to check."
)
@click.option(
    "--reply-after",
    default=0.0,
    show_default=True,
    help="Hours before an unanswered email to you is listed.",
)
@click.option(
    "--quiet-after",
    default=3.0,
    show_default=True,
    help="Days without an answer before your own last email is listed.",
)
@click.option("--skip", multiple=True, help="Address or domain to leave out.")
@click.option("--max-threads", default=300, show_default=True, help="Search limit.")
@click.option(
    "--done", multiple=True, help="Hide a listed ID until a new email arrives in it."
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def followups(
    connect: bool,
    days: int,
    reply_after: float,
    quiet_after: float,
    skip: Tuple[str, ...],
    max_threads: int,
    done: Tuple[str, ...],
    as_json: bool,
) -> None:
    """List emails you haven't answered and contacts who have gone quiet.

    Reads message headers from Gmail. It never opens message bodies, sends
    mail, or changes your mailbox.
    """
    if connect:
        _connect()
        return

    connector = GmailWorkConnector()
    if not connector.is_connected():
        raise click.ClickException(
            "Gmail is not connected. Run `jarvis followups --connect` first."
        )
    done_path = DEFAULT_CONFIG_DIR / "followups_done.json"
    try:
        report = check_followups(
            str(connector._credentials_path),
            lookback_days=days,
            reply_after_hours=reply_after,
            quiet_after_days=quiet_after,
            skip=skip,
            done=load_done(done_path),
            max_threads=max_threads,
        )
    except GoogleAuthError as exc:
        raise click.ClickException(
            "Google sign-in has expired. Run `jarvis followups --connect` again."
        ) from exc
    except httpx.HTTPError as exc:
        raise click.ClickException(f"Could not read Gmail: {exc}") from exc

    if done:
        handled = [i for i in report.items if i.thread_id in done]
        unknown = set(done) - {i.thread_id for i in handled}
        if unknown:
            raise click.ClickException(f"Not in the list: {', '.join(sorted(unknown))}")
        mark_done(done_path, handled)
        report.items = [i for i in report.items if i not in handled]

    if as_json:
        click.echo(
            json.dumps(
                {
                    "account": report.account,
                    "threads_checked": report.threads_checked,
                    "truncated": report.truncated,
                    "items": [i.to_dict() for i in report.items],
                },
                indent=2,
            )
        )
    else:
        _print_report(report)
