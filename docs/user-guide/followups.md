# Email Follow-ups

`jarvis followups` lists the email conversations that need you:

- **Waiting for your reply**: someone outside your business wrote last.
- **Your email was not delivered**: your latest message bounced.
- **No answer to your last email**: you wrote last, at least 3 days ago.

It reads Gmail live each time and asks Google only for message headers (sender,
recipients, subject, date). It never requests message bodies, sends mail, or
changes the mailbox, and it does not use a language model.

## Connect Gmail

Create a Google OAuth client of type **Desktop app** in a Google Cloud project
that has the Gmail API enabled, then run:

```bash
uv run jarvis followups --connect
```

Google asks for one permission: to read your mail. The sign-in is stored in
`~/.openjarvis/connectors/gmail_work.json`. If the OAuth app is External and in
Testing, Google ends the sign-in after 7 days and you need to run the command
again. An Internal app (Google Workspace) does not have that limit.

## Use it

```bash
uv run jarvis followups                          # last 30 days
uv run jarvis followups --quiet-after 5          # wait 5 days before listing silence
uv run jarvis followups --skip vendor.com        # leave out an address or domain
uv run jarvis followups --done 18c2f0a1b2c3d4e5  # hide until a new email arrives
uv run jarvis followups --json                   # for other programs
```

## What it leaves out

Newsletters, notifications, out-of-office replies, people at your own domain,
and Gmail's Promotions and Social tabs. Website contact forms that send from a
`noreply` address count as notifications, so those leads are **not** listed.

It cannot tell whether a message needs an answer. A final "thanks!" is listed
until you mark it with `--done` or it is older than the checked period.
