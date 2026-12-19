import math
import random
import sqlite3
import string
from datetime import datetime, timedelta
from config import DB_PATH


def now_iso() -> str:
    return datetime.utcnow().isoformat()


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def gen_code(length: int = 6) -> str:
    chars = string.ascii_letters + string.digits
    return "".join(random.choices(chars, k=length))


def init_db():
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                tg_id INTEGER PRIMARY KEY,
                user_code TEXT UNIQUE NOT NULL,
                username TEXT,
                name TEXT,
                gender TEXT,                         -- M | F
                age INTEGER,
                country TEXT,
                city TEXT,
                province TEXT,
                lat REAL,
                lon REAL,
                photo_file_id TEXT,
                join_date TEXT,
                last_active_at TEXT,
                is_online INTEGER DEFAULT 1,
                in_chat_with INTEGER,
                last_chat_id INTEGER,
                coins INTEGER DEFAULT 0,
                vip_until TEXT,
                same_age_search INTEGER DEFAULT 0,
                silent_until TEXT,                   -- ISO or 'ALWAYS' or NULL
                profile_complete INTEGER DEFAULT 0,
                profile_bonus_paid INTEGER DEFAULT 0,
                likes_count INTEGER DEFAULT 0,
                like_active INTEGER DEFAULT 1,
                view_alarm INTEGER DEFAULT 1,
                like_alarm INTEGER DEFAULT 1,
                invited_by INTEGER,
                invite_bonus_complete_paid INTEGER DEFAULT 0,
                invite_count INTEGER DEFAULT 0,
                secret_code TEXT UNIQUE,
                banned INTEGER DEFAULT 0,
                deleted INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS contacts (
                owner INTEGER NOT NULL,
                target INTEGER NOT NULL,
                created_at TEXT,
                PRIMARY KEY (owner, target)
            );

            CREATE TABLE IF NOT EXISTS blocks (
                owner INTEGER NOT NULL,
                target INTEGER NOT NULL,
                created_at TEXT,
                PRIMARY KEY (owner, target)
            );

            CREATE TABLE IF NOT EXISTS likes (
                from_id INTEGER NOT NULL,
                to_id INTEGER NOT NULL,
                created_at TEXT,
                PRIMARY KEY (from_id, to_id)
            );

            CREATE TABLE IF NOT EXISTS chat_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                from_id INTEGER NOT NULL,
                to_id INTEGER NOT NULL,
                status TEXT DEFAULT 'pending',       -- pending | accepted | declined | expired
                created_at TEXT,
                expires_at TEXT
            );

            CREATE TABLE IF NOT EXISTS coin_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                delta INTEGER NOT NULL,
                balance_after INTEGER NOT NULL,
                reason TEXT,
                ref TEXT,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS purchases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                stars INTEGER NOT NULL,
                coins_granted INTEGER NOT NULL,
                vip_granted INTEGER DEFAULT 0,
                payload TEXT,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reporter_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                reason TEXT,
                text TEXT,
                status TEXT DEFAULT 'open',
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS watches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                watch_type TEXT NOT NULL,            -- online | chat_end
                expires_at TEXT,
                active INTEGER DEFAULT 1,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_a INTEGER NOT NULL,
                user_b INTEGER NOT NULL,
                started_at TEXT,
                ended_at TEXT,
                secure_a INTEGER DEFAULT 0,
                secure_b INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS relay_map (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                my_msg_id INTEGER,
                partner_msg_id INTEGER,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS queued_dms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                from_id INTEGER NOT NULL,
                to_id INTEGER NOT NULL,
                text TEXT,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS match_queue (
                tg_id INTEGER PRIMARY KEY,
                wanted_gender TEXT,                  -- M | F | ANY
                same_age INTEGER DEFAULT 0,
                vip_priority INTEGER DEFAULT 0,
                enqueued_at TEXT
            );
        """)
        conn.commit()


def create_user(tg_id: int, username: str | None, invited_by: int | None = None):
    with get_conn() as conn:
        row = conn.execute("SELECT tg_id FROM users WHERE tg_id = ?", (tg_id,)).fetchone()
        if row:
            return
        user_code = gen_code(6)
        secret_code = gen_code(8)
        now = now_iso()
        conn.execute(
            """
            INSERT INTO users (tg_id, user_code, username, join_date, last_active_at, is_online, invited_by, secret_code)
            VALUES (?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (tg_id, user_code, username, now, now, invited_by, secret_code),
        )
        conn.commit()


def get_user(tg_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM users WHERE tg_id = ? AND deleted = 0", (tg_id,)
        ).fetchone()


def get_user_by_code(code: str):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM users WHERE LOWER(user_code) = LOWER(?) AND deleted = 0", (code,)
        ).fetchone()


def get_user_by_secret(secret_code: str):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM users WHERE secret_code = ? AND deleted = 0", (secret_code,)
        ).fetchone()


def touch_active(tg_id: int, username: str | None = None):
    with get_conn() as conn:
        if username is not None:
            conn.execute(
                "UPDATE users SET last_active_at = ?, is_online = 1, username = ? WHERE tg_id = ?",
                (now_iso(), username, tg_id),
            )
        else:
            conn.execute(
                "UPDATE users SET last_active_at = ?, is_online = 1 WHERE tg_id = ?",
                (now_iso(), tg_id),
            )
        conn.commit()


