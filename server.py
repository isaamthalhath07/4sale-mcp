"""
4Sale (q84sale.com) MCP server.

An extensive, read-only Model Context Protocol server over Kuwait's 4Sale
classifieds marketplace. Wraps the reverse-engineered private API (search,
listings, sellers, taxonomy, attributes, market intelligence, promotions and
server-driven UI) behind ~36 well-described tools.

Run:  uv run --directory /path/to/forsale-mcp server.py
"""

from __future__ import annotations

import re
import statistics
from typing import Any, Optional

from mcp.server.fastmcp import FastMCP

import datetime as _dt

import geo
import reference as ref
from forsale_client import ForsaleClient, ForsaleError

mcp = FastMCP("forsale")
client = ForsaleClient()

SORTS = ("newest", "oldest", "price_asc", "price_desc")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _err(e: Exception) -> dict:
    """Normalise any exception into a structured, actionable error dict so the
    agent always gets {error, error_type, status, hint} instead of a stack trace."""
    if isinstance(e, ForsaleError):
        return e.to_dict()
    return {"error": f"{type(e).__name__}: {e}", "error_type": "internal",
            "hint": "Unexpected client-side error; check arguments and retry."}


def _price(item: dict) -> Optional[float]:
    for k in ("price", "asking_price"):
        v = item.get(k)
        if v in (None, "", 0, "0"):
            continue
        try:
            return float(str(v).replace(",", ""))
        except (TypeError, ValueError):
            continue
    return None


def _stats(prices: list[float]) -> dict:
    prices = sorted(p for p in prices if p and p > 0)
    if not prices:
        return {"count": 0}
    n = len(prices)
    return {
        "count": n,
        "min": prices[0],
        "max": prices[-1],
        "avg": round(statistics.fmean(prices), 2),
        "median": statistics.median(prices),
        "p25": prices[int(n * 0.25)],
        "p75": prices[min(n - 1, int(n * 0.75))],
    }


async def _gather_listings(search_string: str, *, category_id: Any, region_id: int,
                           pages: int, bilingual: bool, sorting: str = "newest") -> list[dict]:
    """Collect listing items across pages, optionally querying both the English
    term and its Arabic equivalent, de-duplicated by id."""
    queries = [search_string] if search_string else [""]
    if bilingual and search_string:
        ar = ref.translate_term(search_string).get("arabic")
        if ar and ar != search_string:
            queries.append(ar)
    by_id: dict[Any, dict] = {}
    for q in queries:
        for page in range(1, pages + 1):
            try:
                resp = await client.search(q, category_id=category_id, region_id=region_id,
                                           page=page, page_size=30, sorting=sorting)
            except ForsaleError:
                break
            slim = ref.slim_listings(resp, max_items=30)
            for it in slim["items"]:
                if it.get("id") is not None:
                    by_id[it["id"]] = it
            if page >= (slim.get("pages") or 1):
                break
    return list(by_id.values())


# ===========================================================================
# SEARCH & DISCOVERY
# ===========================================================================
@mcp.tool()
async def forsale_search(
    query: str = "",
    category_id: Optional[int] = None,
    sorting: str = "newest",
    page: int = 1,
    page_size: int = 18,
    region_id: int = 1,
    lang: str = "en",
) -> dict:
    """Search 4Sale listings (advancedSearch). Provide a free-text `query` and/or
    a `category_id` (at least one is required). `sorting`: newest | oldest |
    price_asc | price_desc. Returns {total, pages, page, items[]} where each item
    has id, title, price, district, image and a ready listing URL.
    Tip: Arabic terms match far more listings — see forsale_search_bilingual."""
    if sorting not in SORTS:
        return {"error": f"sorting must be one of {SORTS}"}
    if not query and category_id is None:
        return {"error": "provide a query, a category_id, or both"}
    try:
        resp = await client.search(query, category_id=category_id if category_id is not None else "",
                                   sorting=sorting, page=page, page_size=page_size,
                                   region_id=region_id, lang=lang)
        return ref.slim_listings(resp, max_items=page_size)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_search_bilingual(
    query: str,
    category_id: Optional[int] = None,
    pages: int = 1,
    region_id: int = 1,
    sorting: str = "newest",
) -> dict:
    """Search BOTH the English term and its Arabic equivalent, then merge and
    de-duplicate by id — maximises coverage because most 4Sale listings are
    titled in Arabic only. Returns the Arabic term used plus combined items."""
    try:
        ar = ref.translate_term(query).get("arabic")
        items = await _gather_listings(query, category_id=category_id if category_id is not None else "",
                                       region_id=region_id, pages=max(1, min(pages, 5)),
                                       bilingual=True, sorting=sorting)
        return {"query_en": query, "query_ar": ar, "count": len(items), "items": items}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_autocomplete(query: str, lang: str = "en") -> dict:
    """Autocomplete a search term. Returns keyword suggestions, each mapped to a
    `listing_category` and `predefined_filters` (category/sub_category ids) — use
    these ids to drive a precise forsale_search."""
    try:
        return {"suggestions": await client.autocomplete(query, lang=lang)}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_browse_category(
    category_id: int, sorting: str = "newest", page: int = 1,
    page_size: int = 18, region_id: int = 1, lang: str = "en",
) -> dict:
    """Browse all listings in a category (getListings), no keyword needed.
    Returns {total, pages, page, items[]}."""
    try:
        resp = await client.browse_category(category_id, sorting=sorting, page=page,
                                            page_size=page_size, region_id=region_id, lang=lang)
        return ref.slim_listings(resp, max_items=page_size)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_latest_listings(page: int = 1, page_size: int = 18,
                                  region_id: int = 1, lang: str = "en") -> dict:
    """The newest listings posted across the whole marketplace (getLatestListings)."""
    try:
        resp = await client.latest_listings(page=page, page_size=page_size,
                                            region_id=region_id, lang=lang)
        return ref.slim_listings(resp, max_items=page_size)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_trending(lang: str = "en") -> dict:
    """Currently trending search terms on 4Sale (bilingual)."""
    try:
        return await client.trends(lang=lang)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_recommended_listings(adv_id: int, category_id: int,
                                       region_id: int = 1, lang: str = "en") -> dict:
    """Recommended / related listings for a given listing (the recommendation
    engine used on listing-detail pages)."""
    try:
        resp = await client.recommended(adv_id, category_id=category_id, region_id=region_id, lang=lang)
        return ref.slim_listings(resp, max_items=30)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_search_cards(category_id: int, query: str, lang: str = "en") -> dict:
    """Sponsored/marketing cards shown for a search (campaign banners, lead-gen)."""
    try:
        return {"cards": await client.search_cards(category_id, query, lang=lang)}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_map_recommended_listings(category_id: int, lang: str = "en") -> dict:
    """Map-based recommended listings for a category."""
    try:
        return await client.map_recommended(category_id, lang=lang)
    except Exception as e:
        return _err(e)


