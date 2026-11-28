# Holocron (fork of Dizzy)

Dizzy: A search engine for the visible Dark Web. Original project: [IsurangaPerera/dizzy](https://github.com/IsurangaPerera/dizzy) (paper: [Dizzy: Large-Scale Crawling and Analysis of Onion Services](https://arxiv.org/abs/2209.07202)).

## What this fork changes

- `docker-compose.dev.yaml` now includes a local **Elasticsearch 7.17.23** container. The upstream compose files pointed `ES_URI` at QCRI's private crawl cluster (`es.cibr.qcri.org`), which is not publicly reachable, so search was dead on arrival locally.
- Elasticsearch publishes **no host port**; only the API reaches it over the compose network.
- Every other published port binds to **127.0.0.1**, so only your machine can reach the UI (80), web dev server (3000), API (5000), MongoDB (27017) and mongo-express (8081).
- README filename typos fixed: the dev file is `docker-compose.dev.yaml` (not `.yml`).

Out of the box the index is **empty**: the public [dizzy-datasets](https://github.com/cibr-qcri/dizzy-datasets) contain only MD5-hashed domains and labels (no page text or cleartext URLs, by design), so there is nothing bundled to search. Create the index and load your own documents (below).

## Starting

```zsh
# In development (includes local Elasticsearch)
docker compose -f docker-compose.dev.yaml up --build --detach

# First run only: create the index the app expects
docker compose -f docker-compose.dev.yaml exec elasticsearch curl -X PUT http://localhost:9200/darkweb-tor-index-single

# Open http://localhost:3000 and sign up. Accounts are local to your MongoDB; no email needed.
```

In development, use **http://localhost:3000** (the React dev server). The nginx proxy on port 80 follows the production layout and proxies to `web:80`, but the dev server listens on 3000, so the proxy returns 502 Bad Gateway in dev mode. The dev frontend calls the API directly at `http://localhost:5000/api/v1`, so the API's loopback port mapping is required.

## Stopping

```zsh
# Add --volumes to also remove named volumes (mongo data, ES data, node_modules)
docker compose -f docker-compose.dev.yaml down
```

## Loading your own documents

Search reads one Elasticsearch document per crawled page, in this exact shape:

```json
{
  "data": {
    "timestamp": 1630344289262,
    "info": {
      "title": "Example Onion Wiki",
      "url": "http://exampleonionabcdefghijklmnopqrstuvwxyz234567890abcdef.onion/",
      "summary": "A test page indexed locally",
      "domain": "example.onion",
      "domain_info": {
        "language": "en",
        "category": { "type": "index" },
        "safety": { "is_safe": true },
        "privacy": { "js": { "fingerprinting": { "is_fingerprinted": false } } },
        "mirror": { "is_mirrored": false, "group": 0 },
        "attribution": { "btc": [] }
      }
    }
  }
}
```

Notes:

- Documents **without** `data.info.domain_info.language` are excluded from results.
- `category.type` is one of `crypto-service`, `index`, `marketplace`, `pornography`, `forum`, `other`.
- `attribution` may list crypto addresses per currency (e.g. `"btc": ["1abc..."]`); the UI renders counts.

Sanity check with one sample document:

```zsh
docker compose -f docker-compose.dev.yaml exec elasticsearch curl -X POST http://localhost:9200/darkweb-tor-index-single/_doc -H 'Content-Type: application/json' -d '{"data":{"timestamp":1630344289262,"info":{"title":"Example Onion Wiki","url":"http://exampleonionabcdefghijklmnopqrstuvwxyz234567890abcdef.onion/","summary":"A test page indexed locally","domain":"example.onion","domain_info":{"language":"en","category":{"type":"index"},"safety":{"is_safe":true},"privacy":{"js":{"fingerprinting":{"is_fingerprinted":false}}},"mirror":{"is_mirrored":false,"group":0},"attribution":{"btc":[]}}}}}'
docker compose -f docker-compose.dev.yaml exec elasticsearch curl -X POST http://localhost:9200/darkweb-tor-index-single/_refresh
```

Searching `example` in the UI should return one card with all filter badges.

## Production

```zsh
cd /usr/local/dizzy && git pull
docker compose -f docker-compose.prod.yml up --build --detach
```

The production compose still points at QCRI's cluster and its frontend at `https://dizzy.cibr.qcri.org`; use development mode for local runs.

## Crawler (Holocron addition)

The `crawler/` folder fills your local index. It is small on purpose: it fetches pages through a Tor container, drops anything unwanted, and writes the rest to `darkweb-tor-index-single` in the shape the UI reads.

```
seeds.txt -> fetch via Tor (tor:9050) -> safety filter -> parse -> Elasticsearch
              (robots.txt, 5s per site)    (drop + quarantine)   (same doc id on recrawl)
```

Run it (the `crawler` profile keeps it off unless you ask):

```zsh
docker compose -f docker-compose.dev.yaml up -d --build           # the normal stack
docker compose -f docker-compose.dev.yaml --profile crawler up -d --build tor crawler
docker compose -f docker-compose.dev.yaml logs -f crawler         # progress
docker compose -f docker-compose.dev.yaml stop crawler tor        # stop
```

Limits and safety (all adjustable in `docker-compose.dev.yaml` or `crawler/`):

- Starts at `crawler/seeds.txt`, follows links 1 level deep, max 10 pages per site and 100 pages per run.
- GET only, `text/html` only, 1 MB per page, no forms, logins, downloads or images. Honors robots.txt.
- Stores title, a 300 character summary, language and category only, not full page text.
- `crawler/blocked_terms.txt`: a page that matches a term is never stored. Its links are not followed, its whole domain is quarantined and already-indexed pages from it are deleted. Only hashes are logged.
- Only categories in `ALLOWED_CATEGORIES` (`index,forum,other`) are kept. Marketplaces, pornography and crypto services are dropped.
- The keyword filter is English only and is not perfect. Keep the crawl small, read what lands in the index, and add terms.
- Re-crawl: with `--loop` the crawler re-queues pages older than `RECRAWL_HOURS` and runs again every `LOOP_SLEEP_MIN` minutes.

Tests (no Tor or Docker needed): `cd crawler && pip install -r requirements.txt && python -m unittest discover -s tests`