def update_field(tg_id: int, field: str, value):
    allowed = {
        "name", "gender", "age", "country", "city", "province", "lat", "lon",
        "photo_file_id", "same_age_search", "silent_until", "profile_complete",
        "profile_bonus_paid", "like_active", "view_alarm", "like_alarm",
        "vip_until", "in_chat_with", "last_chat_id", "invite_bonus_complete_paid",
        "invite_count", "banned", "deleted",
    }
    if field not in allowed:
        raise ValueError(f"Field not allowed: {field}")
    with get_conn() as conn:
        conn.execute(f"UPDATE users SET {field} = ? WHERE tg_id = ?", (value, tg_id))
        conn.commit()


def adjust_coins(tg_id: int, delta: int, reason: str, ref: str = "") -> tuple[bool, int]:
    """Atomic coin adjustment. Returns (success, new_balance)."""
    with get_conn() as conn:
        row = conn.execute("SELECT coins FROM users WHERE tg_id = ?", (tg_id,)).fetchone()
        if not row:
            return False, 0
        bal = row["coins"]
        new_bal = bal + delta
        if new_bal < 0:
            return False, bal
        conn.execute("UPDATE users SET coins = ? WHERE tg_id = ?", (new_bal, tg_id))
        conn.execute(
            "INSERT INTO coin_ledger (user_id, delta, balance_after, reason, ref, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (tg_id, delta, new_bal, reason, ref, now_iso()),
        )
        conn.commit()
        return True, new_bal


def is_vip(user_row) -> bool:
    if not user_row or not user_row["vip_until"]:
        return False
    try:
        return datetime.fromisoformat(user_row["vip_until"]) > datetime.utcnow()
    except Exception:
        return False


def is_silent(user_row) -> bool:
    val = user_row["silent_until"] if user_row else None
    if not val:
        return False
    if val == "ALWAYS":
        return True
    try:
        return datetime.fromisoformat(val) > datetime.utcnow()
    except Exception:
        return False


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def wipe_user(tg_id: int):
    with get_conn() as conn:
        for q in [
            ("DELETE FROM contacts WHERE owner = ? OR target = ?", (tg_id, tg_id)),
            ("DELETE FROM blocks WHERE owner = ? OR target = ?", (tg_id, tg_id)),
            ("DELETE FROM likes WHERE from_id = ? OR to_id = ?", (tg_id, tg_id)),
            ("DELETE FROM watches WHERE owner_id = ? OR target_id = ?", (tg_id, tg_id)),
            ("DELETE FROM match_queue WHERE tg_id = ?", (tg_id,)),
            ("DELETE FROM chat_requests WHERE from_id = ? OR to_id = ?", (tg_id, tg_id)),
            ("DELETE FROM coin_ledger WHERE user_id = ?", (tg_id,)),
            ("DELETE FROM users WHERE tg_id = ?", (tg_id,)),
        ]:
            conn.execute(q[0], q[1])
        conn.commit()


def is_blocked(u1: int, u2: int) -> bool:
    with get_conn() as conn:
        r = conn.execute(
            "SELECT 1 FROM blocks WHERE (owner = ? AND target = ?) OR (owner = ? AND target = ?)",
            (u1, u2, u2, u1),
        ).fetchone()
        return r is not None


def toggle_like(from_id: int, to_id: int) -> tuple[bool, int]:
    """Returns (now_liked, new_count)."""
    with get_conn() as conn:
        ex = conn.execute(
            "SELECT 1 FROM likes WHERE from_id = ? AND to_id = ?", (from_id, to_id)
        ).fetchone()
        if ex:
            conn.execute("DELETE FROM likes WHERE from_id = ? AND to_id = ?", (from_id, to_id))
            conn.execute("UPDATE users SET likes_count = MAX(0, likes_count - 1) WHERE tg_id = ?", (to_id,))
            now_liked = False
        else:
            conn.execute(
                "INSERT INTO likes (from_id, to_id, created_at) VALUES (?, ?, ?)",
                (from_id, to_id, now_iso()),
            )
            conn.execute("UPDATE users SET likes_count = likes_count + 1 WHERE tg_id = ?", (to_id,))
            now_liked = True
        cnt = conn.execute("SELECT likes_count FROM users WHERE tg_id = ?", (to_id,)).fetchone()["likes_count"]
        conn.commit()
        return now_liked, cnt


def enqueue_match(tg_id: int, wanted_gender: str, same_age: bool, vip_priority: bool):
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO match_queue (tg_id, wanted_gender, same_age, vip_priority, enqueued_at) VALUES (?, ?, ?, ?, ?)",
            (tg_id, wanted_gender, 1 if same_age else 0, 1 if vip_priority else 0, now_iso()),
        )
        conn.commit()


def dequeue_match(tg_id: int):
    with get_conn() as conn:
        conn.execute("DELETE FROM match_queue WHERE tg_id = ?", (tg_id,))
        conn.commit()


def create_chat(u1: int, u2: int) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO chats (user_a, user_b, started_at) VALUES (?, ?, ?)",
            (u1, u2, now_iso()),
        )
        chat_id = cur.lastrowid
        conn.execute("UPDATE users SET in_chat_with = ?, last_chat_id = ? WHERE tg_id = ?", (u2, chat_id, u1))
        conn.execute("UPDATE users SET in_chat_with = ?, last_chat_id = ? WHERE tg_id = ?", (u1, chat_id, u2))
        conn.execute("DELETE FROM match_queue WHERE tg_id IN (?, ?)", (u1, u2))
        conn.commit()
        return chat_id


def end_chat(chat_id: int, u1: int, u2: int):
    with get_conn() as conn:
        conn.execute("UPDATE chats SET ended_at = ? WHERE id = ?", (now_iso(), chat_id))
        conn.execute("UPDATE users SET in_chat_with = NULL WHERE tg_id IN (?, ?)", (u1, u2))
        conn.commit()
