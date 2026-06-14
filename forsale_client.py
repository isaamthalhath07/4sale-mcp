"""
forsale_client.py — pure async API client for 4Sale (q84sale.com).

Zero MCP dependencies, so it can be imported and used standalone:

    import asyncio, forsale_client as fc
    async def main():
        c = fc.ForsaleClient()
        data = await c.search("iphone 15", category_id=99, page=1)
        print(data["response"]["total_listings"])
        await c.aclose()
    asyncio.run(main())

All requests to the private 4Sale API are signed with the reverse-engineered
`X-Custom-Authorization` scheme:

    ek  = "/" + last-3-segments-of( path[+ "?" + query] )
    eL  = json(body)         for write requests, else  '""'
    msg = "com.forsale.forsale.web:" + ek + ":" + eL + ":" + ts + ":" + SECRET
    sig = sha1( base64( utf8(msg) ) )           # 40 hex chars
    header X-Custom-Authorization = "com.forsale.forsale.web <ts> <sig>"

This was verified against 71/71 real captured requests and confirmed live.
The constants below are read straight out of the production web bundle.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import time
import uuid
from typing import Any, Optional

import httpx

# ----------------------------------------------------------------------------
# Constants (from the production Next.js bundle, module 42349)
# ----------------------------------------------------------------------------
APP_ID = "com.forsale.forsale.web"          # ef
SIGNING_SECRET = "403926033d001b5279df37cbbe5287b7c7c267fa"   # ei.Jh

# Domains / base versions (XJ / Gd / QH / bB / tW / MN)
LEGACY = "https://services.q84sale.com/live/index.php"   # QH  (PHP 5.6 monolith)
SERVICES_API = "https://services.q84sale.com/api"         # XJ  (PHP 8.x services)
APIS = "https://apis.q84sale.com/api"                     # Gd  (PHP 8.x microservices)
MEDIA = "https://media.q84sale.com"                       # GO
STATIC = "https://static.q84sale.com"

DEFAULT_REGION = 1            # Kuwait
DEFAULT_THUMB = 450
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36 Edg/149.0.0.0"
)


class ForsaleError(RuntimeError):
    """Base error for all 4Sale client failures.

    Attributes:
        status   — HTTP status or legacy envelope status (int) when known.
        payload  — parsed error body (dict/str) when available.
        endpoint — the request path that failed.
        hint     — an actionable next step for the caller/agent.
        error_type — short machine-readable category (e.g. "rate_limited").
    """

    error_type = "error"

    def __init__(self, message, *, status=None, payload=None, endpoint=None, hint=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.payload = payload
        self.endpoint = endpoint
        self.hint = hint
        self.retry_after = retry_after

    def to_dict(self) -> dict:
        return {
            "error": str(self),
            "error_type": self.error_type,
            "status": self.status,
            "endpoint": self.endpoint,
            "hint": self.hint,
            **({"retry_after": self.retry_after} if self.retry_after else {}),
        }


class ForsaleTransportError(ForsaleError):
    """Network/connection failure before a response was received."""
    error_type = "transport"


class ForsaleAuthError(ForsaleError):
    """Authentication/authorisation failure (bad signature, or login required)."""
    error_type = "auth"


class ForsaleRateLimitError(ForsaleError):
    """Anti-abuse throttling (HTTP 403 'Forbidden' / 429). Back off and retry later."""
    error_type = "rate_limited"


class ForsaleNotFoundError(ForsaleError):
    """The requested route or resource does not exist / returned no records."""
    error_type = "not_found"


class ForsaleValidationError(ForsaleError):
    """The request was rejected as invalid (bad params / malformed body)."""
    error_type = "validation"


class ForsaleServerError(ForsaleError):
    """The 4Sale backend returned a 5xx / internal error."""
    error_type = "server"


def _sign(ek: str, body_str: str, ts: str) -> str:
    msg = f"{APP_ID}:{ek}:{body_str}:{ts}:{SIGNING_SECRET}"
    b64 = base64.b64encode(msg.encode("utf-8")).decode("ascii")
    return hashlib.sha1(b64.encode("ascii")).hexdigest()


def _ek_from_url(url: str) -> str:
    # signed path = last 3 segments of the path (query string included verbatim)
    after = url.split("://", 1)[-1]
    path_and_query = "/" + after.split("/", 1)[1] if "/" in after else "/"
    segs = [s for s in path_and_query.split("/") if s]
    return "/" + "/".join(segs[-3:])


def _qs(params: Optional[dict]) -> str:
    """Deterministic query string. Supports list values as repeated `k[i]=v`
    (matches the frontend's `category_ids[0]=99` style)."""
    if not params:
        return ""
    parts = []
    for k, v in params.items():
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            for i, item in enumerate(v):
                parts.append(f"{k}[{i}]={item}")
        else:
            parts.append(f"{k}={v}")
    return "&".join(parts)


class ForsaleClient:
    """Async client wrapping every public 4Sale endpoint discovered from the
    web app. Read-only by default; write/auth endpoints require `auth_token`."""

    def __init__(
        self,
        *,
        device_id: Optional[str] = None,
        default_lang: str = "en",
        auth_token: Optional[str] = None,
        timeout: float = 30.0,
        max_retries: int = 2,
        retry_delay: float = 1.5,
    ):
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.cooldown_seconds = 90.0   # local backoff window after a rate-limit hit
        # lightweight health/telemetry tracker
        self.health = {
            "requests": 0, "errors": 0, "rate_limited": 0,
            "last_latency_ms": None, "last_status": None,
            "last_error": None, "last_error_type": None,
            "cooldown_until": 0.0,
        }
        self.device_id = (
            device_id
            or os.environ.get("FORSALE_DEVICE_ID")
            or f"web_user_{uuid.uuid4()}"
        )
        self.default_lang = default_lang
        self.auth_token = auth_token or os.environ.get("FORSALE_AUTH_TOKEN")
        self._http = httpx.AsyncClient(
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> "ForsaleClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    # ---- health/telemetry helpers ------------------------------------------
    def _enter_cooldown(self) -> None:
        self.health["cooldown_until"] = time.time() + self.cooldown_seconds
        self.health["rate_limited"] += 1

    def _record_error(self, etype: str, msg: str) -> None:
        self.health["errors"] += 1
        self.health["last_error"] = str(msg)[:160]
        self.health["last_error_type"] = etype

    def cooldown_remaining(self) -> float:
        return max(0.0, round(self.health["cooldown_until"] - time.time(), 1))

    def _classify(self, http_status, data, text, endpoint):
        """Map an error response to a specific exception + actionable hint, and
        update the health tracker (incl. entering a cooldown on rate-limits)."""
        legacy_status = data.get("status") if isinstance(data, dict) else None
        err = (data.get("error") if isinstance(data, dict) else None) or {}
        msg = None
        if isinstance(err, dict):
            msg = err.get("message_en") or err.get("error_message") or err.get("message")
        if not msg and isinstance(data, dict):
            msg = data.get("message")
        if not msg:
            msg = (text or "").strip()[:160] or f"HTTP {http_status}"
        body_l = (text or "").lower()
        eff = http_status if isinstance(http_status, int) and http_status >= 400 else legacy_status

        # 1) anti-abuse rate limiting (often an nginx 403 HTML page, or 429)
        if http_status == 429 or (http_status == 403 and ("<html" in body_l or "forbidden" in body_l)):
            self._enter_cooldown()
            self._record_error("rate_limited", msg)
            return ForsaleRateLimitError(
                f"rate-limited by 4Sale anti-abuse layer (HTTP {http_status})",
                status=http_status, endpoint=endpoint, payload=(text or "")[:200],
                retry_after=int(self.cooldown_seconds),
                hint=(f"Backed off; client set a ~{int(self.cooldown_seconds)}s local cooldown. "
                      "Reduce request volume or rotate FORSALE_DEVICE_ID, then retry."),
            )
        # 2) auth / signature
        if eff == 401 or any(s in body_l for s in
                             ("unauthorized request", "not logged in", "authorization token is required")):
            self._record_error("auth", msg)
            return ForsaleAuthError(
                msg, status=eff, endpoint=endpoint, payload=data,
                hint=("Public endpoints: usually a signing mismatch (check SIGNING_SECRET / path). "
                      "Account endpoints: pass a valid Bearer auth_token."),
            )
        # 3) not found / no records
        if eff == 404 or any(s in body_l for s in ("could not be found", "no records found", "not found")):
            self._record_error("not_found", msg)
            return ForsaleNotFoundError(
                msg, status=eff, endpoint=endpoint, payload=data,
                hint="Verify the id/slug/route exists; resolve ids via the search/category tools first.",
            )
        # 4) validation / bad request
        if eff in (400, 422):
            self._record_error("validation", msg)
            return ForsaleValidationError(
                msg, status=eff, endpoint=endpoint, payload=data,
                hint="Adjust parameters (e.g. advancedSearch needs a non-empty query OR a category_id).",
            )
        # 5) server / 5xx
        if isinstance(eff, int) and eff >= 500:
            self._record_error("server", msg)
            return ForsaleServerError(
                msg, status=eff, endpoint=endpoint, payload=data,
                hint="Transient backend error; retry after a short delay.",
            )
        self._record_error("error", msg)
        return ForsaleError(msg, status=eff, endpoint=endpoint, payload=data)

    # ---- core request -------------------------------------------------------
    async def _request(
        self,
        method: str,
        base: str,
        path: str,
        *,
        params: Optional[dict] = None,
        body: Optional[Any] = None,
        lang: Optional[str] = None,
        auth_token: Optional[str] = None,
        unwrap: bool = True,
        bypass_cooldown: bool = False,
    ) -> Any:
        lang = lang or self.default_lang
        path = path.strip("/")
        url = f"{base.rstrip('/')}/{path}"
        qs = _qs(params)
        if qs:
            url = f"{url}?{qs}"
        after = url.split("://", 1)[-1]
        endpoint = ("/" + after.split("/", 1)[1].split("?", 1)[0]) if "/" in after else path

        # Fail fast while in a local cooldown set after a prior rate-limit hit
        # (avoids hammering the anti-abuse layer and extending the block).
        if not bypass_cooldown:
            rem = self.cooldown_remaining()
            if rem > 0:
                raise ForsaleRateLimitError(
                    f"client in rate-limit cooldown (~{rem:.0f}s remaining)",
                    status=429, endpoint=endpoint, retry_after=rem,
                    hint="Wait for the cooldown to elapse, lower request volume, or rotate FORSALE_DEVICE_ID.",
                )

        ek = _ek_from_url(url)
        is_write = method.upper() != "GET" and body is not None
        body_str = json.dumps(body, separators=(",", ":"), ensure_ascii=False) if is_write else '""'
        token = auth_token or self.auth_token
        content = body_str.encode("utf-8") if is_write else None

        # Retry loop with backoff on throttling/5xx (mirrors the web app's
        # callDirectApi tries/retryDelay). ts & signature recomputed every attempt.
        resp = None
        start = time.perf_counter()
        for attempt in range(self.max_retries + 1):
            ts = str(int(time.time()))
            headers = {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Application-Source": "q84sale",
                "Version-Number": "web",
                "Device-Id": self.device_id,
                "Accept-Language": lang,
                "Origin": "https://www.q84sale.com",
                "Referer": "https://www.q84sale.com/",
                "X-Custom-Authorization": f"{APP_ID} {ts} {_sign(ek, body_str, ts)}",
            }
            if token:
                headers["Authorization"] = f"Bearer {token}"
            try:
                resp = await self._http.request(method, url, headers=headers, content=content)
            except httpx.HTTPError as e:
                if attempt < self.max_retries:
                    await asyncio.sleep(self.retry_delay * (attempt + 1))
                    continue
                self._record_error("transport", str(e))
                raise ForsaleTransportError(
                    f"network error calling {endpoint}: {e}", endpoint=endpoint,
                    hint="Check connectivity/DNS; the host may be unreachable or timing out.",
                ) from e
            if resp.status_code in (403, 429, 500, 502, 503, 504) and attempt < self.max_retries:
                await asyncio.sleep(self.retry_delay * (attempt + 1))
                continue
            break

        self.health["requests"] += 1
        self.health["last_latency_ms"] = round((time.perf_counter() - start) * 1000)
        self.health["last_status"] = resp.status_code

        text = resp.text
        try:
            data = resp.json()
        except Exception:
            data = None

        legacy_bad = isinstance(data, dict) and isinstance(data.get("status"), int) and data["status"] >= 400
        if resp.status_code >= 400 or legacy_bad:
            raise self._classify(resp.status_code, data, text, endpoint)

        # success path -----------------------------------------------------
        # Legacy monolith: {status:200, response:...}
        if unwrap and isinstance(data, dict) and "status" in data and "response" in data:
            return data["response"]
        # Modern services: {data:..., success/message/meta:...}
        _WRAPPER = {"data", "message", "success", "status", "status_code", "meta", "pagination", "code"}
        if unwrap and isinstance(data, dict) and "data" in data and set(data.keys()) <= _WRAPPER:
            return data["data"]
        return data if data is not None else text

    # ---- health check -------------------------------------------------------
    async def health_check(self) -> dict:
        """Probe the API (bypassing local cooldown) and report overall status,
        per-endpoint results, latency and rate-limit state."""
        async def probe(name, coro):
            t0 = time.perf_counter()
            try:
                await coro
                return {"endpoint": name, "ok": True, "latency_ms": round((time.perf_counter() - t0) * 1000)}
            except ForsaleError as e:
                return {"endpoint": name, "ok": False,
                        "latency_ms": round((time.perf_counter() - t0) * 1000),
                        "error_type": e.error_type, "error": str(e)[:140]}

        checks = [
            await probe("GET v1/promo/promo-codes/valid-promo-codes",
                        self._request("GET", SERVICES_API, "v1/promo/promo-codes/valid-promo-codes", bypass_cooldown=True)),
            await probe("POST V4/Trends/getTrends",
                        self._request("POST", LEGACY, "V4/Trends/getTrends", body={}, bypass_cooldown=True)),
        ]
        oks = sum(1 for c in checks if c["ok"])
        types = {c.get("error_type") for c in checks if not c["ok"]}
        if oks == len(checks):
            status = "ok"
        elif "rate_limited" in types:
            status = "rate_limited"
        elif oks == 0 and types <= {"transport"}:
            status = "down"
        elif oks == 0:
            status = "down"
        else:
            status = "degraded"
        rec = {
            "ok": "API reachable and signing valid.",
            "rate_limited": f"Throttled. Back off ~{int(self.cooldown_seconds)}s and/or rotate FORSALE_DEVICE_ID.",
            "degraded": "Some endpoints failing; see checks for details.",
            "down": "API unreachable; check connectivity or 4Sale availability.",
        }[status]
        lat = [c["latency_ms"] for c in checks if c["ok"]]
        return {
            "status": status,
            "recommendation": rec,
            "checks": checks,
            "avg_latency_ms": round(sum(lat) / len(lat)) if lat else None,
            "cooldown_remaining_s": self.cooldown_remaining(),
            "device_id": self.device_id,
            "telemetry": dict(self.health),
        }

    # ========================================================================
    # SEARCH & DISCOVERY
    # ========================================================================
    async def search(
        self,
        search_string: str = "",
        *,
        category_id: Any = "",
        sub_category_ids: Optional[list] = None,
        districts_ids: Optional[list] = None,
        region_id: int = DEFAULT_REGION,
        page: int = 1,
        page_size: int = 18,
        sorting: str = "newest",
        thumb_size: int = 300,
        lang: Optional[str] = None,
        extra_filters: Optional[dict] = None,
    ) -> Any:
        """Listings/advancedSearch — full-text + category + filter search.
        `sorting`: newest | oldest | price_asc | price_desc.
        Requires a non-empty `search_string` OR a `category_id`."""
        filters: dict = {"category": [str(category_id) if category_id != "" else ""]}
        if sub_category_ids:
            filters["sub_category"] = sub_category_ids
        if extra_filters:
            filters.update(extra_filters)
        body = {
            "category_id": str(category_id) if category_id not in ("", None) else "",
            "districts_ids": districts_ids or [region_id],
            "lang": lang or self.default_lang,
            "page": page,
            "page_size": page_size,
            "region_id": region_id,
            "screen_type": "categories",
            "search_string": search_string or "",
            "thumb_size": thumb_size,
            "translation": "",
            "sorting": sorting,
            "filters": filters,
            "category_type_override": "listings_full_filtration",
        }
        return await self._request("POST", LEGACY, "V4/Listings/advancedSearch", body=body, lang=lang)

    async def autocomplete(self, search_string: str, *, lang: Optional[str] = None) -> Any:
        """Listings/autocompleteSearch — resolves a term to keyword suggestions
        with predefined category/sub_category filters."""
        return await self._request(
            "POST", LEGACY, "V4/Listings/autocompleteSearch",
            body={"lang": lang or self.default_lang, "search_string": search_string}, lang=lang,
        )

    async def browse_category(
        self, category_id: int, *, region_id: int = DEFAULT_REGION,
        page: int = 1, page_size: int = 18, sorting: str = "newest",
        thumb_size: int = 300, lang: Optional[str] = None,
    ) -> Any:
        """Listings/getListings — paginated browse of a category (no keyword)."""
        body = {
            "lang": lang or self.default_lang, "page": page, "page_size": page_size,
            "region_id": region_id, "category_id": category_id, "sorting": sorting,
            "thumb_size": thumb_size, "screen_type": "categories",
            "category_type_override": "listings_full_filtration", "filters": {"category": [str(category_id)]},
        }
        return await self._request("POST", LEGACY, "V4/Listings/getListings", body=body, lang=lang)

    async def latest_listings(
        self, *, region_id: int = DEFAULT_REGION, page: int = 1,
        page_size: int = 18, thumb_size: int = 300, lang: Optional[str] = None,
    ) -> Any:
        """Listings/getLatestListings — newest listings across the marketplace."""
        body = {"lang": lang or self.default_lang, "page": page, "page_size": page_size,
                "region_id": region_id, "thumb_size": thumb_size}
        return await self._request("POST", LEGACY, "V4/Listings/getLatestListings", body=body, lang=lang)

    async def trends(self, *, lang: Optional[str] = None) -> Any:
        """Trends/getTrends — trending search terms (ar/en)."""
        return await self._request("POST", LEGACY, "V4/Trends/getTrends", body={}, lang=lang)

    async def recommended(
        self, adv_id: int, *, category_id: int, region_id: int = DEFAULT_REGION,
        thumb_size: str = "450", lang: Optional[str] = None,
    ) -> Any:
        """Recommend/getListings — recommendation engine (similar/related ads)."""
        body = {"device_id": self.device_id, "region_id": region_id, "adv_id": adv_id,
                "thumb_size": str(thumb_size), "category_id": category_id}
        return await self._request("POST", LEGACY, "V4/Recommend/getListings", body=body, lang=lang)

    async def search_cards(self, category_id: Any, q: str, *, lang: Optional[str] = None) -> Any:
        """listing-service/search/cards — sponsored/promo cards for a search."""
        return await self._request(
            "GET", SERVICES_API, "v1/listing-service/search/cards",
            params={"category_id": category_id, "q": q}, lang=lang,
        )

    async def map_recommended(self, category_id: int, *, lang: Optional[str] = None) -> Any:
        """map-recommended-service/listing — map-based recommended listings."""
        return await self._request(
            "GET", APIS, "v1/map-recommended-service/listing",
            params={"category_id": category_id}, lang=lang,
        )

    # ========================================================================
    # LISTINGS
    # ========================================================================
    async def get_listing(self, adv_id: int, *, lang: Optional[str] = None) -> Any:
        """Listings/getListing — raw full listing record (by adv_id)."""
        return await self._request("POST", LEGACY, "V4/Listings/getListing",
                                   body={"adv_id": adv_id, "lang": lang or self.default_lang}, lang=lang)

    async def get_listing_details(self, adv_id: int, *, lang: Optional[str] = None) -> Any:
        """Listings/getlistingdetails — rich detail incl. seller user_id,
        attributes, breadcrumbs, geo, images, bundle/plan."""
        body = {"adv_id": adv_id, "lang": lang or self.default_lang, "site": "4sale"}
        return await self._request("POST", LEGACY, "V4/Listings/getlistingdetails", body=body, lang=lang)

    async def get_listing_score(self, listing_id: int, *, lang: Optional[str] = None) -> Any:
        """listing-service/listings/{id}/details — quality score + CTA count."""
        return await self._request("GET", SERVICES_API, f"v1/listing-service/listings/{listing_id}/details", lang=lang)

    async def increment_views(self, listing_id: int, *, lang: Optional[str] = None) -> Any:
        """listings/increment-views/{id} — returns the live view counter."""
        return await self._request("GET", SERVICES_API, f"v2/listings/increment-views/{listing_id}", lang=lang)

    async def core_cards(self, screen_name: str, adv_id: int, *, category_id: Any = None,
                         lang: Optional[str] = None) -> Any:
        """core/cards — server-driven contextual cards for a screen."""
        params = {"screen_name": screen_name, "adv_id": adv_id}
        if category_id is not None:
            params["category_id"] = category_id
        return await self._request("GET", APIS, "v2/core/cards", params=params, lang=lang)

    # ========================================================================
    # SELLERS / BUSINESS PROFILES / REPUTATION
    # ========================================================================
    async def get_business_profile(self, slug: str, *, lang: Optional[str] = None) -> Any:
        """users/business-profiles/{slug} — verified shop profile (member_since,
        contact_numbers, verification, logo)."""
        return await self._request("GET", APIS, f"v1/users/business-profiles/{slug}", lang=lang)

    async def business_profiles_in_category(self, category_ids: list, *, lang: Optional[str] = None) -> Any:
        """users/business-profiles/filter-by-category — verified shops in a category,
        with matched_items_count per shop."""
        return await self._request(
            "GET", APIS, "v1/users/business-profiles/filter-by-category",
            params={"category_ids": category_ids}, lang=lang,
        )

    async def seller_service_ads(self, listing_id: int, user_id: int, category_id: int,
                                 *, lang: Optional[str] = None) -> Any:
        """listing-service/user-services/ads/{listing_id} — other service ads by
        the same provider (for service-type categories)."""
        return await self._request(
            "GET", APIS, f"v1/listing-service/user-services/ads/{listing_id}",
            params={"user_id": user_id, "category_id": category_id}, lang=lang,
        )

    # ========================================================================
    # CATEGORIES / TAXONOMY (live)
    # ========================================================================
    async def get_category(self, category_id: int, *, region_id: int = DEFAULT_REGION,
                          lang: Optional[str] = None) -> Any:
        """MasterData/getCategory — live category metadata + description."""
        body = {"lang": lang or self.default_lang, "category_id": category_id, "region_id": region_id}
        return await self._request("POST", LEGACY, "V4/MasterData/getCategory", body=body, lang=lang)

    async def get_category_parents(self, category_id: int, *, lang: Optional[str] = None) -> Any:
        """MasterData/getParents — breadcrumb ancestry for a category."""
        body = {"lang": lang or self.default_lang, "category_id": category_id}
        return await self._request("POST", LEGACY, "V4/MasterData/getParents", body=body, lang=lang)

    async def get_category_attributes(self, category_id: int, *, region_id: int = DEFAULT_REGION,
                                      lang: Optional[str] = None) -> Any:
        """MasterData/getCategoriesAttWithDetails — attribute schema for a category
        (drives precise filtering)."""
        body = {"lang": lang or self.default_lang, "category_id": category_id, "region_id": region_id}
        return await self._request("POST", LEGACY, "V4/MasterData/getCategoriesAttWithDetails", body=body, lang=lang)

    # ========================================================================
    # GEO
    # ========================================================================
    async def get_subdistricts(self, district_id: int, *, lang: Optional[str] = None) -> Any:
        """District/getSubDistricts — child districts for a district."""
        body = {"lang": lang or self.default_lang, "district_id": district_id}
        return await self._request("POST", LEGACY, "V4/District/getSubDistricts", body=body, lang=lang)

    async def get_districts(self, *, region_id: int = DEFAULT_REGION, lang: Optional[str] = None) -> Any:
        """District/getDistricts — the governorate/district master list for a region."""
        body = {"lang": lang or self.default_lang, "region_id": region_id}
        return await self._request("POST", LEGACY, "V4/District/getDistricts", body=body, lang=lang)

    # ========================================================================
    # PROMOTIONS / SDUI
    # ========================================================================
    async def valid_promo_codes(self, *, lang: Optional[str] = None) -> Any:
        """promo/promo-codes/valid-promo-codes — currently active promo codes."""
        return await self._request("GET", SERVICES_API, "v1/promo/promo-codes/valid-promo-codes", lang=lang)

    async def sdui_component(self, name: str, *, os_: str = "web", version: int = 1,
                            lang: Optional[str] = None) -> Any:
        """sdui/components/{name} — server-driven UI component spec + analytics."""
        return await self._request("GET", APIS, f"v1/sdui/components/{name}",
                                   params={"os": os_, "version": version}, lang=lang)

    # ========================================================================
    # ANALYTICS (read)
    # ========================================================================
    async def top_viewed(self, *, region_id: int = DEFAULT_REGION, lang: Optional[str] = None) -> Any:
        """Analytics/getTopViewed — most-viewed listings."""
        return await self._request("POST", LEGACY, "V4/Analytics/getTopViewed",
                                   body={"lang": lang or self.default_lang, "region_id": region_id}, lang=lang)

    # ========================================================================
    # AUTHENTICATED (require a Bearer token via auth_token)
    # ========================================================================
    async def my_reactions(self, *, auth_token: Optional[str] = None, lang: Optional[str] = None) -> Any:
        """listing-service/listings/my-reactions — the signed-in user's reactions."""
        return await self._request("GET", SERVICES_API, "v1/listing-service/listings/my-reactions",
                                   auth_token=auth_token, lang=lang)

    async def auth_user(self, *, auth_token: Optional[str] = None, lang: Optional[str] = None) -> Any:
        """users/auth/user — the signed-in user's profile."""
        return await self._request("GET", SERVICES_API, "v1/users/auth/user",
                                   auth_token=auth_token, lang=lang)

    async def get_favorites(self, *, auth_token: Optional[str] = None, page: int = 1,
                           lang: Optional[str] = None) -> Any:
        """Favorites/getFavorites — the signed-in user's saved listings."""
        body = {"lang": lang or self.default_lang, "page": page}
        return await self._request("POST", LEGACY, "V4/Favorites/getFavorites",
                                   body=body, auth_token=auth_token, lang=lang)
