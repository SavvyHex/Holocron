"""End-to-end test with a fake site and a fake Elasticsearch on localhost (no Tor, no Docker).
Run: cd crawler && python -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import crawler as C  # noqa: E402
from indexer import Indexer  # noqa: E402
from safety import SafetyFilter, load_lines  # noqa: E402
from store import Store  # noqa: E402

PAGES = {}
ES_DOCS = {}
ES_INDEX_CREATED = []
PURGES = []


def page(title, body, links=()):
    a = "".join('<a href="%s">l</a>' % l for l in links)
    return "<html><head><title>%s</title></head><body><p>%s</p>%s</body></html>" % (title, body, a)


class Site(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        if self.path == "/robots.txt":
            self.send_response(404); self.end_headers(); return
        html = PAGES.get(self.path)
        if html is None:
            self.send_response(404); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers()
        self.wfile.write(html.encode())


class FakeES(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _ok(self, code=200, body=b"{}"):
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)

    def do_HEAD(self):
        self.send_response(200 if ES_INDEX_CREATED else 404); self.end_headers()

    def do_PUT(self):
        n = int(self.headers.get("Content-Length", 0)); body = json.loads(self.rfile.read(n) or b"{}")
        if "/_doc/" in self.path:
            ES_DOCS[self.path.split("/_doc/")[1]] = body
        else:
            ES_INDEX_CREATED.append(body)
        self._ok()

    def do_POST(self):
        if "_delete_by_query" in self.path:
            PURGES.append(self.path)
        self._ok()


def serve(handler):
    s = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


class CrawlTest(unittest.TestCase):
    def test_end_to_end(self):
        site, es = serve(Site), serve(FakeES)
        base = "http://127.0.0.1:%d" % site.server_port
        PAGES.update({
            "/": page("Tor Docs Home", "A community wiki of hidden service guides and documentation. " * 3, ["/a", "/bad", "/shop", "/login", "/x.zip"]),
            "/a": page("Guide", "How to set up a hidden service. A plain readable guide for beginners in English."),
            "/bad": page("Totally normal", "welcome, here you can buy cocaine and more"),
            "/shop": page("Shop", "add to cart checkout vendor escrow buy now shop marketplace price list " * 2),
        })
        os.environ.update({"ALLOW_NON_ONION_FOR_TESTS": "1", "TOR_SOCKS": "", "DOMAIN_DELAY_SEC": "0",
                           "MAX_DEPTH": "1", "WORKERS": "2"})
        cfg = C.Config()
        tmp = tempfile.mkdtemp()
        cfg.db_path = os.path.join(tmp, "f.db")
        store = Store(cfg.db_path)
        self.assertTrue(store.add_url(base + "/", 0))
        flt = SafetyFilter(load_lines(cfg.terms), cfg.allowed)
        idx = Indexer("http://127.0.0.1:%d" % es.server_port, "test-index")
        idx.ensure_index()
        self.assertEqual(ES_INDEX_CREATED[0]["mappings"]["properties"]["data"]["properties"]["info"]["properties"]["domain"]["type"], "keyword")
        counters = C.run_once(cfg, store, flt, idx, C.Fetcher(cfg), 20)
        urls = sorted(d["data"]["info"]["url"] for d in ES_DOCS.values())
        # home + /a indexed. /bad (blocked term) and /shop (marketplace) dropped. /login and .zip never queued.
        self.assertEqual(urls, [base + "/", base + "/a"])
        self.assertEqual(counters["indexed"], 2)
        self.assertEqual(counters["skipped"], 2)
        self.assertTrue(PURGES, "quarantined domain should be purged from the index")
        d = next(iter(ES_DOCS.values()))["data"]
        self.assertIn("timestamp", d)
        di = d["info"]["domain_info"]
        for k in ("language", "category", "safety", "privacy", "mirror", "attribution"):
            self.assertIn(k, di)
        self.assertEqual(store.stats().get("quarantined_domains"), 1)  # same host:port, whole domain quarantined
        # Nothing about skipped pages is stored in cleartext.
        rows = store.db.execute("SELECT url FROM pages").fetchall()
        self.assertFalse(any("/bad" in r[0] or "/shop" in r[0] for r in rows))


if __name__ == "__main__":
    unittest.main()
