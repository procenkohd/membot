"""Постоянное хранилище данных кнопок под сгенерированными мемами."""

from __future__ import annotations

import json
import random
import sqlite3
import time
from typing import Optional

from storage import data_path


DB_FILE = data_path("renders.sqlite3")
RENDER_HISTORY_LIMIT = 20


def _connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB_FILE)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS renders (
            render_id TEXT PRIMARY KEY,
            chat_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            payload TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
        """
    )
    return db


def save(render_id: str, chat_id: int, user_id: int, entry: dict) -> None:
    """Сохраняет рендер и оставляет только последние записи пользователя."""
    db = _connect()
    try:
        db.execute(
            """
            INSERT INTO renders(render_id, chat_id, user_id, payload, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(render_id) DO UPDATE SET
                chat_id=excluded.chat_id,
                user_id=excluded.user_id,
                payload=excluded.payload,
                created_at=excluded.created_at
            """,
            (render_id, chat_id, user_id,
             json.dumps(entry, ensure_ascii=False, separators=(",", ":")),
             time.time_ns()),
        )
        db.execute(
            """
            DELETE FROM renders
            WHERE render_id IN (
                SELECT render_id FROM renders
                WHERE chat_id=? AND user_id=?
                ORDER BY created_at DESC
                LIMIT -1 OFFSET ?
            )
            """,
            (chat_id, user_id, RENDER_HISTORY_LIMIT),
        )
        db.commit()
    finally:
        db.close()


def get(render_id: str, chat_id: int, user_id: int) -> Optional[dict]:
    db = _connect()
    try:
        row = db.execute(
            """
            SELECT payload FROM renders
            WHERE render_id=? AND chat_id=? AND user_id=?
            """,
            (render_id, chat_id, user_id),
        ).fetchone()
    finally:
        db.close()
    if not row:
        return None
    try:
        return json.loads(row[0])
    except (TypeError, json.JSONDecodeError):
        return None


def preferences(user_id: int, kind: str, *, last=None, toggle=None):
    """Per-user style numbers only. Preferences survive render history cleanup."""
    db = _connect()
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS styles (
                user_id INTEGER, kind TEXT, last INTEGER, stars TEXT NOT NULL,
                PRIMARY KEY (user_id, kind))""")
            if toggle is not None or last is not None:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT last, stars FROM styles WHERE user_id=? AND kind=?",
                             (user_id, kind)).fetchone()
            current, stars = (row[0], json.loads(row[1])) if row else (None, [])
            if toggle is not None:
                if toggle in stars:
                    stars.remove(toggle)
                else:
                    stars.append(toggle)
            if last is not None:
                current = last
            if toggle is not None or last is not None:
                db.execute("INSERT OR REPLACE INTO styles VALUES (?, ?, ?, ?)",
                           (user_id, kind, current, json.dumps(stars)))
            return current, stars
    finally:
        db.close()


def draw_holiday(user_id: int, size: int, avoid=None, *, featured=()) -> int:
    """Draw without replacement, even after a restart or an expansion of the deck."""
    db = _connect()
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS holiday_decks (
                user_id INTEGER PRIMARY KEY, size INTEGER, remaining TEXT, last INTEGER)""")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT size, remaining, last FROM holiday_decks WHERE user_id=?",
                             (user_id,)).fetchone()
            count, data, last = row or (0, "[]", None)
            remaining = [i for i in json.loads(data) if i < size]
            if count < size:
                remaining.extend(range(count, size))
            if not remaining:
                remaining = list(range(size))
            candidates = [i for i in remaining if i not in (last, avoid)]
            if featured and candidates:
                # Give the curated set half the draws while both pools have cards.
                curated = random.random() < .5
                pool = [i for i in candidates if (i in featured) == curated]
                candidates = pool or candidates
            chosen = random.choice(candidates or remaining)
            remaining.remove(chosen)
            db.execute("INSERT OR REPLACE INTO holiday_decks VALUES (?, ?, ?, ?)",
                       (user_id, size, json.dumps(remaining, separators=(",", ":")), chosen))
            return chosen
    finally:
        db.close()
