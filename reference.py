"""
reference.py — offline reference data for 4Sale:
  * full category taxonomy (509 nodes) loaded from data/categories.json
  * fuzzy English/Arabic category resolution
  * an English -> Arabic search-term dictionary (brands, product types, places)
  * region constants
  * helpers to slim down verbose listing objects for token efficiency
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Any, Optional

_DATA = os.path.join(os.path.dirname(__file__), "data", "categories.json")


@lru_cache(maxsize=1)
def _catalog() -> dict:
    with open(_DATA, encoding="utf-8") as f:
        return json.load(f)


def all_categories() -> dict:
    return _catalog()["categories"]


def vertical_ids() -> list:
    return _catalog()["verticals"]


def get_category(cat_id: Any) -> Optional[dict]:
    return all_categories().get(str(cat_id))


def verticals() -> list:
    cats = all_categories()
    return [cats[str(i)] for i in vertical_ids() if str(i) in cats]


def children_of(parent_id: Any) -> list:
    pid = int(parent_id)
    return sorted(
        (c for c in all_categories().values() if c.get("parent_id") == pid),
        key=lambda c: -(c.get("listings_count") or 0),
    )


def resolve_category(query: str, *, limit: int = 12) -> list:
    """Fuzzy match a category by English or Arabic name / slug. Returns the best
    matches ranked by exactness then listing volume."""
    q = (query or "").strip().lower()
    if not q:
        return []
    scored = []
    for c in all_categories().values():
        en = (c.get("name_en") or "").lower()
        ar = c.get("name_ar") or ""
        slug = (c.get("slug") or "").lower()
        score = 0
        if q == en or q == ar:
            score = 100
        elif en.startswith(q) or ar.startswith(q):
            score = 80
        elif q in en or q in ar or q in slug:
            score = 60
        elif q.replace(" ", "-") in slug:
            score = 50
        if score:
            scored.append((score, c.get("listings_count") or 0, c))
    scored.sort(key=lambda t: (-t[0], -t[1]))
    return [c for _, _, c in scored[:limit]]


# ---------------------------------------------------------------------------
# Regions (Kuwait). region_id 1 is the default national scope.
# ---------------------------------------------------------------------------
REGIONS = {
    1: {"en": "Kuwait (all)", "ar": "الكويت"},
}

# ---------------------------------------------------------------------------
# English -> Arabic search-term dictionary.
# Curated from the platform's own taxonomy + common Kuwaiti usage. Use the
# Arabic form as `search_string` to capture Arabic-only listings (most of them).
# ---------------------------------------------------------------------------
EN_AR_TERMS: dict[str, str] = {
    # vehicles / makes
    "used car": "سيارة مستعملة", "new car": "سيارة جديدة", "car": "سيارة",
    "toyota": "تويوتا", "nissan": "نيسان", "lexus": "لكزس", "honda": "هوندا",
    "bmw": "بي ام دبليو", "mercedes": "مرسيدس", "audi": "أودي", "ford": "فورد",
    "chevrolet": "شيفرولية", "gmc": "جي إم سي", "porsche": "بورش", "kia": "كيا",
    "land rover": "لاند روفر", "cadillac": "كاديلاك", "jaguar": "جاغوار",
    "hyundai": "هونداي", "mitsubishi": "ميتسوبيشي", "patrol": "باترول",
    "camry": "كامري", "corolla": "كورولا", "land cruiser": "لاندكروزر",
    "motorcycle": "دراجة نارية", "bike": "دراجة", "jet ski": "جت سكي",
    "boat": "قارب", "spare parts": "قطع غيار", "car for rent": "سيارة للإيجار",
    # electronics
    "iphone": "ايفون", "samsung": "سامسونغ", "phone": "هاتف", "mobile": "موبايل",
    "tablet": "تابلت", "ipad": "ايباد", "laptop": "لابتوب", "computer": "كمبيوتر",
    "camera": "كاميرا", "playstation": "بلاي ستيشن", "xbox": "اكس بوكس",
    "smart tv": "تلفزيون ذكي", "tv": "تلفزيون", "headphones": "سماعات",
    "smartwatch": "ساعة ذكية", "router": "راوتر", "printer": "طابعة",
    "monitor": "شاشة", "screen": "شاشة", "speaker": "مكبر صوت",
    # property
    "apartment for rent": "شقة للايجار", "apartment for sale": "شقة للبيع",
    "apartment": "شقة", "house": "بيت", "villa": "فيلا", "land": "أرض",
    "chalet": "شاليه", "farm": "مزرعة", "shop": "محل", "office": "مكتب",
    "floor": "دور", "furnished apartment": "شقة مفروشة", "warehouse": "مخزن",
    "building": "عمارة", "for rent": "للإيجار", "for sale": "للبيع",
    # furniture / home
    "furniture": "أثاث", "bedroom": "غرفة نوم", "living room": "غرفة جلوس",
    "kitchen": "مطبخ", "table": "طاولة", "sofa": "كنب", "curtains": "ستائر",
    "ac": "مكيف", "air conditioner": "تكييف", "fridge": "ثلاجة",
    "washing machine": "غسالة", "carpet": "سجاد",
    # fashion / gifts
    "watch": "ساعة", "perfume": "عطر", "gold": "ذهب", "jewelry": "مجوهرات",
    "shoes": "أحذية", "bag": "شنطة", "clothes": "ملابس", "sunglasses": "نظارات",
    # animals
    "dog": "كلب", "cat": "قطة", "horse": "حصان", "bird": "طيور", "sheep": "غنم",
    "camel": "ابل", "cats": "قطط", "dogs": "كلاب",
    # services / jobs / misc
    "job": "وظيفة", "tent": "خيمة", "generator": "مولد", "books": "كتب",
    "cleaning": "تنظيف", "moving": "نقل عفش", "delivery": "توصيل",
    "website": "موقع الكتروني", "design": "تصميم", "maintenance": "صيانة",
}


def translate_term(term: str) -> dict:
    """Return Arabic equivalent(s) for an English term, using the dictionary and,
    as a fallback, matching 4Sale category names."""
    t = (term or "").strip().lower()
    out = {"input": term, "arabic": None, "source": None, "category_matches": []}
    if t in EN_AR_TERMS:
        out["arabic"] = EN_AR_TERMS[t]
        out["source"] = "dictionary"
    else:
        # word-level translation: map known words, keep numbers/unknown tokens,
        # so multi-word queries like "iphone 15 pro" -> "ايفون 15 pro".
        words = t.split()
        mapped = [EN_AR_TERMS.get(w, w) for w in words]
        if any(EN_AR_TERMS.get(w) for w in words):
            arabic = " ".join(p for p in mapped if p)
            if arabic:
                out["arabic"] = arabic
                out["source"] = "dictionary(word)"
    # also surface category-name matches (gives authoritative platform Arabic)
    for c in resolve_category(term, limit=5):
        if c.get("name_en") and c.get("name_ar"):
            out["category_matches"].append(
                {"id": c["id"], "en": c["name_en"], "ar": c["name_ar"], "slug_url": c.get("slug_url")}
            )
    if not out["arabic"] and out["category_matches"]:
        out["arabic"] = out["category_matches"][0]["ar"]
        out["source"] = "category"
    return out


# ---------------------------------------------------------------------------
# Common car makes (English -> Arabic). Used cars resolve make->category and
# model->sub_category at runtime via autocomplete; this list seeds discovery.
# ---------------------------------------------------------------------------
CAR_MAKES = {
    "Toyota": "تويوتا", "Nissan": "نيسان", "Lexus": "لكزس", "Honda": "هوندا",
    "Mitsubishi": "ميتسوبيشي", "Ford": "فورد", "Chevrolet": "شيفرولية",
    "GMC": "جي إم سي", "Cadillac": "كاديلاك", "BMW": "بي ام دبليو",
    "Mercedes": "مرسيدس", "Audi": "أودي", "Porsche": "بورش", "Kia": "كيا",
    "Hyundai": "هونداي", "Land Rover": "لاند روفر", "Jaguar": "جاغوار",
    "Jeep": "جيب", "Dodge": "دودج", "Chrysler": "كرايسلر", "Infiniti": "انفينيتي",
    "Mazda": "مازدا", "Volkswagen": "فولكس فاجن", "Suzuki": "سوزوكي",
    "Mini": "ميني", "Bentley": "بنتلي", "Rolls Royce": "رولز رويس",
}


# ---------------------------------------------------------------------------
# Listing slimming — verbose API objects -> compact dicts (saves context).
# ---------------------------------------------------------------------------
_LISTING_KEEP = (
    "id", "title", "price", "asking_price", "slug", "desc_en", "desc_ar",
    "district_name", "district_id", "phone", "contact", "contact_no",
    "date_published", "images_count", "is_pm_enabled", "thumb", "cat_id",
    "category_id", "plan_id", "is_premium", "is_pinned", "user_id",
)


def slim_listing(item: dict) -> dict:
    if not isinstance(item, dict):
        return item
    out = {k: item[k] for k in _LISTING_KEEP if k in item and item[k] not in (None, "")}
    img = item.get("thumb") or (item.get("images") or [None])[0] or (item.get("thumb_images") or [None])[0]
    if img:
        out["image"] = img
    if item.get("slug"):
        out["url"] = f"https://www.q84sale.com/en/listing/{item['slug']}"
    return out


def slim_listings(resp: Any, *, max_items: int = 30) -> dict:
    """Normalise advancedSearch/getListings/getLatestListings response shapes
    into {total, pages, page, items[]}."""
    if not isinstance(resp, dict):
        return {"items": [], "raw": resp}
    listings = resp.get("listings", resp)
    items: list = []
    if isinstance(listings, dict):
        items = list(listings.get("pinned_items") or []) + list(listings.get("normal_items") or [])
    elif isinstance(listings, list):
        items = listings
    return {
        "total": resp.get("total_listings"),
        "pages": resp.get("total_pages"),
        "page": resp.get("page"),
        "count": len(items[:max_items]),
        "items": [slim_listing(i) for i in items[:max_items]],
    }