# ===========================================================================
# LISTINGS
# ===========================================================================
@mcp.tool()
async def forsale_get_listing(adv_id: int, lang: str = "en") -> dict:
    """Raw full listing record by id (title, description, price, contacts, images,
    geotag, flags)."""
    try:
        return await client.get_listing(adv_id, lang=lang)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_get_listing_details(adv_id: int, lang: str = "en") -> dict:
    """Rich listing detail: description (ar/en), dynamic attributes, category
    breadcrumbs, district, geotag, images, bundle/plan AND the seller `user_id`."""
    try:
        return await client.get_listing_details(adv_id, lang=lang)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_get_listing_stats(listing_id: int, lang: str = "en") -> dict:
    """Engagement stats for a listing: quality score (0-100), CTA count and the
    live view counter."""
    out: dict = {"listing_id": listing_id}
    try:
        out["score"] = await client.get_listing_score(listing_id, lang=lang)
    except Exception as e:
        out["score_error"] = _err(e)
    try:
        out["views"] = await client.increment_views(listing_id, lang=lang)
    except Exception as e:
        out["views_error"] = _err(e)
    return out


@mcp.tool()
async def forsale_listing_full_report(adv_id: int, lang: str = "en") -> dict:
    """One-shot rich report for a listing: full details, engagement stats, the
    seller (with reputation summary) and a few recommended/similar listings."""
    report: dict = {"adv_id": adv_id}
    try:
        details = await client.get_listing_details(adv_id, lang=lang)
        report["details"] = details
        cat = details.get("cat_id") or details.get("category_id")
        uid = details.get("user_id")
        report["seller"] = _reputation_from(details)
        try:
            report["stats"] = {
                "score": await client.get_listing_score(adv_id, lang=lang),
                "views": await client.increment_views(adv_id, lang=lang),
            }
        except Exception as e:
            report["stats_error"] = _err(e)
        if cat:
            try:
                rec = await client.recommended(adv_id, category_id=int(cat), lang=lang)
                report["similar"] = ref.slim_listings(rec, max_items=8)
            except Exception:
                pass
    except Exception as e:
        report.update(_err(e))
    return report


# ===========================================================================
# SELLERS / REPUTATION
# ===========================================================================
def _reputation_from(details: dict) -> dict:
    """Derive a seller summary + risk flags from a listing-details payload."""
    user = details.get("user") if isinstance(details.get("user"), dict) else {}
    uid = details.get("user_id") or user.get("user_id")
    member_since = user.get("member_since")
    flags = []
    if user.get("is_verified") is False or (not user.get("is_verified") and "is_verified" in user):
        flags.append("not_verified")
    if details.get("is_anonymous") or details.get("is_hide_my_number"):
        flags.append("contact_hidden")
    return {
        "user_id": uid,
        "name": user.get("first_name") or user.get("name"),
        "is_verified": user.get("is_verified"),
        "user_type": user.get("user_type"),
        "member_since": member_since,
        "listings_count": user.get("listings_count"),
        "allow_follow": user.get("allow_follow"),
        "business_profile_slug": details.get("business_profile_slug"),
        "risk_flags": flags,
    }


@mcp.tool()
async def forsale_get_seller_profile(slug: str, lang: str = "en") -> dict:
    """Verified business/shop profile by slug (e.g. 'unlimited-tech-474'):
    name, logo, member_since, contact numbers, verification, booking flag."""
    try:
        return await client.get_business_profile(slug, lang=lang)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_find_business_profiles(category_ids: list[int], lang: str = "en") -> dict:
    """List verified shops/business profiles operating in the given category id(s),
    with each shop's matched_items_count. Pass e.g. [99] for mobile shops."""
    try:
        return {"profiles": await client.business_profiles_in_category(category_ids, lang=lang)}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_get_listing_seller(adv_id: int, lang: str = "en") -> dict:
    """Resolve the seller behind a listing: user_id, verification, account age,
    listings_count, contact visibility and risk flags."""
    try:
        details = await client.get_listing_details(adv_id, lang=lang)
        return _reputation_from(details)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_seller_reputation(slug: Optional[str] = None, adv_id: Optional[int] = None,
                                    lang: str = "en") -> dict:
    """Reputation assessment for a seller. Provide a business-profile `slug`
    (preferred for shops) OR a listing `adv_id` (for any seller). Returns
    verification, account age, inventory size and computed trust signals."""
    try:
        if slug:
            p = await client.get_business_profile(slug, lang=lang)
            since = p.get("member_since")
            flags = [] if p.get("is_verified") else ["not_verified"]
            return {
                "seller_type": "business_profile", "id": p.get("id"), "user_id": p.get("user_id"),
                "name": p.get("name"), "slug": p.get("slug"), "is_verified": p.get("is_verified"),
                "member_since": since, "contact_numbers": p.get("contact_numbers"),
                "booking_enabled": p.get("is_booking_enabled"),
                "trust_signals": {"verified_shop": bool(p.get("is_verified")), "has_contact": bool(p.get("contact_numbers"))},
                "risk_flags": flags,
            }
        if adv_id:
            details = await client.get_listing_details(adv_id, lang=lang)
            rep = _reputation_from(details)
            rep["seller_type"] = "member"
            return rep
        return {"error": "provide either slug or adv_id"}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_seller_service_ads(listing_id: int, user_id: int, category_id: int,
                                     lang: str = "en") -> dict:
    """Other service ads published by the same provider (for service-type
    categories). Get user_id/category_id from forsale_get_listing_details."""
    try:
        return await client.seller_service_ads(listing_id, user_id, category_id, lang=lang)
    except Exception as e:
        return _err(e)


