"""
geo.py — Kuwait geography helpers for 4Sale location tools.

4Sale listings expose `geotag_lat`/`geotag_lon` (precise) and a `district_name`
string in search results. This module provides:
  * the 6 Kuwait governorates and ~50 well-known areas with approx. coordinates
    and Arabic names,
  * haversine distance,
  * place-name resolution (EN/AR) -> coordinates + governorate,
  * reverse lookup (coords -> nearest area / governorate),
  * mapping a 4Sale `district_name` string -> a known area (for cheap,
    enrichment-free proximity and per-area aggregation).

Coordinates are approximate area centroids — good enough for proximity ranking,
"near X" filtering and cross-area comparison, not survey-grade geocoding.
"""

from __future__ import annotations

import math
import re
from typing import Optional

# governorate -> (en, ar, lat, lon)
GOVERNORATES = {
    "asimah":   {"en": "Al Asimah (Capital)", "ar": "العاصمة",        "lat": 29.376, "lon": 47.977},
    "hawalli":  {"en": "Hawalli",             "ar": "حولي",           "lat": 29.312, "lon": 48.050},
    "farwaniya":{"en": "Al Farwaniyah",       "ar": "الفروانية",      "lat": 29.277, "lon": 47.940},
    "ahmadi":   {"en": "Al Ahmadi",           "ar": "الأحمدي",        "lat": 29.080, "lon": 48.080},
    "jahra":    {"en": "Al Jahra",            "ar": "الجهراء",        "lat": 29.337, "lon": 47.677},
    "mubarak":  {"en": "Mubarak Al-Kabeer",   "ar": "مبارك الكبير",   "lat": 29.250, "lon": 48.083},
}

