import sqlite3
from pathlib import Path


class Database:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True) if Path(path).parent != Path(".") else None

    def _connect(self):
        return sqlite3.connect(self.path)

    def initialize(self):
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sent_listings (
                    listing_id TEXT PRIMARY KEY,
                    url TEXT,
                    sent_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS chats (
                    chat_id INTEGER PRIMARY KEY,
                    added_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)

    def was_sent(self, listing_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM sent_listings WHERE listing_id = ?",
                (listing_id,),
            ).fetchone()
        return row is not None

    def mark_sent(self, listing_id: str, url: str):
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO sent_listings (listing_id, url) VALUES (?, ?)",
                (listing_id, url),
            )

    def add_chat(self, chat_id: int):
        with self._connect() as conn:
            conn.execute("INSERT OR IGNORE INTO chats (chat_id) VALUES (?)", (chat_id,))

    def get_chat_ids(self):
        with self._connect() as conn:
            rows = conn.execute("SELECT chat_id FROM chats").fetchall()
        return [row[0] for row in rows]
