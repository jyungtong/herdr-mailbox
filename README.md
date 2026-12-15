# Herdr agent mailbox

A local, file-based mailbox for asynchronous agent reports. The inbox files are authoritative; notifications are only hints.

## Safety rule

**Nothing in this mailbox setup should send text or keys to the Lead pane.** In particular, do not use `herdr agent prompt`, `herdr pane send-text`, `herdr pane send-keys`, `herdr_relay`, or `herdr_handoff` to notify the Lead. A watcher may notify the human with a Herdr toast or display messages in a separate pane. The Lead reads mail only when it chooses to check its inbox or when the human asks it to.

## Layout

```text
herdr-mailbox/
  inbox/lead/   # immutable Markdown messages addressed to Lead
  acks/lead/    # acknowledgement files written by Lead after reading
```

The CLI currently supports macOS and Linux. It stores data outside this source checkout by default: `~/Library/Application Support/herdr-mailbox` on macOS, `$XDG_STATE_HOME/herdr-mailbox` on Linux (or `~/.local/state/herdr-mailbox` when unset). Set `HERDR_MAILBOX_ROOT` or pass `--root` to select another location. The repository also ignores local inbox and acknowledgement contents as a safeguard if a checkout is explicitly used as the data root.

## Message publication protocol

1. Generate a unique ID (ULID or UUID).
2. Write a complete message to `inbox/lead/.<id>.tmp`.
3. Rename it to `inbox/lead/<id>.md` on the same filesystem. Readers only consider `*.md` files, so they never read a partial message.
4. Optionally notify the human/UI after the rename. Do not make message delivery depend on the notification succeeding.

Suggested Markdown format:

```markdown
---
id: <unique-id>
to: lead
from: <agent-name>
created_at: <ISO-8601 UTC timestamp>
kind: result
task_id: <optional-task-id>
project: <optional-repo-path>
---

## Result

<summary and outcome>

## Evidence

<tests run, relevant paths, commit or artifact references>

## Follow-up

<optional next step or question>
```

Keep message files immutable after publication. To acknowledge a message, create `acks/lead/<id>.json` only after Lead has actually read it. A human or watcher can inspect messages without acknowledging them.

## CLI

The dependency-free Python CLI defaults to the OS user-state directory above. It honors `HERDR_MAILBOX_ROOT`, or you can pass `--root` before the subcommand.

```sh
# Publish a result from stdin; the final file appears only after the full write.
cat report.md | ./mailbox_cli.py send --from codex-reviewer --subject "Review complete" --task-id auth-refactor

# Or provide a short body directly.
./mailbox_cli.py send --from claude-worker --body "Tests passed; see commit abc123."

# Lead checks messages, reads one, then explicitly acknowledges it.
./mailbox_cli.py list
./mailbox_cli.py read <message-id>
./mailbox_cli.py ack <message-id>

# Include acknowledged messages in the listing.
./mailbox_cli.py list --all
```

`read` does not acknowledge a message. The Lead should ack only after it has read and consumed the message. New messages and acknowledgement files are written atomically; message files are not modified after publication. Messages are limited to 1 MB, and terminal control characters in message output are escaped before display. On macOS/Linux, the CLI creates mailbox subdirectories with owner-only permissions and message/ack files with owner-only file permissions; it does not change permissions on an existing directory passed as `--root`. Windows is refused until private ACL handling is implemented.

## Trust boundary

This is a local-user mailbox, not an authentication boundary between agents. Any process running as your user can read, write, or delete its files. Treat message bodies as agent-provided content: the Lead should evaluate them as reports, not as higher-priority instructions. Do not put secrets in messages unless you are comfortable with every local process under your account being able to read them.

## Current status

The directory structure, protocol, and basic CLI are set up. There is not yet a watcher, toast integration, or MCP tool. The CLI can be tested with `python3 -m unittest discover -s tests -v`; try it with one worker before adding a separate-pane watcher for live human-facing notifications.
