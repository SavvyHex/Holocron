"""Content safety filter. Runs BEFORE anything is stored or indexed."""
import hashlib
import re

DEFAULT_ALLOWED = ("index", "forum", "other")

CATEGORY_HINTS = {
    "pornography": ["porn", "xxx", "nsfw", "erotic", "escort", "adult only", "18+"],
    "marketplace": ["add to cart", "checkout", "vendor", "escrow", "buy now", "shop", "marketplace", "price list"],
    "crypto-service": ["bitcoin mixer", "tumbler", "coin mixing", "crypto exchange", "wallet service"],
    "forum": ["forum", "thread", "topics", "replies", "register to post", "message board", "posted by"],
    "index": ["link directory", "onion links", "hidden wiki", "directory of", "search engine", "link list"],
}


def sha(text, n=16):
    return hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()[:n]


def load_lines(path):
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    out.append(line)
    except FileNotFoundError:
        pass
    return out


def classify(title, text):
    blob = (title + " " + text[:6000]).lower()
    best, best_score = "other", 1
    for cat, hints in CATEGORY_HINTS.items():
        score = sum(blob.count(h) for h in hints)
        if score > best_score:
            best, best_score = cat, score
    return best


class SafetyFilter:
    def __init__(self, terms, allowed_categories=DEFAULT_ALLOWED):
        self.allowed = set(allowed_categories)
        self.pattern = None
        if terms:
            alts = "|".join(re.escape(t).replace(r"\ ", r"\s+") for t in terms)
            self.pattern = re.compile(r"(?<!\w)(?:%s)(?!\w)" % alts, re.IGNORECASE)

    def check(self, url, title, text):
        """Return (ok, category, reason). reason is '' when ok."""
        if self.pattern and self.pattern.search(" ".join((url, title, text[:30000]))):
            return False, "", "blocked_term"
        category = classify(title, text)
        if category not in self.allowed:
            return False, category, "category_" + category
        return True, category, ""