# ===========================================================================
# CATEGORIES / TAXONOMY
# ===========================================================================
@mcp.tool()
async def forsale_list_verticals() -> dict:
    """The 14 top-level categories (verticals) with ids and English/Arabic names."""
    return {"verticals": [
        {"id": c["id"], "name_en": c["name_en"], "name_ar": c["name_ar"], "slug": c["slug"]}
        for c in ref.verticals()
    ]}


@mcp.tool()
async def forsale_list_category_children(category_id: int) -> dict:
    """Direct child categories of a category id (from the cached 509-node tree),
    sorted by listing volume."""
    kids = ref.children_of(category_id)
    parent = ref.get_category(category_id)
    return {
        "parent": parent,
        "children": [
            {"id": c["id"], "name_en": c["name_en"], "name_ar": c["name_ar"],
             "slug": c["slug"], "listings_count": c.get("listings_count"),
             "is_leaf": c.get("is_leaf"), "slug_url": c.get("slug_url")}
            for c in kids
        ],
    }


@mcp.tool()
async def forsale_resolve_category(query: str, limit: int = 12) -> dict:
    """Find category ids by English/Arabic name or slug. Returns ranked matches
    with id, both names, listing count and the SEO slug_url to open on the site."""
    return {"matches": [
        {"id": c["id"], "name_en": c["name_en"], "name_ar": c["name_ar"],
         "slug": c["slug"], "parent_id": c["parent_id"],
         "listings_count": c.get("listings_count"), "slug_url": c.get("slug_url")}
        for c in ref.resolve_category(query, limit=limit)
    ]}


@mcp.tool()
async def forsale_get_category_info(category_id: int, region_id: int = 1, lang: str = "en") -> dict:
    """Live category metadata + marketing description (MasterData/getCategory)."""
    try:
        return await client.get_category(category_id, region_id=region_id, lang=lang)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_get_category_attributes(category_id: int, region_id: int = 1, lang: str = "en") -> dict:
    """Live attribute schema for a category (the fields/filters used when posting
    or filtering — dropdowns, ranges, booleans)."""
    try:
        return await client.get_category_attributes(category_id, region_id=region_id, lang=lang)
    except Exception as e:
        return _err(e)


# ===========================================================================
# GEO
# ===========================================================================
@mcp.tool()
async def forsale_list_regions() -> dict:
    """Regions usable as `region_id` filters (Kuwait)."""
    return {"regions": [{"id": k, **v} for k, v in ref.REGIONS.items()]}


@mcp.tool()
async def forsale_get_subdistricts(district_id: int, lang: str = "en") -> dict:
    """Child districts of a district id (District/getSubDistricts)."""
    try:
        return await client.get_subdistricts(district_id, lang=lang)
    except Exception as e:
        return _err(e)


# ===========================================================================
# TRANSLATION
# ===========================================================================
@mcp.tool()
async def forsale_translate_term(term: str) -> dict:
    """Translate an English search term to its Arabic equivalent (and surface
    matching category names). Use the Arabic form as a search_string to reach the
    many Arabic-only listings."""
    return ref.translate_term(term)


# ===========================================================================
# MARKET INTELLIGENCE (computed on top of search)
# ===========================================================================
@mcp.tool()
async def forsale_price_stats(query: str, category_id: Optional[int] = None,
                              pages: int = 2, bilingual: bool = True, region_id: int = 1) -> dict:
    """Price statistics for an item: min/max/avg/median/p25/p75 over a sample of
    listings (bilingual by default, outlier-trimmed). Also returns the cheapest
    and priciest matches."""
    try:
        items = await _gather_listings(query, category_id=category_id if category_id is not None else "",
                                       region_id=region_id, pages=max(1, min(pages, 5)), bilingual=bilingual)
        priced = [(p, it) for it in items if (p := _price(it))]
        prices = [p for p, _ in priced]
        if prices:
            med = statistics.median(prices)
            priced = [(p, it) for p, it in priced if med * 0.2 <= p <= med * 5]  # trim trolls/accessories
            prices = [p for p, _ in priced]
        st = _stats(prices)
        priced.sort(key=lambda t: t[0])
        return {
            "query": query, "sample_size": len(items), "priced": len(prices), "stats": st,
            "cheapest": priced[0][1] if priced else None,
            "priciest": priced[-1][1] if priced else None,
        }
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_price_distribution(query: str, category_id: Optional[int] = None,
                                     buckets: int = 6, pages: int = 2, region_id: int = 1) -> dict:
    """Histogram of prices for an item across `buckets` ranges (bilingual sample)."""
    try:
        items = await _gather_listings(query, category_id=category_id if category_id is not None else "",
                                       region_id=region_id, pages=max(1, min(pages, 5)), bilingual=True)
        prices = sorted(p for it in items if (p := _price(it)))
        if not prices:
            return {"query": query, "buckets": [], "note": "no priced listings found"}
        med = statistics.median(prices)
        prices = [p for p in prices if med * 0.2 <= p <= med * 5]
        lo, hi = prices[0], prices[-1]
        width = max((hi - lo) / buckets, 1)
        hist = [0] * buckets
        for p in prices:
            idx = min(buckets - 1, int((p - lo) / width))
            hist[idx] += 1
        return {"query": query, "min": lo, "max": hi, "buckets": [
            {"range": [round(lo + i * width, 2), round(lo + (i + 1) * width, 2)], "count": hist[i]}
            for i in range(buckets)
        ]}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_find_deals(query: str, category_id: Optional[int] = None,
                             below_pct: int = 25, pages: int = 3, region_id: int = 1) -> dict:
    """Find listings priced at least `below_pct`% under the median (outlier-trimmed,
    bilingual). Useful for spotting underpriced items / potential deals."""
    try:
        items = await _gather_listings(query, category_id=category_id if category_id is not None else "",
                                       region_id=region_id, pages=max(1, min(pages, 5)), bilingual=True)
        priced = [(p, it) for it in items if (p := _price(it))]
        prices = [p for p, _ in priced]
        if not prices:
            return {"query": query, "deals": [], "note": "no priced listings found"}
        med = statistics.median(prices)
        priced = [(p, it) for p, it in priced if med * 0.2 <= p <= med * 5]
        threshold = med * (1 - below_pct / 100)
        deals = sorted([(p, it) for p, it in priced if p <= threshold], key=lambda t: t[0])
        return {"query": query, "median": med, "threshold": round(threshold, 2),
                "count": len(deals), "deals": [it for _, it in deals[:20]]}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_compare_terms(terms: list[str], category_id: Optional[int] = None,
                                pages: int = 2, region_id: int = 1) -> dict:
    """Compare several item terms side by side: result volume + price stats for
    each (bilingual). E.g. terms=["iphone 15","iphone 16"]."""
    out = {}
    for term in terms[:5]:
        try:
            items = await _gather_listings(term, category_id=category_id if category_id is not None else "",
                                           region_id=region_id, pages=max(1, min(pages, 4)), bilingual=True)
            prices = [p for it in items if (p := _price(it))]
            if prices:
                med = statistics.median(prices)
                prices = [p for p in prices if med * 0.2 <= p <= med * 5]
            out[term] = {"listings": len(items), "stats": _stats(prices)}
        except Exception as e:
            out[term] = _err(e)
    return {"comparison": out}


