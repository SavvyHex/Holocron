"""Holocron crawler: fetch onion pages through Tor, filter, parse, index into Elasticsearch.

Small by design: text/html only, GET only, no forms or logins, depth and page caps,
and a safety filter that drops (never stores) anything that matches blocked terms
or an unwanted category.
"""
import argparse
import os
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib import robotparser
from urllib.parse import urlsplit

import requests

from indexer import Indexer
from parsing import is_allowed_host, normalize, parse_page
from safety import DEFAULT_ALLOWED, SafetyFilter, load_lines
from store import Store

HERE = os.path.dirname(os.path.abspath(__file__))


def env(name, default):
    return os.environ.get(name, default)


class Config:
    def __init__(self):
        self.es_uri = env("ES_URI", "http://elasticsearch:9200")
        self.index = env("ES_CRAWLER_INDEX", "darkweb-tor-index-single")
        self.proxy = env("TOR_SOCKS", "socks5h://tor:9050")  # empty = direct (tests only)
        self.db_path = env("CRAWLER_DB", "/data/frontier.db")
        self.seeds = env("SEEDS_FILE", os.path.join(HERE, "seeds.txt"))
        self.terms = env("BLOCKED_TERMS_FILE", os.path.join(HERE, "blocked_terms.txt"))
        self.allowed = tuple(c.strip() for c in env("ALLOWED_CATEGORIES", ",".join(DEFAULT_ALLOWED)).split(",") if c.strip())
        self.max_pages = int(env("MAX_PAGES_PER_RUN", "100"))
        self.max_depth = int(env("MAX_DEPTH", "1"))
        self.per_domain = int(env("MAX_PAGES_PER_DOMAIN", "10"))
        self.workers = int(env("WORKERS", "4"))
        self.delay = float(env("DOMAIN_DELAY_SEC", "5"))
        self.timeout = int(env("FETCH_TIMEOUT_SEC", "60"))
        self.max_bytes = int(env("MAX_BYTES", "1000000"))
        self.recrawl_hours = float(env("RECRAWL_HOURS", "24"))
        self.loop_minutes = float(env("LOOP_SLEEP_MIN", "60"))
        self.allow_non_onion = env("ALLOW_NON_ONION_FOR_TESTS", "") == "1"


class Fetcher:
    UA = "HolocronCrawler/0.1 (personal research; text only)"

    def __init__(self, cfg):
        self.cfg = cfg
        self.proxies = {"http": cfg.proxy, "https": cfg.proxy} if cfg.proxy else None
        self.last = {}
        self.lock = threading.Lock()
        self.robots = {}

    def _wait(self, host):
        with self.lock:
            now = time.time()
            ready = max(now, self.last.get(host, 0) + self.cfg.delay)
            self.last[host] = ready
        if ready > now:
            time.sleep(ready - now)

    def _get(self, url, **kw):
        return requests.get(url, headers={"User-Agent": self.UA}, proxies=self.proxies,
                            timeout=self.cfg.timeout, allow_redirects=False, **kw)

    def allowed_by_robots(self, url):
        p = urlsplit(url)
        key = p.scheme + "://" + p.netloc
        rp = self.robots.get(key)
        if rp is None:
            rp = robotparser.RobotFileParser()
            try:
                self._wait(p.netloc)
                r = self._get(key + "/robots.txt")
                if r.status_code == 200:
                    rp.parse(r.text.splitlines()[:500])
                else:
                    rp.parse([])
            except requests.RequestException:
                rp.parse([])
            self.robots[key] = rp
        return rp.can_fetch(self.UA, url)

    def fetch(self, url):
        """Return (html, final_url) or raise. Follows at most 3 redirects, onion hosts only."""
        for _ in range(4):
            self._wait(urlsplit(url).netloc)
            r = self._get(url, stream=True)
            if r.status_code in (301, 302, 303, 307, 308):
                nxt = normalize(requests.compat.urljoin(url, r.headers.get("Location", "")), self.cfg.allow_non_onion)
                r.close()
                if not nxt:
                    raise ValueError("redirect_off_onion")
                url = nxt
                continue
            if r.status_code != 200:
                r.close()
                raise ValueError("http_%d" % r.status_code)
            if "html" not in r.headers.get("Content-Type", "").lower():
                r.close()
                raise ValueError("not_html")
            body = b""
            for chunk in r.iter_content(65536):
                body += chunk
                if len(body) >= self.cfg.max_bytes:
                    break
            r.close()
            return body.decode(r.encoding or "utf-8", errors="replace"), url
        raise ValueError("too_many_redirects")


