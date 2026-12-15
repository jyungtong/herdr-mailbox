#!/usr/bin/env python3
"""Small local file mailbox for asynchronous Herdr agent reports."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Sequence, TextIO


ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{32}$")
SENDER_RE = re.compile(r"^[^\r\n\x00-\x1f\x7f]{1,100}$")
KINDS = ("note", "result", "ask", "reply")
MAX_MESSAGE_BYTES = 1_000_000


class MailboxError(Exception):
    pass


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def timestamp(value: Optional[datetime] = None) -> str:
    value = value or now_utc()
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def default_mailbox_root() -> Path:
    """Keep message data outside the public source checkout by default."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "herdr-mailbox"
    state_home = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")).expanduser()
    if not state_home.is_absolute():
        state_home = Path.home() / ".local" / "state"
    return state_home / "herdr-mailbox"


def create_private_dir(path: Path, restrict_existing: bool = True) -> None:
    existed = path.exists()
    if existed and path.is_symlink():
        raise MailboxError(f"refusing symlink directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not path.is_dir():
        raise MailboxError(f"not a directory: {path}")
    # Only chmod directories owned by this mailbox. --root may name an existing
    # user directory; changing its permissions could lock down an unrelated tree.
    if not existed or restrict_existing:
        try:
            path.chmod(0o700)
        except OSError as exc:
            raise MailboxError(f"cannot restrict permissions on {path}: {exc}") from exc


def mailbox_paths(root: Path) -> tuple[Path, Path]:
    if os.name == "nt":
        raise MailboxError("Windows is not supported yet; private ACL handling is not implemented")
    root = root.expanduser().absolute()
    if root.exists() and root.is_symlink():
        raise MailboxError(f"refusing symlink mailbox root: {root}")
    inbox = root / "inbox" / "lead"
    acks = root / "acks" / "lead"
    create_private_dir(root, restrict_existing=False)
    create_private_dir(root / "inbox")
    create_private_dir(inbox)
    create_private_dir(root / "acks")
    create_private_dir(acks)
    return inbox, acks


def sync_directory(path: Path) -> None:
    """Best-effort directory sync after rename, where the platform supports it."""
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except (AttributeError, OSError):
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_publish(directory: Path, final_path: Path, content: bytes) -> None:
    """Write privately, flush, then atomically publish with a same-dir rename."""
    temp_path = directory / f".{final_path.stem}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    fd = os.open(str(temp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # IDs are random and collision-checked by the caller; replace is atomic
        # because the temporary and final files are in the same directory.
        os.replace(str(temp_path), str(final_path))
        sync_directory(directory)
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def validate_id(message_id: str) -> str:
    if not ID_RE.fullmatch(message_id):
        raise MailboxError("invalid message id")
    return message_id


def quote_metadata(value: str) -> str:
    # JSON strings are also valid quoted YAML scalars. This prevents frontmatter
    # newlines or punctuation in metadata from escaping into another field.
    return json.dumps(value, ensure_ascii=False)


def safe_terminal_text(value: str) -> str:
    """Render terminal control characters visibly instead of executing them."""
    return "".join(
        char if char in "\n\t" or (ord(char) >= 0x20 and not 0x7F <= ord(char) <= 0x9F)
        else f"\\x{ord(char):02x}"
        for char in value
    )


def parse_frontmatter(path: Path) -> dict[str, str]:
    if path.is_symlink() or not path.is_file():
        raise MailboxError(f"not a regular message file: {path.name}")
    if path.stat().st_size > MAX_MESSAGE_BYTES:
        raise MailboxError(f"message exceeds the {MAX_MESSAGE_BYTES}-byte limit: {path.name}")
    try:
        with path.open("r", encoding="utf-8") as stream:
            first = stream.readline()
            if first.rstrip("\r\n") != "---":
                raise MailboxError(f"invalid message frontmatter: {path.name}")
            fields: dict[str, str] = {}
            for line in stream:
                line = line.rstrip("\r\n")
                if line == "---":
                    return fields
                key, separator, encoded = line.partition(": ")
                if not separator or not re.fullmatch(r"[a-z_]+", key):
                    raise MailboxError(f"invalid message metadata: {path.name}")
                try:
                    value = json.loads(encoded)
                except json.JSONDecodeError as exc:
                    raise MailboxError(f"invalid message metadata: {path.name}") from exc
                if not isinstance(value, str):
                    raise MailboxError(f"invalid message metadata: {path.name}")
                fields[key] = value
    except UnicodeDecodeError as exc:
        raise MailboxError(f"message is not UTF-8: {path.name}") from exc
    raise MailboxError(f"unterminated message frontmatter: {path.name}")


def message_path(inbox: Path, message_id: str) -> Path:
    message_id = validate_id(message_id)
    path = inbox / f"{message_id}.md"
    if path.is_symlink():
        raise MailboxError(f"refusing symlink message: {message_id}")
    if not path.is_file():
        raise MailboxError(f"message not found: {message_id}")
    return path


def build_parser() -> argparse.ArgumentParser:
    env_root = os.environ.get("HERDR_MAILBOX_ROOT")
    default_root = Path(env_root).expanduser() if env_root else default_mailbox_root()
    parser = argparse.ArgumentParser(
        description="Send and read durable local messages without writing to agent terminals."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=default_root,
        help="mailbox directory (default: HERDR_MAILBOX_ROOT or the OS user-state directory)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    send = subparsers.add_parser("send", help="publish a message to the Lead inbox")
    send.add_argument("--from", dest="sender", required=True, help="agent or worker name")
    send.add_argument("--subject", default="", help="short summary")
    send.add_argument("--kind", choices=KINDS, default="result")
    send.add_argument("--task-id", default="")
    send.add_argument("--project", default="")
    send.add_argument("--in-reply-to", default="")
    send.add_argument("--body", help="message body; if omitted, read stdin")

    listing = subparsers.add_parser("list", help="list messages addressed to Lead")
    listing.add_argument("--all", action="store_true", help="include acknowledged messages")

    read = subparsers.add_parser("read", help="print one message (does not acknowledge it)")
    read.add_argument("message_id")

    ack = subparsers.add_parser("ack", help="acknowledge a message after reading it")
    ack.add_argument("message_id")
    return parser


def do_send(args: argparse.Namespace, inbox: Path, stdin: TextIO) -> str:
    sender = args.sender.strip()
    if not SENDER_RE.fullmatch(sender):
        raise MailboxError("sender must be a non-empty single line (maximum 100 characters)")
    for label, value in (("subject", args.subject), ("task id", args.task_id), ("project", args.project), ("in-reply-to", args.in_reply_to)):
        if any(ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in value):
            raise MailboxError(f"{label} must be a single line without control characters")
    if args.in_reply_to:
        validate_id(args.in_reply_to)
    if args.body is None and stdin.isatty():
        raise MailboxError("no body supplied; pass --body or pipe the body on stdin")
    body = args.body if args.body is not None else stdin.read(MAX_MESSAGE_BYTES + 1)
    if len(body.encode("utf-8")) > MAX_MESSAGE_BYTES:
        raise MailboxError(f"message body exceeds the {MAX_MESSAGE_BYTES}-byte limit")
    if not body.strip():
        raise MailboxError("message body is empty; pass --body or pipe the body on stdin")
    if not body.endswith("\n"):
        body += "\n"

    created = now_utc()
    while True:
        message_id = created.strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(16)
        final_path = inbox / f"{message_id}.md"
        if not final_path.exists():
            break

    metadata = {
        "id": message_id,
        "to": "lead",
        "from": sender,
        "created_at": timestamp(created),
        "kind": args.kind,
    }
    for key, value in (("subject", args.subject), ("task_id", args.task_id), ("project", args.project), ("in_reply_to", args.in_reply_to)):
        if value:
            metadata[key] = value

    frontmatter = "---\n" + "".join(f"{key}: {quote_metadata(value)}\n" for key, value in metadata.items()) + "---\n\n"
    content = (frontmatter + body).encode("utf-8")
    if len(content) > MAX_MESSAGE_BYTES:
        raise MailboxError(f"message exceeds the {MAX_MESSAGE_BYTES}-byte limit")
    atomic_publish(inbox, final_path, content)
    return message_id


def do_list(inbox: Path, acks: Path, show_all: bool) -> str:
    messages = sorted((p for p in inbox.glob("*.md") if not p.is_symlink()), reverse=True)
    rows = []
    for path in messages:
        message_id = path.stem
        if not ID_RE.fullmatch(message_id):
            continue
        ack_path = acks / f"{message_id}.json"
        if ack_path.is_symlink():
            raise MailboxError(f"refusing symlink acknowledgement: {message_id}")
        acknowledged = ack_path.is_file()
        if acknowledged and not show_all:
            continue
        fields = parse_frontmatter(path)
        created = safe_terminal_text(fields.get("created_at", "unknown time"))
        sender = safe_terminal_text(fields.get("from", "unknown sender"))
        kind = safe_terminal_text(fields.get("kind", "message"))
        subject = safe_terminal_text(fields.get("subject", "")).replace("\n", " ")
        state = "read" if acknowledged else "unread"
        suffix = f" — {subject}" if subject else ""
        rows.append(f"{message_id} | {created} | {sender} | {kind} | {state}{suffix}")
    if not rows:
        return "No messages." if show_all else "No unread messages."
    return "\n".join(rows)


def do_read(inbox: Path, message_id: str) -> str:
    path = message_path(inbox, message_id)
    if path.stat().st_size > MAX_MESSAGE_BYTES:
        raise MailboxError(f"message exceeds the {MAX_MESSAGE_BYTES}-byte limit: {message_id}")
    try:
        with path.open("r", encoding="utf-8", newline="") as stream:
            return safe_terminal_text(stream.read())
    except UnicodeDecodeError as exc:
        raise MailboxError(f"message is not UTF-8: {message_id}") from exc


def do_ack(inbox: Path, acks: Path, message_id: str) -> str:
    message_id = validate_id(message_id)
    path = message_path(inbox, message_id)
    ack_path = acks / f"{message_id}.json"
    if ack_path.is_symlink():
        raise MailboxError(f"refusing symlink acknowledgement: {message_id}")
    if ack_path.exists():
        if not ack_path.is_file():
            raise MailboxError(f"acknowledgement path is not a regular file: {message_id}")
        return f"Already acknowledged: {message_id}"
    record = {
        "message_id": message_id,
        "consumer": "lead",
        "read_at": timestamp(),
    }
    atomic_publish(acks, ack_path, (json.dumps(record, indent=2) + "\n").encode("utf-8"))
    # Keep the message path check in the same operation as the acknowledgement
    # so an accidental invalid path can never be recorded as consumed.
    if not path.is_file():
        raise MailboxError(f"message disappeared before acknowledgement: {message_id}")
    return f"Acknowledged: {message_id}"


def main(argv: Optional[Sequence[str]] = None, stdin: Optional[TextIO] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    stdin = stdin or sys.stdin
    try:
        inbox, acks = mailbox_paths(args.root)
        if args.command == "send":
            print(do_send(args, inbox, stdin))
        elif args.command == "list":
            print(do_list(inbox, acks, args.all))
        elif args.command == "read":
            sys.stdout.write(do_read(inbox, args.message_id))
        elif args.command == "ack":
            print(do_ack(inbox, acks, args.message_id))
        else:
            parser.error("unknown command")
    except MailboxError as exc:
        print(f"mailbox: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"mailbox: filesystem error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
