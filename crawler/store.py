"""SQLite frontier + skip log. Skipped content is logged by hash only, never by URL."""
import sqlite3
import time
from urllib.parse import urlsplit

from safety import sha


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS pages(
            url TEXT PRIMARY KEY, domain TEXT, depth INTEGER, status TEXT,
            fetched_at REAL, attempts INTEGER DEFAULT 0, added_at REAL);
        CREATE INDEX IF NOT EXISTS pages_status ON pages(status, depth);
        CREATE TABLE IF NOT EXISTS quarantine(domain_hash TEXT PRIMARY KEY, reason TEXT, ts REAL);
        CREATE TABLE IF NOT EXISTS skiplog(url_hash TEXT, domain_hash TEXT, reason TEXT, ts REAL);
        """)
        self.db.commit()

    def domain_of(self, url):
        return urlsplit(url).netloc.lower()

    def is_quarantined(self, domain):
        return self.db.execute("SELECT 1 FROM quarantine WHERE domain_hash=?", (sha(domain),)).fetchone() is not None

    def add_url(self, url, depth):
        d = self.domain_of(url)
        if self.is_quarantined(d):
            return False
        cur = self.db.execute("INSERT OR IGNORE INTO pages(url,domain,depth,status,added_at) VALUES(?,?,?,'queued',?)",
                              (url, d, depth, time.time()))
        return cur.rowcount > 0

    def claim(self, n, per_domain_cap):
        rows = self.db.execute("""
            SELECT url, domain, depth FROM pages p WHERE status='queued'
              AND (SELECT COUNT(*) FROM pages q WHERE q.domain=p.domain AND q.status IN ('done','fetching')) < ?
            ORDER BY depth, added_at LIMIT ?""", (per_domain_cap, n)).fetchall()
        for url, _, _ in rows:
            self.db.execute("UPDATE pages SET status='fetching' WHERE url=?", (url,))
        self.db.commit()
        return rows

    def finish(self, url, status):
        self.db.execute("UPDATE pages SET status=?, fetched_at=?, attempts=attempts+1 WHERE url=?",
                        (status, time.time(), url))
        self.db.commit()

    def requeue_failed(self, max_attempts=3):
        self.db.execute("UPDATE pages SET status='queued' WHERE status='failed' AND attempts<?", (max_attempts,))
        self.db.commit()

    def skip(self, url, reason, quarantine_domain=True):
        """Drop a page: forget the URL itself, keep only hashes."""
        d = self.domain_of(url)
        self.db.execute("INSERT INTO skiplog VALUES(?,?,?,?)", (sha(url), sha(d), reason, time.time()))
        if quarantine_domain:
            self.db.execute("INSERT OR REPLACE INTO quarantine VALUES(?,?,?)", (sha(d), reason, time.time()))
            self.db.execute("DELETE FROM pages WHERE domain=?", (d,))
        else:
            self.db.execute("DELETE FROM pages WHERE url=?", (url,))
        self.db.commit()

    def requeue_stale(self, older_than_hours):
        cutoff = time.time() - older_than_hours * 3600
        cur = self.db.execute("UPDATE pages SET status='queued' WHERE status='done' AND fetched_at<?", (cutoff,))
        self.db.commit()
        return cur.rowcount

    def stats(self):
        s = dict(self.db.execute("SELECT status, COUNT(*) FROM pages GROUP BY status").fetchall())
        s["quarantined_domains"] = self.db.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0]
        s["skips"] = self.db.execute("SELECT COUNT(*) FROM skiplog").fetchone()[0]
        return s

    def skip_summary(self):
        return self.db.execute("SELECT reason, COUNT(*) FROM skiplog GROUP BY reason").fetchall()
