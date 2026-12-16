"""SQLite 存储：客户（主页/账号）、帖子、发布结果。"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    languages TEXT DEFAULT '中文, ລາວ',
    tone TEXT DEFAULT '',
    fb_page_id TEXT DEFAULT '',
    fb_page_token TEXT DEFAULT '',
    tt_open_id TEXT DEFAULT '',
    tt_access_token TEXT DEFAULT '',
    tt_refresh_token TEXT DEFAULT '',
    tt_expires_at TEXT DEFAULT '',
    tt_username TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    text TEXT DEFAULT '',
    media TEXT DEFAULT '[]',
    platforms TEXT DEFAULT '[]',
    scheduled_at TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    ok INTEGER NOT NULL,
    remote_id TEXT DEFAULT '',
    error TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    psid TEXT NOT NULL,
    customer_name TEXT DEFAULT '',
    last_message_at TEXT,
    last_text TEXT DEFAULT '',
    paused_until TEXT DEFAULT '',
    needs_human INTEGER DEFAULT 0,
    unread INTEGER DEFAULT 0,
    UNIQUE (client_id, psid)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    sender TEXT NOT NULL,          -- customer / ai / human / auto
    text TEXT DEFAULT '',
    mid TEXT UNIQUE,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS oauth_states (
    state TEXT PRIMARY KEY,
    client_id INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
"""

CLIENT_FIELDS = [
    "name", "description", "languages", "tone", "fb_page_id", "fb_page_token",
    "tt_open_id", "tt_access_token", "tt_refresh_token", "tt_expires_at", "tt_username",
    "auto_reply", "reply_instructions", "away_message",
]

# 旧数据库升级时补上的字段
CLIENT_MIGRATIONS = {
    "auto_reply": "INTEGER DEFAULT 0",
    "reply_instructions": "TEXT DEFAULT ''",
    "away_message": "TEXT DEFAULT ''",
}


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def connect():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init():
    config.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as c:
        c.executescript(SCHEMA)
        c.execute("PRAGMA journal_mode = WAL")
        have = {r["name"] for r in c.execute("PRAGMA table_info(clients)")}
        for col, ddl in CLIENT_MIGRATIONS.items():
            if col not in have:
                c.execute(f"ALTER TABLE clients ADD COLUMN {col} {ddl}")
        # 上次运行时如果有帖子正在发布中被中断，标记为失败让人工检查，避免重复发布
        c.execute("UPDATE posts SET status='failed' WHERE status='posting'")


# ---------- clients ----------
def list_clients():
    with connect() as c:
        return [dict(r) for r in c.execute("SELECT * FROM clients ORDER BY name")]


def get_client(client_id: int):
    with connect() as c:
        r = c.execute("SELECT * FROM clients WHERE id=?", (client_id,)).fetchone()
        return dict(r) if r else None


def save_client(data: dict, client_id: int | None = None) -> int:
    fields = {k: (data.get(k) if data.get(k) is not None else "") for k in CLIENT_FIELDS if k in data}
    with connect() as c:
        if client_id is None:
            fields.setdefault("name", "未命名")
            cols = ", ".join(fields) + ", created_at"
            marks = ", ".join("?" for _ in fields) + ", ?"
            cur = c.execute(f"INSERT INTO clients ({cols}) VALUES ({marks})",
                            [*fields.values(), now_utc()])
            return cur.lastrowid
        if fields:
            sets = ", ".join(f"{k}=?" for k in fields)
            c.execute(f"UPDATE clients SET {sets} WHERE id=?", [*fields.values(), client_id])
        return client_id


def delete_client(client_id: int):
    with connect() as c:
        c.execute("DELETE FROM clients WHERE id=?", (client_id,))


# ---------- posts ----------
def _post_row(r) -> dict:
    d = dict(r)
    d["media"] = json.loads(d.get("media") or "[]")
    d["platforms"] = json.loads(d.get("platforms") or "[]")
    return d


def create_post(client_id: int, text: str, media: list[str], platforms: list[str],
                scheduled_at: str | None, status: str) -> int:
    with connect() as c:
        cur = c.execute(
            "INSERT INTO posts (client_id, text, media, platforms, scheduled_at, status, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (client_id, text, json.dumps(media), json.dumps(platforms), scheduled_at, status, now_utc()),
        )
        return cur.lastrowid


def update_post(post_id: int, **fields):
    if "media" in fields:
        fields["media"] = json.dumps(fields["media"])
    if "platforms" in fields:
        fields["platforms"] = json.dumps(fields["platforms"])
    sets = ", ".join(f"{k}=?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE posts SET {sets} WHERE id=?", [*fields.values(), post_id])


def get_post(post_id: int):
    with connect() as c:
        r = c.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        return _post_row(r) if r else None


def list_posts(limit: int = 200, client_id: int | None = None):
    q = ("SELECT p.*, c.name AS client_name FROM posts p JOIN clients c ON c.id=p.client_id")
    args: list = []
    if client_id:
        q += " WHERE p.client_id=?"
        args.append(client_id)
    q += " ORDER BY COALESCE(p.scheduled_at, p.created_at) DESC, p.id DESC LIMIT ?"
    args.append(limit)
    with connect() as c:
        return [_post_row(r) for r in c.execute(q, args)]