# area -> {en, ar, gov, lat, lon}.  Keyed by lowercase english slug.
AREAS: dict[str, dict] = {
    # --- Capital ---
    "kuwait city": {"en": "Kuwait City", "ar": "مدينة الكويت", "gov": "asimah", "lat": 29.378, "lon": 47.990},
    "sharq":       {"en": "Sharq",        "ar": "شرق",          "gov": "asimah", "lat": 29.378, "lon": 48.000},
    "dasma":       {"en": "Dasma",        "ar": "الدسمة",       "gov": "asimah", "lat": 29.366, "lon": 48.003},
    "mansouriya":  {"en": "Mansouriya",   "ar": "المنصورية",    "gov": "asimah", "lat": 29.371, "lon": 47.996},
    "abdullah al-salem": {"en": "Abdullah Al-Salem", "ar": "عبدالله السالم", "gov": "asimah", "lat": 29.353, "lon": 47.984},
    "qadsiya":     {"en": "Qadsiya",      "ar": "القادسية",     "gov": "asimah", "lat": 29.348, "lon": 47.983},
    "shamiya":     {"en": "Shamiya",      "ar": "الشامية",      "gov": "asimah", "lat": 29.349, "lon": 47.972},
    "kaifan":      {"en": "Kaifan",       "ar": "كيفان",        "gov": "asimah", "lat": 29.341, "lon": 47.954},
    "adailiya":    {"en": "Adailiya",     "ar": "العديلية",     "gov": "asimah", "lat": 29.334, "lon": 47.974},
    "rawda":       {"en": "Rawda",        "ar": "الروضة",       "gov": "asimah", "lat": 29.331, "lon": 47.985},
    "faiha":       {"en": "Faiha",        "ar": "الفيحاء",      "gov": "asimah", "lat": 29.343, "lon": 47.990},
    "surra":       {"en": "Surra",        "ar": "السرة",        "gov": "asimah", "lat": 29.302, "lon": 47.972},
    "yarmouk":     {"en": "Yarmouk",      "ar": "اليرموك",      "gov": "asimah", "lat": 29.311, "lon": 47.965},
    "khaldiya":    {"en": "Khaldiya",     "ar": "الخالدية",     "gov": "asimah", "lat": 29.333, "lon": 47.964},
    "qortuba":     {"en": "Qortuba",      "ar": "قرطبة",        "gov": "asimah", "lat": 29.308, "lon": 47.958},
    "shuwaikh":    {"en": "Shuwaikh",     "ar": "الشويخ",       "gov": "asimah", "lat": 29.345, "lon": 47.930},
    "sulaibikhat": {"en": "Sulaibikhat",  "ar": "الصليبخات",    "gov": "asimah", "lat": 29.350, "lon": 47.917},
    "jaber al-ahmad": {"en": "Jaber Al-Ahmad", "ar": "جابر الأحمد", "gov": "asimah", "lat": 29.394, "lon": 47.918},
    "doha":        {"en": "Doha",         "ar": "الدوحة",       "gov": "asimah", "lat": 29.378, "lon": 47.820},
    # --- Hawalli ---
    "hawally":     {"en": "Hawally",      "ar": "حولي",         "gov": "hawalli", "lat": 29.333, "lon": 48.028},
    "salmiya":     {"en": "Salmiya",      "ar": "السالمية",     "gov": "hawalli", "lat": 29.340, "lon": 48.070},
    "jabriya":     {"en": "Jabriya",      "ar": "الجابرية",     "gov": "hawalli", "lat": 29.323, "lon": 48.022},
    "salwa":       {"en": "Salwa",        "ar": "سلوى",         "gov": "hawalli", "lat": 29.292, "lon": 48.078},
    "rumaithiya":  {"en": "Rumaithiya",   "ar": "الرميثية",     "gov": "hawalli", "lat": 29.312, "lon": 48.069},
    "bayan":       {"en": "Bayan",        "ar": "بيان",         "gov": "hawalli", "lat": 29.302, "lon": 48.050},
    "mishref":     {"en": "Mishref",      "ar": "مشرف",         "gov": "hawalli", "lat": 29.276, "lon": 48.067},
    "shaab":       {"en": "Shaab",        "ar": "الشعب",        "gov": "hawalli", "lat": 29.350, "lon": 48.050},
    "hateen":      {"en": "Hateen",       "ar": "حطين",         "gov": "hawalli", "lat": 29.288, "lon": 48.045},
    "zahra":       {"en": "Zahra",        "ar": "الزهراء",      "gov": "hawalli", "lat": 29.282, "lon": 48.038},
    # --- Farwaniya ---
    "farwaniya":   {"en": "Farwaniya",    "ar": "الفروانية",    "gov": "farwaniya", "lat": 29.277, "lon": 47.958},
    "jleeb al-shuyoukh": {"en": "Jleeb Al-Shuyoukh", "ar": "جليب الشيوخ", "gov": "farwaniya", "lat": 29.268, "lon": 47.920},
    "khaitan":     {"en": "Khaitan",      "ar": "خيطان",        "gov": "farwaniya", "lat": 29.289, "lon": 47.967},
    "riggae":      {"en": "Riggae",       "ar": "الرقعي",       "gov": "farwaniya", "lat": 29.301, "lon": 47.943},
    "andalous":    {"en": "Andalous",     "ar": "الأندلس",      "gov": "farwaniya", "lat": 29.300, "lon": 47.906},
    "ardiya":      {"en": "Ardiya",       "ar": "العارضية",     "gov": "farwaniya", "lat": 29.296, "lon": 47.920},
    "sabah al-nasser": {"en": "Sabah Al-Nasser", "ar": "صباح الناصر", "gov": "farwaniya", "lat": 29.270, "lon": 47.900},
    "omariya":     {"en": "Omariya",      "ar": "العمرية",      "gov": "farwaniya", "lat": 29.284, "lon": 47.945},
    # --- Ahmadi ---
    "ahmadi":      {"en": "Ahmadi",       "ar": "الأحمدي",      "gov": "ahmadi", "lat": 29.079, "lon": 48.084},
    "fahaheel":    {"en": "Fahaheel",     "ar": "الفحيحيل",     "gov": "ahmadi", "lat": 29.082, "lon": 48.130},
    "mangaf":      {"en": "Mangaf",       "ar": "المنقف",       "gov": "ahmadi", "lat": 29.097, "lon": 48.133},
    "mahboula":    {"en": "Mahboula",     "ar": "المهبولة",     "gov": "ahmadi", "lat": 29.151, "lon": 48.120},
    "abu halifa":  {"en": "Abu Halifa",   "ar": "أبو حليفة",    "gov": "ahmadi", "lat": 29.127, "lon": 48.123},
    "fintas":      {"en": "Fintas",       "ar": "الفنطاس",      "gov": "ahmadi", "lat": 29.173, "lon": 48.118},
    "sabahiya":    {"en": "Sabahiya",     "ar": "الصباحية",     "gov": "ahmadi", "lat": 29.067, "lon": 48.105},
    "egaila":      {"en": "Egaila",       "ar": "العقيلة",      "gov": "ahmadi", "lat": 29.190, "lon": 48.108},
    "wafra":       {"en": "Wafra",        "ar": "الوفرة",       "gov": "ahmadi", "lat": 28.639, "lon": 47.931},
    "sabah al-ahmad": {"en": "Sabah Al-Ahmad", "ar": "صباح الأحمد", "gov": "ahmadi", "lat": 28.760, "lon": 48.110},
    # --- Jahra ---
    "jahra":       {"en": "Jahra",        "ar": "الجهراء",      "gov": "jahra", "lat": 29.337, "lon": 47.677},
    "saad al-abdullah": {"en": "Saad Al-Abdullah", "ar": "سعد العبدالله", "gov": "jahra", "lat": 29.353, "lon": 47.717},
    "naseem":      {"en": "Naseem",       "ar": "النسيم",       "gov": "jahra", "lat": 29.347, "lon": 47.700},
    "sulaibiya":   {"en": "Sulaibiya",    "ar": "الصليبية",     "gov": "jahra", "lat": 29.270, "lon": 47.800},
    # --- Mubarak Al-Kabeer ---
    "sabah al-salem": {"en": "Sabah Al-Salem", "ar": "صباح السالم", "gov": "mubarak", "lat": 29.255, "lon": 48.073},
    "mubarak al-kabeer": {"en": "Mubarak Al-Kabeer", "ar": "مبارك الكبير", "gov": "mubarak", "lat": 29.260, "lon": 48.073},
    "messila":     {"en": "Messila",      "ar": "المسيلة",      "gov": "mubarak", "lat": 29.272, "lon": 48.103},
    "adan":        {"en": "Adan",         "ar": "العدان",       "gov": "mubarak", "lat": 29.262, "lon": 48.090},
    "qurain":      {"en": "Qurain",       "ar": "القرين",       "gov": "mubarak", "lat": 29.241, "lon": 48.075},
    "qusour":      {"en": "Qusour",       "ar": "القصور",       "gov": "mubarak", "lat": 29.252, "lon": 48.085},
    "funaitees":   {"en": "Funaitees",    "ar": "الفنيطيس",     "gov": "mubarak", "lat": 29.240, "lon": 48.103},
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)), 2)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z؀-ۿ ]", " ", (s or "").lower()).strip()