@mcp.tool()
async def forsale_market_pulse(lang: str = "en") -> dict:
    """A quick market snapshot: trending terms + a sample of the very latest
    listings + active promo codes."""
    pulse: dict = {}
    try:
        pulse["trending"] = await client.trends(lang=lang)
    except Exception as e:
        pulse["trending_error"] = _err(e)
    try:
        pulse["latest"] = ref.slim_listings(await client.latest_listings(page=1, page_size=10, lang=lang), max_items=10)
    except Exception as e:
        pulse["latest_error"] = _err(e)
    try:
        pulse["promos"] = await client.valid_promo_codes(lang=lang)
    except Exception as e:
        pulse["promos_error"] = _err(e)
    return pulse


# ===========================================================================
# PROMOTIONS / SDUI / MISC
# ===========================================================================
@mcp.tool()
async def forsale_valid_promo_codes(lang: str = "en") -> dict:
    """Currently active promo/discount codes on the platform."""
    try:
        return {"promo_codes": await client.valid_promo_codes(lang=lang)}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_sdui_component(name: str = "floating-timer-banner",
                                 os_name: str = "web", version: int = 1, lang: str = "en") -> dict:
    """Fetch a Server-Driven UI component spec (e.g. 'floating-timer-banner') —
    returns the component, its action/deeplink and analytics directives."""
    try:
        return await client.sdui_component(name, os_=os_name, version=version, lang=lang)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_core_cards(screen_name: str, adv_id: int,
                             category_id: Optional[int] = None, lang: str = "en") -> dict:
    """Contextual SDUI cards for a screen (e.g. screen_name='listing_details_screen')."""
    try:
        return {"cards": await client.core_cards(screen_name, adv_id, category_id=category_id, lang=lang)}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_top_viewed(region_id: int = 1, lang: str = "en") -> dict:
    """Most-viewed listings (Analytics/getTopViewed)."""
    try:
        return await client.top_viewed(region_id=region_id, lang=lang)
    except Exception as e:
        return _err(e)


# ===========================================================================
# AUTHENTICATED (optional Bearer token via FORSALE_AUTH_TOKEN env or arg)
# ===========================================================================
@mcp.tool()
async def forsale_my_account(auth_token: Optional[str] = None, lang: str = "en") -> dict:
    """The signed-in user's account profile. Requires a Bearer token (arg or
    FORSALE_AUTH_TOKEN env). Anonymous sessions return a 401 message."""
    try:
        return await client.auth_user(auth_token=auth_token, lang=lang)
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_my_favorites(auth_token: Optional[str] = None, page: int = 1, lang: str = "en") -> dict:
    """The signed-in user's saved/favorite listings. Requires a Bearer token."""
    try:
        return await client.get_favorites(auth_token=auth_token, page=page, lang=lang)
    except Exception as e:
        return _err(e)


# ===========================================================================
# LOCATION / GEO  (the creative core)
# ===========================================================================
def _district(item: dict) -> Optional[str]:
    return item.get("district_name") or item.get("district")


def _to_dt(val) -> Optional[_dt.datetime]:
    if val in (None, ""):
        return None
    s = str(val)
    if s.isdigit():
        try:
            return _dt.datetime.utcfromtimestamp(int(s[:10]))
        except Exception:
            return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(s[:19], fmt)
        except ValueError:
            continue
    return None


async def _geotag_of(adv_id: int, lang: str) -> tuple[Optional[float], Optional[float], dict]:
    raw = await client.get_listing(adv_id, lang=lang)
    lat = raw.get("geotag_lat") or raw.get("lat")
    lon = raw.get("geotag_lon") or raw.get("lon")
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        lat = lon = None
    return lat, lon, raw


@mcp.tool()
async def forsale_list_areas() -> dict:
    """List Kuwait governorates and well-known areas (with Arabic names and
    coordinates) usable as place names for the location tools."""
    return {"governorates": [
        {"key": k, **{kk: v[kk] for kk in ("en", "ar", "lat", "lon")}} for k, v in geo.GOVERNORATES.items()
    ], "areas": geo.list_areas()}


@mcp.tool()
async def forsale_resolve_area(name: str) -> dict:
    """Resolve a Kuwait place name (English or Arabic) to coordinates + its
    governorate. Use this to feed lat/lon into the proximity tools."""
    r = geo.resolve_place(name)
    return r or {"error": f"could not resolve '{name}' to a known Kuwait area/governorate"}


