import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

import mailbox_cli


class MailboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args, stdin=""):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                code = mailbox_cli.main(["--root", str(self.root), *args], stdin=io.StringIO(stdin))
            except SystemExit as exc:
                code = exc.code
        return code, stdout.getvalue(), stderr.getvalue()

    def test_send_publishes_complete_markdown_and_prints_id(self):
        code, out, err = self.run_cli("send", "--from", "codex", "--subject", "Review done", stdin="Found one issue.\n")
        self.assertEqual((code, err), (0, ""))
        message_id = out.strip()
        path = self.root / "inbox" / "lead" / f"{message_id}.md"
        self.assertTrue(path.is_file())
        content = path.read_text()
        self.assertIn('from: "codex"', content)
        self.assertIn('subject: "Review done"', content)
        self.assertTrue(content.endswith("Found one issue.\n"))
        self.assertFalse(list(path.parent.glob(".*.tmp")))

    def test_send_rejects_frontmatter_injection_values(self):
        code, out, err = self.run_cli("send", "--from", "codex\nkind: malicious", stdin="body")
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("single line", err)
        self.assertFalse(list((self.root / "inbox" / "lead").glob("*.md")))

    def test_list_hides_acknowledged_messages_unless_all_is_requested(self):
        _, sent, _ = self.run_cli("send", "--from", "claude", "--body", "Done")
        message_id = sent.strip()
        code, out, err = self.run_cli("list")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(message_id, out)
        self.assertIn("claude", out)

        code, out, err = self.run_cli("ack", message_id)
        self.assertEqual((code, err), (0, ""))
        ack_path = self.root / "acks" / "lead" / f"{message_id}.json"
        ack = json.loads(ack_path.read_text())
        self.assertEqual(ack["message_id"], message_id)

        code, out, err = self.run_cli("list")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("No unread messages", out)
        code, out, err = self.run_cli("list", "--all")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(message_id, out)

    def test_read_does_not_acknowledge(self):
        _, sent, _ = self.run_cli("send", "--from", "tester", "--body", "Tests passed")
        message_id = sent.strip()
        code, out, err = self.run_cli("read", message_id)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Tests passed", out)
        self.assertFalse((self.root / "acks" / "lead" / f"{message_id}.json").exists())

    def test_ack_requires_an_existing_message_and_rejects_path_traversal(self):
        code, _, err = self.run_cli("ack", "../../outside")
        self.assertNotEqual(code, 0)
        self.assertIn("invalid message id", err)
        code, _, err = self.run_cli("ack", "20250101T000000Z-00000000000000000000000000000000")
        self.assertNotEqual(code, 0)
        self.assertIn("message not found", err)

    def test_default_mailbox_is_outside_the_source_checkout(self):
        self.assertNotEqual(
            mailbox_cli.default_mailbox_root().resolve(),
            Path(mailbox_cli.__file__).resolve().parent,
        )

    def test_explicit_existing_root_permissions_are_not_changed(self):
        self.root.chmod(0o755)
        mailbox_cli.mailbox_paths(self.root)
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.root / "inbox" / "lead").stat().st_mode & 0o777, 0o700)

    def test_send_rejects_oversized_message(self):
        body = "x" * (mailbox_cli.MAX_MESSAGE_BYTES + 1)
        code, out, err = self.run_cli("send", "--from", "tester", "--body", body)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("byte limit", err)
        self.assertFalse(list((self.root / "inbox" / "lead").glob("*.md")))

    def test_read_refuses_symlink_message(self):
        inbox = self.root / "inbox" / "lead"
        inbox.mkdir(parents=True)
        message_id = "20250101T000000Z-00000000000000000000000000000000"
        outside = self.root / "outside.md"
        outside.write_text("not a mailbox message")
        (inbox / f"{message_id}.md").symlink_to(outside)
        code, out, err = self.run_cli("read", message_id)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("symlink", err)

    def test_read_escapes_terminal_control_characters(self):
        _, sent, _ = self.run_cli("send", "--from", "tester", "--body", "safe\x1b[2J text\r")
        code, out, err = self.run_cli("read", sent.strip())
        self.assertEqual((code, err), (0, ""))
        self.assertIn(r"safe\x1b[2J text\x0d", out)
        self.assertNotIn("\x1b", out)

    def test_distinct_sends_get_distinct_ids(self):
        _, first, _ = self.run_cli("send", "--from", "claude", "--body", "One")
        _, second, _ = self.run_cli("send", "--from", "codex", "--body", "Two")
        self.assertNotEqual(first.strip(), second.strip())
        self.assertEqual(len(list((self.root / "inbox" / "lead").glob("*.md"))), 2)


if __name__ == "__main__":
    unittest.main()
