"""
Live diagnostic harness — exercises the 4Sale client against the real API and
prints a pass/fail line per endpoint. Use it to confirm the signer still works
after any platform change.  Run:  python troubleshoot.py
"""

import asyncio
import json

import reference as ref
from forsale_client import ForsaleClient, ForsaleError


def ok(label, cond, extra=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}: {extra}")


async def check(label, coro, validate, describe=lambda r: ""):
    """Run a live check, classifying failures by error type."""
    try:
        r = await coro
        ok(label, validate(r), describe(r))
    except ForsaleError as e:
        tag = {"rate_limited": "RATE-LIMITED", "auth": "AUTH-FAIL",
               "transport": "NO-NETWORK", "not_found": "NOT-FOUND",
               "validation": "BAD-REQUEST", "server": "SERVER-ERR"}.get(
                   getattr(e, "error_type", ""), "FAIL")
        hint = f"  ({e.hint})" if getattr(e, "hint", None) else ""
        print(f"[{tag}] {label}: {e}{hint}")


async def main():
    # offline taxonomy
    v = ref.verticals()
    ok("offline categories", len(v) == 14, f"{len(ref.all_categories())} nodes, {len(v)} verticals")
    ok("resolve 'mobile'", bool(ref.resolve_category("mobile")), ref.resolve_category("mobile")[0]["name_en"])
    ok("translate 'iphone 15'", ref.translate_term("iphone 15")["arabic"] == "ايفون 15",
       ref.translate_term("iphone 15")["arabic"])

    c = ForsaleClient()
    try:
        # high-level health first
        hc = await c.health_check()
        print(f"\n[HEALTH] status={hc['status']} avg_latency={hc.get('avg_latency_ms')}ms "
              f"cooldown={hc['cooldown_remaining_s']}s — {hc['recommendation']}")
        for chk in hc["checks"]:
            print(f"         - {chk['endpoint']}: {'ok' if chk['ok'] else chk.get('error_type')}")
        if hc["status"] == "rate_limited":
            print("         (live endpoint checks below will be skipped while throttled)\n")
        print()

        ar = ref.translate_term("iphone")["arabic"]
        await check("autocomplete", c.autocomplete("iphone"),
                    lambda r: isinstance(r, list) and bool(r), lambda r: f"{len(r)} suggestions")
        await check("advancedSearch (en)", c.search("iphone", category_id=99, page=1, page_size=5),
                    lambda r: "total_listings" in r, lambda r: f"total={r.get('total_listings')}")
        await check("advancedSearch (ar)", c.search(ar, category_id=99, page=1, page_size=5),
                    lambda r: "total_listings" in r, lambda r: f"ar='{ar}' total={r.get('total_listings')}")
        await check("getLatestListings", c.latest_listings(page=1, page_size=5),
                    lambda r: bool(r), lambda r: f"total={r.get('total_listings')}")
        await check("getTrends", c.trends(), lambda r: "trends" in r,
                    lambda r: f"{len(r.get('trends', []))} terms")
        await check("valid-promo-codes", c.valid_promo_codes(),
                    lambda r: isinstance(r, list), lambda r: f"{len(r)} codes")
        await check("business-profile", c.get_business_profile("unlimited-tech-474"),
                    lambda r: r.get("user_id") is not None, lambda r: f"user_id={r.get('user_id')}")
        await check("business-profiles by category", c.business_profiles_in_category([99]),
                    lambda r: isinstance(r, list), lambda r: f"{len(r)} shops")
        await check("getlistingdetails", c.get_listing_details(20850451),
                    lambda r: "user_id" in r, lambda r: f"seller user_id={r.get('user_id')}")
        await check("listing score", c.get_listing_score(20850451),
                    lambda r: "listing_score" in r, lambda r: json.dumps(r))
        await check("sdui component", c.sdui_component("floating-timer-banner"),
                    lambda r: "component" in r, lambda r: "ok")
    finally:
        await c.aclose()


if __name__ == "__main__":
    asyncio.run(main())