@mcp.tool()
async def forsale_get_districts(region_id: int = 1, lang: str = "en") -> dict:
    """Live 4Sale district/governorate master list for a region (District/getDistricts)."""
    try:
        return {"districts": await client.get_districts(region_id=region_id, lang=lang)}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_listing_location(adv_id: int, lang: str = "en") -> dict:
    """Pin a listing on the map: its geotag (lat/lon), nearest known area &
    governorate, a Google Maps link, and the raw district id."""
    try:
        lat, lon, raw = await _geotag_of(adv_id, lang)
        out = {"adv_id": adv_id, "title": raw.get("title"), "price": raw.get("price"),
               "lat": lat, "lon": lon, "district_id": raw.get("district_id"),
               "maps_link": geo.maps_link(lat, lon)}
        if lat and lon:
            out["nearest"] = geo.nearest_area(lat, lon)
        return out
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_listings_near_place(
    place: str, query: str = "", category_id: Optional[int] = None,
    radius_km: float = 5.0, pages: int = 2, precise: bool = False, max_precise: int = 12,
) -> dict:
    """Find listings near a Kuwait place. By default uses each listing's area
    (district_name) centroid — fast, no extra calls. Set precise=True to fetch
    exact geotags for up to `max_precise` listings (slower, rate-limit sensitive).
    Returns listings within `radius_km`, sorted by distance."""
    try:
        center = geo.resolve_place(place)
        if not center:
            return {"error": f"unknown place '{place}'. Try forsale_list_areas."}
        items = await _gather_listings(query, category_id=category_id if category_id is not None else "",
                                       region_id=1, pages=max(1, min(pages, 4)), bilingual=bool(query))
        results = []
        for it in items:
            area = geo.match_district_name(_district(it) or "")
            if not area:
                continue
            dist = geo.haversine_km(center["lat"], center["lon"], area["lat"], area["lon"])
            if dist <= radius_km:
                results.append({**it, "area": area["name"], "approx_distance_km": dist})
        if precise:
            refined = []
            for it in sorted(results, key=lambda r: r["approx_distance_km"])[:max_precise]:
                try:
                    lat, lon, _ = await _geotag_of(it["id"], "en")
                    if lat and lon:
                        it["distance_km"] = geo.haversine_km(center["lat"], center["lon"], lat, lon)
                        it["lat"], it["lon"] = lat, lon
                except Exception:
                    pass
                refined.append(it)
            results = [r for r in refined if r.get("distance_km", r["approx_distance_km"]) <= radius_km]
            results.sort(key=lambda r: r.get("distance_km", r["approx_distance_km"]))
        else:
            results.sort(key=lambda r: r["approx_distance_km"])
        return {"center": center, "radius_km": radius_km, "mode": "precise" if precise else "approx",
                "count": len(results), "listings": results[:30]}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_price_by_area(query: str, category_id: Optional[int] = None,
                                pages: int = 3, region_id: int = 1) -> dict:
    """Price heatmap: median price and listing count per Kuwait area for an item
    (bilingual sample, outlier-trimmed). Great for 'where is X cheapest?' and
    real-estate/car market comparison across districts."""
    try:
        items = await _gather_listings(query, category_id=category_id if category_id is not None else "",
                                       region_id=region_id, pages=max(1, min(pages, 5)), bilingual=bool(query))
        buckets: dict[str, list] = {}
        for it in items:
            dn = _district(it)
            p = _price(it)
            if dn and p:
                buckets.setdefault(dn, []).append(p)
        rows = []
        for area, prices in buckets.items():
            prices.sort()
            if prices:
                med = statistics.median(prices)
                trimmed = [p for p in prices if med * 0.2 <= p <= med * 5] or prices
                rows.append({"area": area, "listings": len(prices),
                             "median": statistics.median(trimmed),
                             "min": min(trimmed), "max": max(trimmed)})
        rows.sort(key=lambda r: r["median"])
        return {"query": query, "areas_covered": len(rows), "by_area": rows}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_listing_density_by_area(query: str = "", category_id: Optional[int] = None,
                                          pages: int = 3, region_id: int = 1) -> dict:
    """Supply map: how many listings per area for a query/category (where is the
    inventory concentrated?)."""
    try:
        items = await _gather_listings(query, category_id=category_id if category_id is not None else "",
                                       region_id=region_id, pages=max(1, min(pages, 5)), bilingual=bool(query))
        counts: dict[str, int] = {}
        for it in items:
            dn = _district(it)
            if dn:
                counts[dn] = counts.get(dn, 0) + 1
        ranked = sorted(({"area": a, "listings": n} for a, n in counts.items()), key=lambda r: -r["listings"])
        return {"query": query, "sample": len(items), "areas": ranked}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_cheapest_area(query: str, category_id: Optional[int] = None, pages: int = 3) -> dict:
    """Which Kuwait area has the lowest median price for an item (min 2 listings
    per area to count)."""
    res = await forsale_price_by_area(query, category_id=category_id, pages=pages)
    if "by_area" not in res:
        return res
    eligible = [r for r in res["by_area"] if r["listings"] >= 2]
    return {"query": query, "cheapest": eligible[0] if eligible else None,
            "priciest": eligible[-1] if eligible else None, "ranked": eligible[:10]}


@mcp.tool()
async def forsale_compare_areas(query: str, areas: list[str], category_id: Optional[int] = None,
                                pages: int = 3) -> dict:
    """Compare price & supply for an item across specific Kuwait areas (e.g.
    areas=["Salmiya","Jabriya","Mahboula"]) — for relocation/buy-where decisions."""
    res = await forsale_price_by_area(query, category_id=category_id, pages=pages)
    if "by_area" not in res:
        return res
    index = {r["area"].lower(): r for r in res["by_area"]}
    out = {}
    for a in areas[:8]:
        match = index.get(a.lower())
        if not match:  # fuzzy: any covered area containing the requested name
            match = next((r for k, r in index.items() if a.lower() in k or k in a.lower()), None)
        out[a] = match or {"note": "no listings found in sample"}
    return {"query": query, "comparison": out}


# ===========================================================================
# SELLER INVENTORY VIA PHONE GROUPING  (creative workaround)
# ===========================================================================
@mcp.tool()
async def forsale_seller_listings_by_phone(
    phone: Optional[str] = None, adv_id: Optional[int] = None,
    query: str = "", category_id: Optional[int] = None, pages: int = 4,
) -> dict:
    """Find all listings that share a seller's contact phone — the practical way
    to enumerate an individual seller's inventory (4Sale has no public member feed).
    Provide a `phone` directly, or an `adv_id` (its phone is looked up). Scope the
    hunt with a `query` and/or `category_id` for best recall."""
    try:
        target = phone
        if not target and adv_id:
            raw = await client.get_listing(adv_id, lang="en")
            target = raw.get("contact_no") or raw.get("phone")
        if not target:
            return {"error": "provide a phone or an adv_id whose phone can be read"}
        norm = "".join(ch for ch in str(target) if ch.isdigit())[-8:]
        items = await _gather_listings(query, category_id=category_id if category_id is not None else "",
                                       region_id=1, pages=max(1, min(pages, 6)), bilingual=bool(query))
        owned = [it for it in items
                 if norm and norm in "".join(ch for ch in str(it.get("phone") or it.get("contact_no") or "") if ch.isdigit())]
        owned.sort(key=lambda r: str(r.get("date_published") or ""), reverse=True)
        return {"phone_tail": norm, "scope": {"query": query, "category_id": category_id},
                "listings_found": len(owned), "listings": owned[:40]}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_detect_dealer(adv_id: int, category_id: Optional[int] = None, pages: int = 4) -> dict:
    """Is a 'private' seller actually a dealer? Counts how many active listings
    share this listing's phone within its category and flags likely dealers."""
    try:
        raw = await client.get_listing(adv_id, lang="en")
        cat = category_id or raw.get("category_id")
        res = await forsale_seller_listings_by_phone(adv_id=adv_id, category_id=cat, pages=pages)
        if "listings_found" not in res:
            return res
        n = res["listings_found"]
        verdict = "dealer" if n >= 8 else ("active_seller" if n >= 3 else "individual")
        return {"adv_id": adv_id, "phone_tail": res["phone_tail"], "listings_with_same_phone": n,
                "verdict": verdict,
                "note": "Counts only the sampled category scope; true total may be higher."}
    except Exception as e:
        return _err(e)