def resolve_place(name: str) -> Optional[dict]:
    """Resolve an area or governorate name (EN/AR) to coordinates + governorate."""
    q = _norm(name)
    if not q:
        return None
    # exact area
    for key, a in AREAS.items():
        if q == key or q == _norm(a["en"]) or q == _norm(a["ar"]):
            return {"name": a["en"], "name_ar": a["ar"], "type": "area",
                    "governorate": GOVERNORATES[a["gov"]]["en"], "lat": a["lat"], "lon": a["lon"]}
    # governorate
    for gkey, g in GOVERNORATES.items():
        if q == _norm(g["en"]) or q == _norm(g["ar"]) or q == gkey or gkey in q:
            return {"name": g["en"], "name_ar": g["ar"], "type": "governorate",
                    "governorate": g["en"], "lat": g["lat"], "lon": g["lon"]}
    # substring area
    for key, a in AREAS.items():
        if q in key or q in _norm(a["en"]) or q in _norm(a["ar"]) or _norm(a["en"]) in q:
            return {"name": a["en"], "name_ar": a["ar"], "type": "area",
                    "governorate": GOVERNORATES[a["gov"]]["en"], "lat": a["lat"], "lon": a["lon"]}
    return None


def match_district_name(district_name: str) -> Optional[dict]:
    """Map a 4Sale `district_name` string to a known area (for cheap, no-enrich
    proximity & per-area aggregation)."""
    if not district_name:
        return None
    return resolve_place(district_name)


def nearest_area(lat: float, lon: float) -> dict:
    """Reverse: nearest known area + its governorate for given coordinates."""
    best = None
    for a in AREAS.values():
        d = haversine_km(lat, lon, a["lat"], a["lon"])
        if best is None or d < best[0]:
            best = (d, a)
    d, a = best
    return {"area": a["en"], "area_ar": a["ar"],
            "governorate": GOVERNORATES[a["gov"]]["en"], "distance_km": d}


def list_areas() -> list[dict]:
    out = []
    for key, a in AREAS.items():
        out.append({"area": a["en"], "area_ar": a["ar"],
                    "governorate": GOVERNORATES[a["gov"]]["en"],
                    "lat": a["lat"], "lon": a["lon"]})
    return out


def drive_time_minutes(km: Optional[float], avg_speed_kmh: float = 45.0,
                       detour: float = 1.3) -> Optional[float]:
    """Estimate driving minutes from straight-line km using a road-detour factor
    and an average city speed. Approximate (no live traffic)."""
    if km is None:
        return None
    return round(km * detour / max(avg_speed_kmh, 1) * 60, 1)


def maps_link(lat, lon) -> Optional[str]:
    if lat in (None, "", 0) or lon in (None, "", 0):
        return None
    try:
        return f"https://www.google.com/maps?q={float(lat)},{float(lon)}"
    except (TypeError, ValueError):
        return None
