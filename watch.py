"""
watch.py — standalone 4Sale price-drop & new-listing watcher.

Cron-ready, depends only on `forsale_client` (httpx). It keeps a small JSON
state file between runs and reports, per watch:
  * PRICE DROP  — a tracked listing's price fell
  * PRICE RISE  — a tracked listing's price rose
  * NEW         — a newly appearing listing matching the watch (optionally under a price cap)
  * GONE        — a previously seen listing that disappeared

Define watches in `watches.json` (auto-created with an example on first run):

[
  {"name": "iPhone 15 under 200", "type": "search", "query": "iphone 15",
   "category_id": 99, "max_price": 200, "pages": 2},
  {"name": "My shortlist", "type": "listings", "ids": [20850451, 20851213]}
]

Usage:
  python watch.py                 # run all watches once, print alerts, update state
  python watch.py --list          # show configured watches
  python watch.py --add-search "used nissan patrol" --category 116 --max-price 5000
  python watch.py --json          # emit alerts as JSON (for piping into other tools)

Schedule it (e.g. cron / Task Scheduler) every 30-60 min. Keep volume modest —
the API rate-limits aggressive clients.
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone

import forsale_client as fc
import reference as ref

HERE = os.path.dirname(os.path.abspath(__file__))
WATCHES = os.path.join(HERE, "watches.json")
STATE = os.path.join(HERE, "watch_state.json")

EXAMPLE = [
    {"name": "iPhone 15 under 200 KWD", "type": "search", "query": "iphone 15",
     "category_id": 99, "max_price": 200, "pages": 2},
]


def _load(path, default):
    if os.path.exists(path):
        try:
            return json.loads(open(path, encoding="utf-8").read())
        except Exception:
            return default
    return default


def _save(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _price(item):
    for k in ("price", "asking_price"):
        v = item.get(k)
        if v not in (None, "", 0, "0"):
            try:
                return float(str(v).replace(",", ""))
            except (TypeError, ValueError):
                pass
    return None


async def _current_for_watch(client: fc.ForsaleClient, w: dict) -> dict:
    """Return {listing_id: {price, title, url}} for a watch's current matches."""
    out = {}
    if w.get("type") == "listings":
        for lid in w.get("ids", []):
            try:
                raw = await client.get_listing(int(lid), lang="en")
                out[str(lid)] = {"price": _price(raw), "title": raw.get("title"),
                                 "url": f"https://www.q84sale.com/en/listing/{raw.get('slug', lid)}"}
            except Exception as e:
                out[str(lid)] = {"error": str(e)[:80]}
        return out
    # type == "search"
    q = w.get("query", "")
    cap = w.get("max_price")
    pages = int(w.get("pages", 2))
    queries = [q] if q else [""]
    ar = ref.translate_term(q).get("arabic") if q else None
    if ar and ar != q:
        queries.append(ar)
    for term in queries:
        for page in range(1, pages + 1):
            try:
                resp = await client.search(term, category_id=w.get("category_id", ""),
                                           page=page, page_size=30, sorting="newest")
            except Exception:
                break
            slim = ref.slim_listings(resp, max_items=30)
            for it in slim["items"]:
                p = _price(it)
                if cap is not None and (p is None or p > cap):
                    continue
                lid = str(it.get("id"))
                if lid and lid != "None":
                    out[lid] = {"price": p, "title": it.get("title"), "url": it.get("url")}
            if page >= (slim.get("pages") or 1):
                break
    return out


def _diff(prev: dict, curr: dict) -> list:
    alerts = []
    for lid, info in curr.items():
        if "error" in info:
            continue
        old = prev.get(lid)
        if old is None:
            alerts.append({"event": "NEW", "id": lid, "price": info.get("price"),
                           "title": info.get("title"), "url": info.get("url")})
        else:
            op, np = old.get("price"), info.get("price")
            if op is not None and np is not None and np != op:
                alerts.append({"event": "PRICE DROP" if np < op else "PRICE RISE",
                               "id": lid, "old_price": op, "new_price": np,
                               "delta": round(np - op, 2), "title": info.get("title"),
                               "url": info.get("url")})
    for lid, old in prev.items():
        if lid not in curr:
            alerts.append({"event": "GONE", "id": lid, "last_price": old.get("price"),
                           "title": old.get("title")})
    return alerts


async def run(as_json: bool = False):
    watches = _load(WATCHES, None)
    if watches is None:
        _save(WATCHES, EXAMPLE)
        print(f"Created example {WATCHES}. Edit it and re-run.")
        watches = EXAMPLE
    state = _load(STATE, {})
    client = fc.ForsaleClient()
    all_alerts = {}
    try:
        for w in watches:
            name = w.get("name", w.get("query", "watch"))
            curr = await _current_for_watch(client, w)
            prev = state.get(name, {})
            alerts = _diff(prev, curr) if prev else (
                [{"event": "BASELINE", "tracked": len(curr)}] if curr else [])
            all_alerts[name] = alerts
            # persist current (drop transient errors)
            state[name] = {k: v for k, v in curr.items() if "error" not in v}
    finally:
        await client.aclose()
    _save(STATE, state)

    if as_json:
        print(json.dumps({"checked_at": datetime.now(timezone.utc).isoformat(),
                          "alerts": all_alerts}, ensure_ascii=False, indent=2))
        return
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"=== 4Sale watch report  {ts} ===")
    for name, alerts in all_alerts.items():
        print(f"\n## {name}")
        if not alerts:
            print("   (no changes)")
        for a in alerts:
            ev = a["event"]
            if ev == "PRICE DROP":
                print(f"   ⬇️  {a['title']}  {a['old_price']} → {a['new_price']} KWD  ({a['delta']})  {a.get('url','')}")
            elif ev == "PRICE RISE":
                print(f"   ⬆️  {a['title']}  {a['old_price']} → {a['new_price']} KWD  (+{a['delta']})")
            elif ev == "NEW":
                print(f"   🆕  {a['title']}  {a.get('price')} KWD  {a.get('url','')}")
            elif ev == "GONE":
                print(f"   ❌  {a['title']}  (was {a.get('last_price')} KWD)")
            elif ev == "BASELINE":
                print(f"   📌  baseline saved ({a['tracked']} listings tracked)")


def main():
    ap = argparse.ArgumentParser(description="4Sale price-drop / new-listing watcher")
    ap.add_argument("--list", action="store_true", help="show configured watches")
    ap.add_argument("--json", action="store_true", help="emit alerts as JSON")
    ap.add_argument("--add-search", metavar="QUERY", help="append a search watch and exit")
    ap.add_argument("--category", type=int, default=None)
    ap.add_argument("--max-price", type=float, default=None)
    args = ap.parse_args()

    if args.list:
        print(json.dumps(_load(WATCHES, EXAMPLE), ensure_ascii=False, indent=2))
        return
    if args.add_search:
        watches = _load(WATCHES, [])
        watches.append({"name": args.add_search, "type": "search", "query": args.add_search,
                        "category_id": args.category or "", "max_price": args.max_price, "pages": 2})
        _save(WATCHES, watches)
        print(f"Added watch '{args.add_search}'. Total watches: {len(watches)}")
        return
    asyncio.run(run(as_json=args.json))


if __name__ == "__main__":
    main()