def wait_for_tor(cfg):
    if not cfg.proxy:
        return
    host = urlsplit(cfg.proxy).hostname
    port = urlsplit(cfg.proxy).port or 9050
    print("[crawler] waiting for Tor at %s:%s ..." % (host, port), flush=True)
    deadline = time.time() + 300
    while time.time() < deadline:
        try:
            socket.create_connection((host, port), timeout=3).close()
            r = requests.get("http://check.torproject.org/api/ip", proxies={"http": cfg.proxy, "https": cfg.proxy}, timeout=30)
            if r.ok and r.json().get("IsTor"):
                print("[crawler] Tor is up (exit IP %s)" % r.json().get("IP"), flush=True)
                return
        except Exception:
            pass
        time.sleep(5)
    print("[crawler] Tor did not become ready in 5 minutes; continuing anyway", flush=True)


def wait_for_es(indexer):
    for i in range(120):
        try:
            indexer.ensure_index()
            print("[crawler] Elasticsearch is ready", flush=True)
            return
        except Exception:
            if i % 6 == 0:  # Elasticsearch needs up to a minute to boot; log every 30s, not every 5s
                print("[crawler] waiting for Elasticsearch to start ...", flush=True)
            time.sleep(5)
    raise SystemExit("Elasticsearch never became ready")


def load_seeds(cfg, store):
    n = 0
    for line in load_lines(cfg.seeds):
        u = normalize(line, cfg.allow_non_onion)
        if u and store.add_url(u, 0):
            n += 1
    store.db.commit()
    return n


def process(url, depth, html, final_url, cfg, store, flt, indexer, counters):
    page = parse_page(html, final_url, cfg.allow_non_onion)
    ok, category, reason = flt.check(final_url, page["title"], page["text"])
    if not ok:
        # Skipped pages are dropped and their whole domain is quarantined (blocked term or unwanted category).
        store.skip(url, reason)
        if final_url != url:
            store.skip(final_url, reason)
        try:
            indexer.purge_domain(urlsplit(final_url).netloc.lower())
        except requests.RequestException:
            print("[crawler] could not purge quarantined domain from the index", flush=True)
        counters["skipped"] += 1
        return
    domain = urlsplit(final_url).netloc.lower()
    indexer.put(final_url, domain, page, category)
    store.finish(url, "done")
    counters["indexed"] += 1
    if depth < cfg.max_depth:
        for link in page["links"]:
            store.add_url(link, depth + 1)


def run_once(cfg, store, flt, indexer, fetcher, max_pages=None):
    max_pages = max_pages or cfg.max_pages
    counters = {"indexed": 0, "skipped": 0, "failed": 0}
    attempted = 0
    with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        while attempted < max_pages:
            batch = store.claim(min(cfg.workers * 2, max_pages - attempted), cfg.per_domain)
            if not batch:
                break
            attempted += len(batch)

            def work(item):
                url, domain, depth = item
                if not fetcher.allowed_by_robots(url):
                    return item, None, None, "robots"
                try:
                    html, final = fetcher.fetch(url)
                    return item, html, final, None
                except Exception as e:  # network, http status, size
                    return item, None, None, str(e)[:80] or type(e).__name__

            for fut in as_completed([pool.submit(work, it) for it in batch]):
                (url, domain, depth), html, final, err = fut.result()
                if err:
                    store.finish(url, "robots" if err == "robots" else "failed")
                    counters["failed"] += 1
                    continue
                if urlsplit(final).netloc.lower() != domain and store.is_quarantined(urlsplit(final).netloc.lower()):
                    store.finish(url, "failed")
                    continue
                try:
                    process(url, depth, html, final, cfg, store, flt, indexer, counters)
                except requests.RequestException as e:
                    store.finish(url, "failed")
                    counters["failed"] += 1
                    print("[crawler] index error: %s" % type(e).__name__, flush=True)
            print("[crawler] progress: %s | frontier %s" % (counters, store.stats()), flush=True)
    indexer.refresh()
    return counters


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", action="store_true", help="re-crawl forever on a schedule")
    ap.add_argument("--max-pages", type=int)
    ap.add_argument("--max-depth", type=int)
    args = ap.parse_args()
    cfg = Config()
    if args.max_depth is not None:
        cfg.max_depth = args.max_depth
    store = Store(cfg.db_path)
    flt = SafetyFilter(load_lines(cfg.terms), cfg.allowed)
    indexer = Indexer(cfg.es_uri, cfg.index)
    fetcher = Fetcher(cfg)
    wait_for_es(indexer)
    wait_for_tor(cfg)
    while True:
        print("[crawler] seeded %d new start URLs" % load_seeds(cfg, store), flush=True)
        store.requeue_failed()
        t0 = time.time()
        c = run_once(cfg, store, flt, indexer, fetcher, args.max_pages)
        print("[crawler] RUN DONE in %ds: %s | skip reasons %s | frontier %s" %
              (time.time() - t0, c, store.skip_summary(), store.stats()), flush=True)
        if not args.loop:
            return
        print("[crawler] re-queued %d stale pages (older than %sh)" % (store.requeue_stale(cfg.recrawl_hours), cfg.recrawl_hours), flush=True)
        time.sleep(cfg.loop_minutes * 60)


if __name__ == "__main__":
    main()
