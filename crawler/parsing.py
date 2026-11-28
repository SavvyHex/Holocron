"""Turn raw HTML into the fields Holocron indexes. Text only: no files, images or forms are kept."""
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

try:
    from langdetect import DetectorFactory, detect
    DetectorFactory.seed = 0
except Exception:  # pragma: no cover
    detect = None

ONION_RE = re.compile(r"^[a-z2-7]{56}\.onion$")
SKIP_EXT = re.compile(r"\.(jpg|jpeg|png|gif|webp|svg|ico|pdf|zip|rar|7z|gz|tar|iso|exe|mp3|mp4|avi|mkv|webm|css|js|apk|torrent)$", re.I)
SKIP_PATH = re.compile(r"(login|logout|signin|signup|register|account|password|checkout|cart|download)", re.I)
FINGERPRINT_HINTS = ("canvas.todataurl", "fingerprint", "webgl", "audiocontext", "getclientrects")


def is_allowed_host(host, allow_non_onion=False):
    host = (host or "").lower()
    return bool(ONION_RE.match(host)) or (allow_non_onion and host in ("127.0.0.1", "localhost"))


def normalize(url, allow_non_onion=False):
    """Canonical URL or None if it is not a crawlable http(s) onion URL."""
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not is_allowed_host(p.hostname, allow_non_onion):
        return None
    if SKIP_EXT.search(p.path) or SKIP_PATH.search(p.path):
        return None
    path = p.path or "/"
    return urlunsplit((p.scheme, p.netloc.lower(), path, p.query, ""))


def parse_page(html, url, allow_non_onion=False, max_links=40):
    soup = BeautifulSoup(html, "html.parser")
    scripts = " ".join(s.get_text(" ") for s in soup.find_all("script")).lower()
    fingerprinted = any(h in scripts for h in FINGERPRINT_HINTS)
    links = []
    seen = set()
    for a in soup.find_all("a", href=True):
        u = normalize(urljoin(url, a["href"]), allow_non_onion)
        if u and u not in seen:
            seen.add(u)
            links.append(u)
        if len(links) >= max_links:
            break
    title = (soup.title.get_text(" ", strip=True) if soup.title else "")[:200]
    desc = ""
    m = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    if m and m.get("content"):
        desc = m["content"].strip()
    for t in soup(["script", "style", "noscript", "form", "input", "textarea", "iframe"]):
        t.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    summary = (desc or text)[:300]
    lang = "unknown"
    if detect and len(text) >= 40:
        try:
            lang = detect(text[:3000])
        except Exception:
            pass
    return {"title": title or url, "text": text[:30000], "summary": summary, "links": links,
            "language": lang, "fingerprinted": fingerprinted}
