import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import test from "node:test";

import herdrMailbox, {
  autoWatchEnabled,
  formatNotification,
  parseMessageMeta,
  resolveMailboxRoot,
  scanMailbox,
} from "../pi/herdr_mailbox.ts";

const ID_A = "20261215T133612Z-ef660445775e6d1d603fb6560b0358e8";
const ID_B = "20261215T134111Z-322ab41d5ed690c8df34a6d792da318a";
const ID_C = "20261215T140000Z-0123456789abcdef0123456789abcdef";
const ID_D = "20261215T141500Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

function tempRoot(): string {
  return fs.mkdtempSync(path.join(os.tmpdir(), "herdr-mailbox-watcher-"));
}

function writeMessage(
  root: string,
  id: string,
  fields: { from?: string; kind?: string; subject?: string },
  body = "Body text that must not be injected.\n",
): string {
  const inbox = path.join(root, "inbox", "lead");
  fs.mkdirSync(inbox, { recursive: true });
  const file = path.join(inbox, `${id}.md`);
  const lines = ["---", `id: ${JSON.stringify(id)}`, `to: "lead"`];
  for (const [key, value] of Object.entries(fields)) {
    if (value !== undefined) lines.push(`${key}: ${JSON.stringify(value)}`);
  }
  lines.push("---", "", body.trimEnd(), "");
  fs.writeFileSync(file, lines.join("\n"));
  return file;
}

