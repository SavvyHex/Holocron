"""Writes pages into Elasticsearch in the document shape Holocron's API reads."""
import hashlib
import time

import requests


class Indexer:
    def __init__(self, es_uri, index):
        self.es = es_uri.rstrip("/")
        self.index = index

    def ensure_index(self):
        if requests.head("%s/%s" % (self.es, self.index), timeout=20).status_code == 200:
            return
        # domain must be a keyword: the UI runs a cardinality aggregation on it.
        body = {"mappings": {"properties": {"data": {"properties": {"info": {"properties": {
            "domain": {"type": "keyword"}}}}}}}}
        r = requests.put("%s/%s" % (self.es, self.index), json=body, timeout=20)
        r.raise_for_status()

    def doc(self, url, domain, page, category):
        return {"data": {"timestamp": int(time.time() * 1000), "info": {
            "title": page["title"], "url": url, "summary": page["summary"], "domain": domain,
            "domain_info": {
                "language": page["language"],
                "category": {"type": category},
                "safety": {"is_safe": True},
                "privacy": {"js": {"fingerprinting": {"is_fingerprinted": page["fingerprinted"]}}},
                "mirror": {"is_mirrored": False, "group": 0},
                "attribution": {"btc": []},
            }}}}

    def put(self, url, domain, page, category):
        doc_id = hashlib.sha1(url.encode()).hexdigest()  # same URL -> overwritten on recrawl
        r = requests.put("%s/%s/_doc/%s" % (self.es, self.index, doc_id),
                         json=self.doc(url, domain, page, category), timeout=30)
        r.raise_for_status()

    def refresh(self):
        requests.post("%s/%s/_refresh" % (self.es, self.index), timeout=30)

    def purge_domain(self, domain):
        """Remove anything already indexed for a domain that later turned out to be unwanted."""
        requests.post("%s/%s/_delete_by_query?refresh=true" % (self.es, self.index),
                      json={"query": {"term": {"data.info.domain": domain}}}, timeout=60)