# ===========================================================================
# MARKET INTELLIGENCE  (creative)
# ===========================================================================
@mcp.tool()
async def forsale_appraise(query: str, category_id: Optional[int] = None, pages: int = 3) -> dict:
    """Estimate an item's fair market value from comparable live listings:
    returns median value, a typical price band (p25–p75), sample size and a
    confidence level. Bilingual + outlier-trimmed."""
    try:
        items = await _gather_listings(query, category_id=category_id if category_id is not None else "",
                                       region_id=1, pages=max(1, min(pages, 5)), bilingual=True)
        prices = sorted(p for it in items if (p := _price(it)))
        if not prices:
            return {"query": query, "note": "no priced comparables found"}
        med = statistics.median(prices)
        prices = [p for p in prices if med * 0.2 <= p <= med * 5]
        st = _stats(prices)
        n = st["count"]
        confidence = "high" if n >= 25 else "medium" if n >= 8 else "low"
        return {"query": query, "estimated_value": st.get("median"),
                "typical_range": [st.get("p25"), st.get("p75")],
                "full_range": [st.get("min"), st.get("max")],
                "sample_size": n, "confidence": confidence}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_negotiation_advisor(adv_id: int, category_id: Optional[int] = None) -> dict:
    """Negotiation coach for a specific listing: compares its asking price to the
    market for similar items and suggests an opening offer + target, with the
    delta vs market."""
    try:
        raw = await client.get_listing(adv_id, lang="en")
        ask = _price(raw)
        title = raw.get("title") or ""
        cat = category_id or raw.get("category_id")
        appraisal = await forsale_appraise(title[:40] or "", category_id=cat, pages=2)
        market = appraisal.get("estimated_value")
        out = {"adv_id": adv_id, "title": title, "asking_price": ask,
               "market_estimate": market, "appraisal_confidence": appraisal.get("confidence")}
        if ask and market:
            delta = round((ask - market) / market * 100, 1)
            out["vs_market_pct"] = delta
            out["assessment"] = ("above market" if delta > 8 else
                                 "below market (good)" if delta < -8 else "around market")
            out["suggested_opening_offer"] = round(min(ask, market) * 0.9, 1)
            out["suggested_target"] = round(min(ask, market), 1)
            out["talking_points"] = (
                [f"Comparable listings sit near {market} KWD; this is {abs(delta)}% higher."]
                if delta > 8 else
                ["Priced at/below market — move quickly, limited room to negotiate."]
                if delta < -8 else
                ["Fairly priced; a modest offer (~10% under) is reasonable."]
            )
        return out
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_scam_risk(adv_id: int, category_id: Optional[int] = None) -> dict:
    """Heuristic fraud/scam risk score (0–100) for a listing, combining: price far
    below market, unverified/new seller, hidden contact, very few images, and thin
    description. Higher = riskier. Educational signal, not a verdict."""
    try:
        raw = await client.get_listing(adv_id, lang="en")
        details = await client.get_listing_details(adv_id, lang="en")
        ask = _price(raw)
        title = raw.get("title") or details.get("title") or ""
        cat = category_id or raw.get("category_id")
        appraisal = await forsale_appraise(title[:40], category_id=cat, pages=2)
        market = appraisal.get("estimated_value")
        score, reasons = 0, []
        if ask and market and ask < market * 0.5:
            score += 40; reasons.append(f"price {ask} is <50% of market ~{market}")
        elif ask and market and ask < market * 0.7:
            score += 20; reasons.append("priced well below market")
        user = details.get("user") if isinstance(details.get("user"), dict) else {}
        if user and not user.get("is_verified"):
            score += 15; reasons.append("seller not verified")
        ms = _to_dt(user.get("member_since"))
        if ms and (_dt.datetime.utcnow() - ms).days < 30:
            score += 15; reasons.append("seller account < 30 days old")
        if raw.get("is_anonymous") or raw.get("is_hide_my_number") or details.get("is_hide_my_number"):
            score += 10; reasons.append("contact number hidden")
        imgs = raw.get("images") or details.get("images") or []
        if isinstance(imgs, list) and len(imgs) <= 1:
            score += 10; reasons.append("0–1 images")
        desc = (details.get("description_en") or details.get("desc") or raw.get("description") or "")
        if len(str(desc)) < 20:
            score += 10; reasons.append("very short description")
        level = "high" if score >= 55 else "medium" if score >= 30 else "low"
        return {"adv_id": adv_id, "risk_score": min(score, 100), "risk_level": level,
                "asking_price": ask, "market_estimate": market, "reasons": reasons,
                "disclaimer": "Heuristic only; not proof of fraud."}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_fresh_deals(query: str, category_id: Optional[int] = None,
                              hours: int = 24, below_pct: int = 15, pages: int = 4) -> dict:
    """Newly posted bargains: listings published in the last `hours` AND priced at
    least `below_pct`% under the market median (bilingual). Great for first-mover
    sniping on good deals."""
    try:
        items = await _gather_listings(query, category_id=category_id if category_id is not None else "",
                                       region_id=1, pages=max(1, min(pages, 6)), bilingual=True, sorting="newest")
        priced = [(p, it) for it in items if (p := _price(it))]
        prices = [p for p, _ in priced]
        if not prices:
            return {"query": query, "deals": [], "note": "no priced listings"}
        med = statistics.median(prices)
        threshold = med * (1 - below_pct / 100)
        cutoff = _dt.datetime.utcnow() - _dt.timedelta(hours=hours)
        deals = []
        for p, it in priced:
            dt = _to_dt(it.get("date_published"))
            fresh = (dt is None) or (dt >= cutoff)
            if p <= threshold and med * 0.2 <= p <= med * 5 and fresh:
                deals.append({**it, "pct_below_median": round((1 - p / med) * 100, 1)})
        deals.sort(key=lambda d: d["pct_below_median"], reverse=True)
        return {"query": query, "market_median": med, "hours": hours,
                "below_pct": below_pct, "count": len(deals), "deals": deals[:20]}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_arabic_variants(term: str) -> dict:
    """Generate Arabic spelling variants of a search term (alef/hamza, ya/alef-
    maqsura, ta-marbuta forms) so you can run several searches and catch listings
    spelled differently. Returns the base Arabic plus variant strings to try."""
    base = ref.translate_term(term)
    ar = base.get("arabic")
    variants = set()
    if ar:
        variants.add(ar)
        swaps = [("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ا", "أ"),
                 ("ى", "ي"), ("ي", "ى"), ("ة", "ه"), ("ه", "ة")]
        for a, b in swaps:
            for s in list(variants):
                if a in s:
                    variants.add(s.replace(a, b))
    return {"input": term, "arabic": ar, "variants": sorted(variants)[:10],
            "source": base.get("source")}