def delete_post(post_id: int):
    with connect() as c:
        c.execute("DELETE FROM posts WHERE id=?", (post_id,))


def due_post_ids() -> list[int]:
    with connect() as c:
        rows = c.execute(
            "SELECT id FROM posts WHERE status='scheduled' AND scheduled_at<=? ORDER BY scheduled_at",
            (now_utc(),),
        )
        return [r["id"] for r in rows]


def claim_post(post_id: int) -> bool:
    """原子地把帖子从 scheduled 改成 posting，防止重复发布。"""
    with connect() as c:
        cur = c.execute("UPDATE posts SET status='posting' WHERE id=? AND status='scheduled'", (post_id,))
        return cur.rowcount == 1


# ---------- results ----------
def add_result(post_id: int, platform: str, ok: bool, remote_id: str = "", error: str = ""):
    with connect() as c:
        c.execute(
            "INSERT INTO results (post_id, platform, ok, remote_id, error, created_at) VALUES (?,?,?,?,?,?)",
            (post_id, platform, 1 if ok else 0, remote_id or "", error or "", now_utc()),
        )


def results_for(post_id: int):
    with connect() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM results WHERE post_id=? ORDER BY id", (post_id,))]


def succeeded_platforms(post_id: int) -> set[str]:
    with connect() as c:
        return {r["platform"] for r in c.execute(
            "SELECT platform FROM results WHERE post_id=? AND ok=1", (post_id,))}


# ---------- oauth states ----------
def save_state(state: str, client_id: int):
    with connect() as c:
        c.execute("INSERT INTO oauth_states (state, client_id, created_at) VALUES (?,?,?)",
                  (state, client_id, now_utc()))


def pop_state(state: str) -> int | None:
    with connect() as c:
        r = c.execute("SELECT client_id FROM oauth_states WHERE state=?", (state,)).fetchone()
        c.execute("DELETE FROM oauth_states WHERE state=?", (state,))
        return r["client_id"] if r else None


# ---------- Messenger ----------
def client_by_page(page_id: str):
    with connect() as c:
        r = c.execute("SELECT * FROM clients WHERE fb_page_id=? AND fb_page_id!='' LIMIT 1",
                      (str(page_id),)).fetchone()
        return dict(r) if r else None


def get_or_create_conversation(client_id: int, psid: str) -> dict:
    with connect() as c:
        c.execute("INSERT OR IGNORE INTO conversations (client_id, psid, last_message_at) VALUES (?,?,?)",
                  (client_id, psid, now_utc()))
        r = c.execute("SELECT * FROM conversations WHERE client_id=? AND psid=?", (client_id, psid)).fetchone()
        return dict(r)


def get_conversation(conv_id: int):
    with connect() as c:
        r = c.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone()
        return dict(r) if r else None


def update_conversation(conv_id: int, **fields):
    sets = ", ".join(f"{k}=?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE conversations SET {sets} WHERE id=?", [*fields.values(), conv_id])


def list_conversations(client_id: int | None = None, limit: int = 200):
    q = ("SELECT v.*, c.name AS client_name FROM conversations v JOIN clients c ON c.id=v.client_id")
    args: list = []
    if client_id:
        q += " WHERE v.client_id=?"
        args.append(client_id)
    q += " ORDER BY v.needs_human DESC, v.last_message_at DESC LIMIT ?"
    args.append(limit)
    with connect() as c:
        return [dict(r) for r in c.execute(q, args)]


def add_message(conv_id: int, sender: str, text: str, mid: str | None = None) -> bool:
    """保存一条消息；mid 重复（Meta 重发）时返回 False。"""
    with connect() as c:
        try:
            c.execute("INSERT INTO messages (conversation_id, sender, text, mid, created_at) VALUES (?,?,?,?,?)",
                      (conv_id, sender, text, mid or None, now_utc()))
        except sqlite3.IntegrityError:
            return False
        unread = ", unread=unread+1" if sender == "customer" else ""
        c.execute(f"UPDATE conversations SET last_message_at=?, last_text=?{unread} WHERE id=?",
                  (now_utc(), text[:200], conv_id))
        return True


def message_exists(mid: str) -> bool:
    with connect() as c:
        return c.execute("SELECT 1 FROM messages WHERE mid=?", (mid,)).fetchone() is not None


def messages_for(conv_id: int, limit: int = 500):
    with connect() as c:
        rows = c.execute("SELECT * FROM (SELECT * FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT ?)"
                         " ORDER BY id", (conv_id, limit))
        return [dict(r) for r in rows]


def last_message_time(conv_id: int, sender: str) -> str | None:
    with connect() as c:
        r = c.execute("SELECT created_at FROM messages WHERE conversation_id=? AND sender=? ORDER BY id DESC LIMIT 1",
                      (conv_id, sender)).fetchone()
        return r["created_at"] if r else None


def count_needs_human() -> int:
    with connect() as c:
        return c.execute("SELECT COUNT(*) FROM conversations WHERE needs_human=1").fetchone()[0]
