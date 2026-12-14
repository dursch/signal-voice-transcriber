"""Durable inbox/outbox. Each operation uses its own SQLite connection."""
import base64
import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

DB = Path(os.getenv("STATE_DB", "/data/state.db"))
MAX_ATTEMPTS = 6
DEFAULTS = {
    "account": os.getenv("SIGNAL_NUMBER", "").strip().replace("+1234567890", ""),
    "language": os.getenv("TRANSCRIBE_LANGUAGE", "").strip(),
    "prefix": os.getenv("TRANSCRIBE_PREFIX", "Automatic transcription:"),
    "translation_target": "",
    "groups": False,
    "paused": False,
    "history": False,
}

@contextmanager
def db():
    connection = sqlite3.connect(DB, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=15000")
    connection.execute("PRAGMA synchronous=FULL")
    try:
        with connection:
            yield connection
    finally:
        connection.close()

def init():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS runtime (role TEXT PRIMARY KEY, state TEXT, detail TEXT, heartbeat REAL, account TEXT);
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, account TEXT NOT NULL, recipient TEXT NOT NULL,
            author TEXT NOT NULL, message_ts INTEGER NOT NULL, attachment TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0,
            created REAL NOT NULL, updated REAL NOT NULL, due REAL NOT NULL,
            body TEXT, error TEXT, cleaned INTEGER NOT NULL DEFAULT 0,
            cleanup_due REAL NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(status, due);
        CREATE TABLE IF NOT EXISTS dedup (id TEXT PRIMARY KEY, created REAL NOT NULL);
        """)
        c.execute("INSERT OR IGNORE INTO settings VALUES(1,?)", (json.dumps(DEFAULTS),))

def settings():
    with db() as c:
        stored = json.loads(c.execute("SELECT value FROM settings WHERE id=1").fetchone()[0])
        if "translation_target" not in stored:
            stored["translation_target"] = "en" if stored.get("translate") else ""
        return {**DEFAULTS, **stored}

def save_settings(value):
    with db() as c:
        c.execute("UPDATE settings SET value=? WHERE id=1", (json.dumps(value),))

def heartbeat(role, state, detail="", account=""):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO runtime VALUES(?,?,?,?,?)",
                  (role, state, detail, time.time(), account))

def runtime():
    with db() as c:
        return {r["role"]: dict(r) for r in c.execute("SELECT * FROM runtime")}

def meta(key, value=None):
    with db() as c:
        if value is not None:
            c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, str(value)))
            return value
        row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

def events(payload, account, config):
    """Normalize incoming data messages; never react to own sync, text or ephemeral messages."""
    if not isinstance(payload, dict):
        return []
    params = payload.get("params") or {}
    if not isinstance(params, dict):
        return []
    result = params.get("result") or {}
    if not isinstance(result, dict):
        result = {}
    envelope = payload.get("envelope") or params.get("envelope") or result.get("envelope")
    event_account = payload.get("account") or params.get("account") or result.get("account")
    if event_account and event_account != account:
        return []
    if not isinstance(envelope, dict) or envelope.get("syncMessage"):
        return []
    message = envelope.get("dataMessage")
    if not isinstance(message, dict) or message.get("viewOnce") or message.get("expiresInSeconds") or message.get("isExpirationUpdate"):
        return []
    author = envelope.get("sourceNumber") or envelope.get("sourceUuid") or envelope.get("source")
    if not isinstance(author, str) or not author or author == account:
        return []
    group = message.get("groupInfo") or message.get("group_info")
    raw_group = ""
    if group is not None:
        if not config["groups"] or not isinstance(group, dict):
            return []
        raw_group = group.get("groupId") or group.get("group_id") or group.get("id")
        if not isinstance(raw_group, str) or not raw_group:
            return []
        recipient = raw_group if raw_group.startswith("group.") else "group." + base64.b64encode(raw_group.encode()).decode()
    else:
        recipient = author
    try:
        ts = int(message.get("timestamp") or envelope.get("timestamp") or 0)
    except (ValueError, TypeError):
        return []
    attachments = message.get("attachments") or []
    if ts <= 0 or not isinstance(attachments, list):
        return []
    jobs = []
    for att in attachments:
        if not isinstance(att, dict):
            continue
        mime = str(att.get("contentType") or att.get("content_type") or "").lower()
        att_id = att.get("id") or att.get("attachmentId") or att.get("attachment_id")
        if not mime.startswith("audio/") or not isinstance(att_id, str) or not att_id:
            continue
        # Stable account + chat + author + original timestamp + attachment identity.
        key = hashlib.sha256(json.dumps([account, recipient, author, ts, att_id], separators=(",", ":")).encode()).hexdigest()
        jobs.append((key, account, recipient, author, ts, att_id, raw_group))
    return jobs

def enqueue(payload, account, config):
    jobs = events(payload, account, config)
    now = time.time()
    count = 0
    with db() as c:
        # The original application used processed_messages(chat_key, message_ts).
        old = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='processed_messages'").fetchone()
        for key, number, target, author, ts, att, raw_group in jobs:
            if old and c.execute("SELECT 1 FROM processed_messages WHERE message_ts=? AND chat_key IN (?,?)",
                                 (ts, f"{target}:{ts}", f"{raw_group}:{ts}")).fetchone():
                continue
            if c.execute("INSERT OR IGNORE INTO dedup VALUES(?,?)", (key, now)).rowcount:
                c.execute("""INSERT INTO jobs(id,account,recipient,author,message_ts,attachment,created,updated,due)
                             VALUES(?,?,?,?,?,?,?,?,?)""", (key, number, target, author, ts, att, now, now, now))
                count += 1
    return count

def recover():
    """A process may die after sending but before committing. Never silently resend those jobs."""
    now = time.time()
    with db() as c:
        c.execute("""UPDATE jobs SET status=CASE WHEN attempts>=? THEN 'failed' ELSE 'queued' END,
                     error='Worker interrupted during transcription', due=?, updated=? WHERE status='processing'""",
                  (MAX_ATTEMPTS, now, now))
        c.execute("""UPDATE jobs SET status='uncertain', error='Worker interrupted during delivery; check Signal before retrying',
                     updated=? WHERE status='sending'""", (now,))

def has_active_jobs():
    with db() as c:
        return c.execute("SELECT 1 FROM jobs WHERE status IN ('processing','sending','ready','queued') LIMIT 1").fetchone() is not None


def claim(account, allow_groups=True, allow_processing=True):
    now = time.time()
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("""SELECT * FROM jobs WHERE account=? AND status IN ('queued','ready') AND due<=?
                           AND (? OR recipient NOT LIKE 'group.%')
                           AND (? OR status='ready')
                           ORDER BY CASE status WHEN 'ready' THEN 0 ELSE 1 END, created LIMIT 1""", (account, now, int(allow_groups), int(allow_processing))).fetchone()
        if row is None:
            return None
        state = "sending" if row["status"] == "ready" else "processing"
        c.execute("UPDATE jobs SET status=?, attempts=attempts+?, updated=? WHERE id=?",
                  (state, int(state == "processing"), now, row["id"]))
        return {**dict(row), "status": state, "attempts": row["attempts"] + int(state == "processing")}

def update(key, **values):
    allowed = {"status", "attempts", "due", "body", "error", "cleaned", "cleanup_due"}
    if not values or not values.keys() <= allowed:
        raise ValueError("Invalid job update")
    values["updated"] = time.time()
    with db() as c:
        c.execute("UPDATE jobs SET " + ",".join(f"{k}=?" for k in values) + " WHERE id=?",
                  (*values.values(), key))

def retry_later(job, reason):
    attempt = job["attempts"]
    update(job["id"], status="failed" if attempt >= MAX_ATTEMPTS else "queued",
           error=reason, due=time.time() + min(300, 5 * 2 ** max(0, attempt - 1)))

def retry(key):
    with db() as c:
        return c.execute("""UPDATE jobs SET status=CASE WHEN body IS NULL THEN 'queued' ELSE 'ready' END,
                         attempts=0, due=?, updated=?, error=NULL WHERE id=? AND status IN ('failed','uncertain')""",
                         (time.time(), time.time(), key)).rowcount

def confirm_delivered(key, keep_history=False):
    """Manual reconciliation after the operator verifies the message in Signal."""
    with db() as c:
        return c.execute("""UPDATE jobs SET status='done', error=NULL,
                         body=CASE WHEN ? THEN body ELSE NULL END, updated=?
                         WHERE id=? AND status='uncertain'""",
                         (int(keep_history), time.time(), key)).rowcount

def discard(key):
    with db() as c:
        return c.execute("""UPDATE jobs SET status='discarded', body=NULL, error=NULL, cleaned=1, updated=?
                         WHERE id=? AND status IN ('failed','uncertain','queued','ready')""",
                         (time.time(), key)).rowcount

def cleanup_candidate():
    with db() as c:
        row = c.execute("""SELECT * FROM jobs WHERE status='done' AND cleaned=0 AND cleanup_due<=?
                          ORDER BY cleanup_due LIMIT 1""", (time.time(),)).fetchone()
        return dict(row) if row else None

def prune(keep_history):
    now = time.time()
    with db() as c:
        c.execute("UPDATE jobs SET body=NULL WHERE status='done' AND body IS NOT NULL AND (?=0 OR updated<?)",
                  (int(keep_history), now - 7 * 86400))
        c.execute("DELETE FROM jobs WHERE status IN ('done','discarded') AND cleaned=1 AND updated<?",
                  (now - 30 * 86400,))
        c.execute("DELETE FROM dedup WHERE created<? AND id NOT IN (SELECT id FROM jobs)", (now - 90 * 86400,))

def overview():
    with db() as c:
        counts = {r["status"]: r["n"] for r in c.execute("SELECT status, count(*) n FROM jobs GROUP BY status")}
        rows = [dict(r) for r in c.execute("SELECT * FROM jobs ORDER BY created DESC LIMIT 50")]
    return counts, rows