@mcp.tool()
async def forsale_demand_index(enrich: bool = False) -> dict:
    """A 'what's hot' index built from trending searches. With enrich=True, also
    fetches the live result count per trend (slower) to rank demand."""
    try:
        tr = await client.trends()
        terms = tr.get("trends") or []
        rows = []
        for t in terms[:15]:
            label = t.get("en") or t.get("ar") if isinstance(t, dict) else str(t)
            row = {"term": label, "ar": t.get("ar") if isinstance(t, dict) else None}
            if enrich and label:
                try:
                    r = await client.search(label, page=1, page_size=1)
                    row["listings"] = r.get("total_listings")
                except Exception:
                    pass
            rows.append(row)
        if enrich:
            rows.sort(key=lambda r: int(str(r.get("listings") or 0)), reverse=True)
        return {"trending_count": len(rows), "index": rows}
    except Exception as e:
        return _err(e)


# ===========================================================================
# CARS  (attribute-aware vehicle search)
# ===========================================================================
_YEAR_RE = re.compile(r"\b(19[89]\d|20[0-3]\d)\b")
_KM_RE = re.compile(r"(\d[\d,\.]{2,})\s*(?:k\s?m|km|kilo|كم|كيلو)", re.IGNORECASE)


def _listing_text(item: dict) -> str:
    return " ".join(str(item.get(k) or "") for k in ("title", "desc_en", "desc_ar", "description"))


def _extract_year(item: dict) -> Optional[int]:
    ys = [int(y) for y in _YEAR_RE.findall(_listing_text(item))]
    ys = [y for y in ys if 1980 <= y <= 2027]
    return max(ys) if ys else None


def _extract_km(item: dict) -> Optional[int]:
    m = _KM_RE.search(_listing_text(item))
    if not m:
        return None
    try:
        return int(re.sub(r"[,\.]", "", m.group(1)))
    except ValueError:
        return None


async def _resolve_car(make: str, model: str, condition: str) -> tuple[Any, Any, str]:
    """Resolve make->category and model->sub_category via autocomplete, falling
    back to the cached taxonomy / the Used|New Cars root."""
    text = " ".join(x for x in (make, model) if x).strip()
    cat = sub = None
    label = text
    try:
        sugg = await client.autocomplete(text)
        for s in sugg if isinstance(sugg, list) else []:
            pf = s.get("predefined_filters") or {}
            if pf.get("category"):
                cat = pf["category"][0]
                if pf.get("sub_category"):
                    sub = pf["sub_category"][0]
                label = s.get("keyword") or text
                break
    except Exception:
        pass
    if cat is None:
        matches = ref.resolve_category(make or text, limit=1)
        if matches:
            cat = matches[0]["id"]
    if cat is None:
        cat = 5000 if condition == "new" else 2897  # New Cars / Used Cars root
    return cat, sub, label


