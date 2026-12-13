"""Bounded, disposable public asset store. No request headers or session data."""

import hashlib
import sqlite3
import time

LIMIT = 128 * 1024 * 1024


def digest(build, path, mime, expiry, body):
    h = hashlib.sha256(f"{build}|{path}|{mime}|{expiry}|".encode())
    h.update(body)
    return h.digest()


class AssetStore:
    def __init__(self, directory):
        self.directory = directory
        self.db = None

    def open(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        db = self.db = sqlite3.connect(self.directory / "assets.db", timeout=0.1)
        db.execute("PRAGMA journal_mode=MEMORY")
        page = db.execute("PRAGMA page_size").fetchone()[0]
        pages = db.execute(f"PRAGMA max_page_count={LIMIT // page}").fetchone()[0]
        if pages * page > LIMIT:
            raise ValueError("Cache exceeds capacity")
        db.execute("""CREATE TABLE IF NOT EXISTS assets (
            build TEXT, path TEXT, mime TEXT, expiry INTEGER, body BLOB, checksum BLOB,
            PRIMARY KEY (build, path))""")

    def get(self, build, path, limit):
        row = self.db.execute(
            "SELECT mime, expiry, body, checksum FROM assets WHERE build=? AND path=? AND length(body)<=?",
            (build, path, limit),
        ).fetchone()
        if row:
            mime, expiry, body, checksum = row
            ttl = expiry - time.time()
            if 0 < ttl <= 1800 and digest(build, path, mime, expiry, body) == checksum:
                return body, mime, ttl

    def put(self, build, path, mime, ttl, body):
        expiry = int(time.time() + ttl)
        checksum = digest(build, path, mime, expiry, body)
        with self.db:
            self.db.execute("DELETE FROM assets WHERE expiry <= ?", (time.time(),))
        # Account for index pages and fragmentation using the actual SQLite limit.
        while True:
            try:
                with self.db:
                    self.db.execute(
                        "INSERT OR REPLACE INTO assets VALUES (?,?,?,?,?,?)",
                        (build, path, mime, expiry, body, checksum),
                    )
                return
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode != sqlite3.SQLITE_FULL:
                    raise
                with self.db:
                    removed = self.db.execute(
                        "DELETE FROM assets WHERE rowid IN (SELECT rowid FROM assets ORDER BY expiry LIMIT 16)"
                    )
                    if not removed.rowcount:
                        return

    def close(self):
        if self.db:
            self.db.close()