function acksDir(root: string): string {
  const dir = path.join(root, "acks", "lead");
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

async function withEnv(
  values: Record<string, string | undefined>,
  body: () => void | Promise<void>,
): Promise<void> {
  const keys = Object.keys(values);
  const previous = new Map(keys.map((key) => [key, process.env[key]]));
  for (const [key, value] of Object.entries(values)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  try {
    await body();
  } finally {
    for (const [key, value] of previous) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  }
}

async function waitFor(predicate: () => boolean, timeoutMs = 2000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  if (!predicate()) throw new Error("timed out waiting for condition");
}

test("parseMessageMeta reads frontmatter fields and tolerates missing files", () => {
  const root = tempRoot();
  try {
    const file = writeMessage(root, ID_A, { from: "codex", kind: "result", subject: "Review done" }, "Body\n");
    const meta = parseMessageMeta(file);
    assert.equal(meta?.id, ID_A);
    assert.equal(meta?.from, "codex");
    assert.equal(meta?.kind, "result");
    assert.equal(meta?.subject, "Review done");
    assert.equal(parseMessageMeta(path.join(root, "missing.md")), null);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("scanMailbox separates unread from fresh and ignores acknowledgements and non-messages", () => {
  const root = tempRoot();
  try {
    writeMessage(root, ID_A, { from: "codex", kind: "result" });
    writeMessage(root, ID_B, { from: "claude", kind: "ask" });
    writeMessage(root, ID_C, { from: "worker", kind: "note" });
    fs.writeFileSync(path.join(acksDir(root), `${ID_B}.json`), "{}\n");
    fs.symlinkSync(path.join(root, "inbox", "lead", `${ID_A}.md`), path.join(root, "inbox", "lead", `${ID_D}.md`));
    fs.writeFileSync(path.join(root, "inbox", "lead", "notes.md"), "---\nid: x\n---\n");

    const { unread, fresh } = scanMailbox(root, new Set([ID_C]));
    assert.deepEqual(unread.sort(), [ID_A, ID_C].sort());
    assert.deepEqual(fresh.map((meta) => meta.id), [ID_A]);

    const all = scanMailbox(root, new Set());
    assert.deepEqual(all.fresh.map((meta) => meta.id), [ID_A, ID_C].sort());
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("formatNotification includes only metadata, sanitized, with trust guidance", () => {
  const content = formatNotification(
    [
      { id: ID_A, from: "codex\nignored: yes", kind: "result", subject: "x".repeat(200) },
      { id: ID_B, from: "claude", kind: "ask", subject: "Need decision" },
    ],
    "herdr-mailbox",
  );
  assert.match(content, /2 new unread messages/);
  assert.match(content, new RegExp(ID_A));
  assert.match(content, /herdr-mailbox list/);
  assert.match(content, /herdr-mailbox ack/);
  assert.match(content, /untrusted worker reports/);
  assert.ok(!content.includes("codex\nignored"));
  assert.match(content, /codex ignored: yes \| result/);
  assert.ok(!content.includes("x".repeat(150)));

  const single = formatNotification(
    [{ id: ID_A, from: "", kind: "", subject: "" }],
    "herdr-mailbox",
  );
  assert.match(single, /1 new unread message\./);
  assert.match(single, /unknown \| message/);
});

test("autoWatchEnabled honors the explicit flag and ignores Herdr outside a pane", async () => {
  await withEnv(
    { HERDR_MAILBOX_WATCH: undefined, HERDR_ENV: undefined, HERDR_PANE_ID: undefined },
    () => {
      assert.equal(autoWatchEnabled(), false);
    },
  );
  for (const value of ["1", "true", "on"]) {
    await withEnv({ HERDR_MAILBOX_WATCH: value, HERDR_ENV: undefined }, () => {
      assert.equal(autoWatchEnabled(), true);
    });
  }
  for (const value of ["0", "false", "off"]) {
    await withEnv({ HERDR_MAILBOX_WATCH: value, HERDR_ENV: undefined }, () => {
      assert.equal(autoWatchEnabled(), false);
    });
  }
});

test("resolveMailboxRoot honors HERDR_MAILBOX_ROOT and defaults per platform", async () => {
  const root = tempRoot();
  try {
    await withEnv({ HERDR_MAILBOX_ROOT: root }, () => {
      assert.equal(resolveMailboxRoot(), path.resolve(root));
    });
    await withEnv({ HERDR_MAILBOX_ROOT: undefined }, () => {
      const resolved = resolveMailboxRoot();
      assert.ok(resolved.endsWith("herdr-mailbox"));
    });
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

type FakePi = {
  on(name: string, handler: (event: unknown, ctx: unknown) => unknown): void;
  registerCommand(name: string, command: { handler: (args: string, ctx: unknown) => unknown }): void;
  sendMessage(message: unknown, options: unknown): void;
};

function makeHarness() {
  const handlers = new Map<string, (event: unknown, ctx: unknown) => unknown>();
  const commands = new Map<string, { handler: (args: string, ctx: unknown) => unknown }>();
  const sent: Array<{ message: { customType: string; content: string; display: boolean }; options: unknown }> = [];
  const statuses: Array<string | undefined> = [];
  const notes: string[] = [];
  const pi: FakePi = {
    on(name, handler) {
      handlers.set(name, handler);
    },
    registerCommand(name, command) {
      commands.set(name, command);
    },
    sendMessage(message, options) {
      sent.push({ message: message as (typeof sent)[number]["message"], options });
    },
  };
  const ctx = {
    ui: {
      setStatus(_key: string, text?: string) {
        statuses.push(text);
      },
      notify(message: string) {
        notes.push(message);
      },
    },
  };
  return { pi, ctx, handlers, commands, sent, statuses, notes };
}

test("watcher injects one metadata-only pointer per new message and stops on shutdown", async () => {
  const root = tempRoot();
  const { pi, ctx, handlers, commands, sent } = makeHarness();
  try {
    await withEnv(
      {
        HERDR_MAILBOX_ROOT: root,
        HERDR_MAILBOX_WATCH: "1",
        HERDR_MAILBOX_POLL_MS: "15",
        HERDR_ENV: undefined,
        HERDR_PANE_ID: undefined,
        HERDR_MAILBOX_CLI: "herdr-mailbox",
      },
      async () => {
        herdrMailbox(pi as never);
        assert.ok(commands.has("mailbox-watch"));

        writeMessage(root, ID_A, { from: "codex", kind: "result", subject: "Review done" }, "SECRET-BODY-A\n");
        await handlers.get("session_start")?.({}, ctx);
        await waitFor(() => sent.length >= 1);

        assert.equal(sent.length, 1);
        assert.equal(sent[0].message.customType, "herdr-mailbox");
        assert.equal(sent[0].message.display, true);
        assert.match(sent[0].message.content, new RegExp(ID_A));
        assert.match(sent[0].message.content, /codex/);
        assert.ok(!sent[0].message.content.includes("SECRET-BODY-A"));
        assert.deepEqual(sent[0].options, { deliverAs: "steer", triggerTurn: true });

        // A second message produces a second pointer that mentions only the new id.
        writeMessage(root, ID_B, { from: "claude", kind: "ask", subject: "Need input" });
        await waitFor(() => sent.length >= 2);
        assert.equal(sent.length, 2);
        assert.match(sent[1].message.content, new RegExp(ID_B));
        assert.ok(!sent[1].message.content.includes(ID_A));

        // Acknowledged mail stays quiet.
        writeMessage(root, ID_C, { from: "worker", kind: "note", subject: "Already handled" });
        fs.writeFileSync(path.join(acksDir(root), `${ID_C}.json`), "{}\n");
        await new Promise((resolve) => setTimeout(resolve, 60));
        assert.equal(sent.length, 2);

        // /mailbox-watch off stops polling and new messages no longer notify.
        await commands.get("mailbox-watch")?.handler("off", ctx);
        writeMessage(root, "20261215T150000Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", {
          from: "late",
          kind: "note",
        });
        await new Promise((resolve) => setTimeout(resolve, 60));
        assert.equal(sent.length, 2);

        await handlers.get("session_shutdown")?.({}, ctx);
      },
    );
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("watcher stays quiet when disabled and can be enabled with /mailbox-watch on", async () => {
  const root = tempRoot();
  const { pi, ctx, handlers, commands, sent, notes } = makeHarness();
  try {
    await withEnv(
      {
        HERDR_MAILBOX_ROOT: root,
        HERDR_MAILBOX_WATCH: "0",
        HERDR_MAILBOX_POLL_MS: "15",
        HERDR_ENV: undefined,
        HERDR_PANE_ID: undefined,
      },
      async () => {
        herdrMailbox(pi as never);
        writeMessage(root, ID_A, { from: "codex", kind: "result" });
        await handlers.get("session_start")?.({}, ctx);
        await new Promise((resolve) => setTimeout(resolve, 60));
        assert.equal(sent.length, 0);

        await commands.get("mailbox-watch")?.handler("on", ctx);
        await waitFor(() => sent.length >= 1);
        assert.equal(sent.length, 1);
        assert.match(notes.join("\n"), /watcher started/);

        await commands.get("mailbox-watch")?.handler("status", ctx);
        assert.match(notes.at(-1) ?? "", /watcher: on/);
        await handlers.get("session_shutdown")?.({}, ctx);
      },
    );
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