@mcp.tool()
async def forsale_search_cars(
    make: str, model: str = "", year_min: Optional[int] = None, year_max: Optional[int] = None,
    price_min: Optional[float] = None, price_max: Optional[float] = None,
    max_mileage: Optional[int] = None, condition: str = "used",
    sorting: str = "newest", pages: int = 3,
) -> dict:
    """Attribute-aware car search. Resolves `make`→category and `model`→sub‑category
    (server‑side, bilingual) then applies client‑side filters for price, model year
    and mileage (parsed from the listing). `condition`: used | new. Returns cars
    with parsed year/mileage. Note: year/price filters drop listings whose value
    can't be parsed; mileage filter only drops when a value is found."""
    try:
        cat, sub, label = await _resolve_car(make, model, condition)
        text = " ".join(x for x in (make, model) if x).strip()
        items = await _gather_listings(text, category_id=cat, region_id=1,
                                       pages=max(1, min(pages, 5)), bilingual=True, sorting=sorting)
        out = []
        for it in items:
            p = _price(it)
            if price_min is not None and (p is None or p < price_min):
                continue
            if price_max is not None and (p is None or p > price_max):
                continue
            yr = _extract_year(it)
            if year_min is not None and (yr is None or yr < year_min):
                continue
            if year_max is not None and (yr is None or yr > year_max):
                continue
            km = _extract_km(it)
            if max_mileage is not None and km is not None and km > max_mileage:
                continue
            out.append({**it, "year": yr, "mileage_km": km})
        if sorting == "price_asc":
            out.sort(key=lambda x: _price(x) or 1e12)
        elif sorting == "price_desc":
            out.sort(key=lambda x: _price(x) or 0, reverse=True)
        return {
            "make": make, "model": model or None, "condition": condition,
            "resolved_category": cat, "resolved_sub_category": sub, "match_label": label,
            "filters_applied": {
                "server_side": ["make/model category", "keyword (bilingual)"],
                "client_side": [k for k, v in
                                {"year": year_min or year_max, "price": price_min or price_max,
                                 "mileage": max_mileage}.items() if v],
            },
            "count": len(out), "cars": out[:30],
        }
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_car_models(make: str) -> dict:
    """List models (sub‑categories) available for a car make, via autocomplete —
    each with its category/sub_category ids for precise searching."""
    try:
        sugg = await client.autocomplete(make)
        models, seen = [], set()
        for s in sugg if isinstance(sugg, list) else []:
            pf = s.get("predefined_filters") or {}
            if pf.get("sub_category"):
                sc = pf["sub_category"][0]
                if sc in seen:
                    continue
                seen.add(sc)
                models.append({"model": s.get("display_name") or s.get("keyword"),
                               "category": (pf.get("category") or [None])[0], "sub_category": sc})
        return {"make": make, "models": models}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_car_market(make: str, model: str = "", condition: str = "used", pages: int = 3) -> dict:
    """Car market analysis for a make/model: overall price stats plus a
    **price‑by‑model‑year breakdown** (a rough depreciation curve), from live
    comparable listings (bilingual, outlier‑trimmed)."""
    try:
        cat, sub, label = await _resolve_car(make, model, condition)
        text = " ".join(x for x in (make, model) if x).strip()
        items = await _gather_listings(text, category_id=cat, region_id=1,
                                       pages=max(1, min(pages, 5)), bilingual=True)
        prices = sorted(p for it in items if (p := _price(it)))
        if prices:
            med = statistics.median(prices)
            prices = [p for p in prices if med * 0.2 <= p <= med * 5]
        by_year: dict[int, list] = {}
        for it in items:
            p, yr = _price(it), _extract_year(it)
            if p and yr:
                by_year.setdefault(yr, []).append(p)
        year_rows = [{"year": y, "count": len(ps), "median_price": statistics.median(sorted(ps))}
                     for y, ps in sorted(by_year.items(), reverse=True)]
        return {"make": make, "model": model or None, "resolved_category": cat,
                "sample": len(items), "overall": _stats(prices), "by_year": year_rows}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_car_attributes(condition: str = "used", lang: str = "en") -> dict:
    """Live attribute schema for the cars category (the make/model/year/mileage/
    transmission fields used for filtering), via MasterData."""
    try:
        cat = 5000 if condition == "new" else 2897
        return {"category_id": cat, "attributes": await client.get_category_attributes(cat, lang=lang)}
    except Exception as e:
        return _err(e)


# ===========================================================================
# COMMUTE / DRIVE-TIME GEO
# ===========================================================================
@mcp.tool()
async def forsale_listings_within_drivetime(
    destination: str, max_minutes: float = 20, query: str = "", category_id: Optional[int] = None,
    avg_speed_kmh: float = 45, pages: int = 2,
) -> dict:
    """Find listings within an estimated `max_minutes` drive of a Kuwait
    destination (e.g. a workplace area). Uses each listing's area centroid and a
    road‑detour speed model — approximate, no live traffic. Sorted by ETA."""
    try:
        center = geo.resolve_place(destination)
        if not center:
            return {"error": f"unknown destination '{destination}'. Try forsale_list_areas."}
        items = await _gather_listings(query, category_id=category_id if category_id is not None else "",
                                       region_id=1, pages=max(1, min(pages, 4)), bilingual=bool(query))
        out = []
        for it in items:
            area = geo.match_district_name(_district(it) or "")
            if not area:
                continue
            km = geo.haversine_km(center["lat"], center["lon"], area["lat"], area["lon"])
            mins = geo.drive_time_minutes(km, avg_speed_kmh)
            if mins is not None and mins <= max_minutes:
                out.append({**it, "area": area["name"], "approx_km": km, "est_drive_min": mins})
        out.sort(key=lambda r: r["est_drive_min"])
        return {"destination": center, "max_minutes": max_minutes, "avg_speed_kmh": avg_speed_kmh,
                "count": len(out), "listings": out[:30],
                "note": "Drive times are straight-line estimates × road-detour factor; not live traffic."}
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_commute_estimate(adv_id: int, destination: str, avg_speed_kmh: float = 45, lang: str = "en") -> dict:
    """Estimated driving distance & time between a specific listing and a Kuwait
    destination, using the listing's precise geotag when available."""
    try:
        center = geo.resolve_place(destination)
        if not center:
            return {"error": f"unknown destination '{destination}'"}
        lat, lon, raw = await _geotag_of(adv_id, lang)
        source = "geotag"
        if not (lat and lon):  # fall back to the listing's district centroid
            area = geo.match_district_name(raw.get("district_name") or "")
            if area:
                lat, lon, source = area["lat"], area["lon"], "district_centroid"
        if not (lat and lon):
            return {"error": "listing has no usable location"}
        km = geo.haversine_km(center["lat"], center["lon"], lat, lon)
        return {"adv_id": adv_id, "title": raw.get("title"), "destination": center["name"],
                "location_source": source, "distance_km": km,
                "est_drive_min": geo.drive_time_minutes(km, avg_speed_kmh),
                "maps_link": geo.maps_link(lat, lon)}
    except Exception as e:
        return _err(e)


# ===========================================================================
# DIAGNOSTICS / HEALTH
# ===========================================================================
@mcp.tool()
async def forsale_health_check() -> dict:
    """Check 4Sale API connectivity, request-signing validity and rate-limit
    status. Returns an overall status (ok | degraded | rate_limited | down),
    per-endpoint probe results, average latency, remaining cooldown and a
    recommendation. Call this first if other tools start failing."""
    try:
        return await client.health_check()
    except Exception as e:
        return _err(e)


@mcp.tool()
async def forsale_api_status() -> dict:
    """Lightweight, no-network snapshot of the client's telemetry: request/error
    counts, last latency, last error, and any active local rate-limit cooldown.
    Use this to see recent behaviour without making a new API call."""
    h = dict(client.health)
    return {
        "device_id": client.device_id,
        "cooldown_remaining_s": client.cooldown_remaining(),
        "in_cooldown": client.cooldown_remaining() > 0,
        "requests": h["requests"], "errors": h["errors"], "rate_limited_hits": h["rate_limited"],
        "last_status": h["last_status"], "last_latency_ms": h["last_latency_ms"],
        "last_error": h["last_error"], "last_error_type": h["last_error_type"],
    }


if __name__ == "__main__":
    mcp.run()
