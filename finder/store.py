"""SQLite storage: a small expiring cache, plus diary entries kept across visits.

A Letterboxd feed only holds a member's latest handful of films, so entries are
kept once seen. A profile gets richer every time it is looked up.
"""
import json
import os
import sqlite3
import threading
import time


KEEP = 150 * 86400  # TMDB's terms allow caching for up to six months


class Store:
    def __init__(self, path):
        if path != ":memory:":
            os.makedirs(os.path.dirname(path), exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT, saved REAL)")
            self._db.execute("DELETE FROM cache WHERE saved < ?", [time.time() - KEEP])
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS diary (username TEXT, guid TEXT, entry TEXT, PRIMARY KEY (username, guid))"
            )

    def get_many(self, keys, max_age):
        """Return {key: value} for the keys that are cached and fresh."""
        keys, found, oldest = list(keys), {}, time.time() - max_age
        with self._lock:
            for i in range(0, len(keys), 500):
                part = keys[i:i + 500]
                marks = ",".join("?" * len(part))
                rows = self._db.execute(
                    f"SELECT key, value FROM cache WHERE saved > ? AND key IN ({marks})", [oldest, *part]
                )
                found.update((k, json.loads(v)) for k, v in rows)
        return found

    def get(self, key, max_age):
        return self.get_many([key], max_age).get(key)

    def put_many(self, items):
        now = time.time()
        with self._lock, self._db:
            self._db.executemany(
                "INSERT OR REPLACE INTO cache VALUES (?, ?, ?)", [(k, json.dumps(v), now) for k, v in items.items()]
            )

    def add_diary(self, username, entries):
        with self._lock, self._db:
            self._db.executemany(
                "INSERT OR REPLACE INTO diary VALUES (?, ?, ?)",
                [(username, e["guid"], json.dumps(e)) for e in entries],
            )

    def diary(self, username):
        with self._lock:
            rows = self._db.execute("SELECT entry FROM diary WHERE username = ?", [username]).fetchall()
        return [json.loads(r[0]) for r in rows]
