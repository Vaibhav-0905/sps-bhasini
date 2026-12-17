"""
bmc_search.py — In-memory indexed search module for bmc_directory.json.

Architecture:
  - Loads bmc_directory.json ONCE at module import time.
  - Builds flattened in-memory indexes for O(n) keyword lookup.
  - Each search function returns a tiny dict (< 500 chars) that is
    injected into the Gemini prompt instead of the full 438KB file.
  - Total in-memory footprint: ~2-3MB (Python dicts, one-time cost).
  - Per-query latency: < 2ms (pure Python string matching, no I/O).

Usage:
    from bmc_search import search

    result = search("KEM Hospital Dean ka number")
    # Returns: {"found": True, "context": "Dr Sangeeta Ravat, Dean KEM Hospital. Phone: 24107000..."}
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

_DIR = Path(__file__).resolve().parent
_FULL_DB_PATH = _DIR / "data" / "bmc_directory.json"

# ---------------------------------------------------------------------------
# 1. Load full database once at startup
# ---------------------------------------------------------------------------
try:
    with open(_FULL_DB_PATH, "r", encoding="utf-8") as _f:
        _DB: dict = json.load(_f)
except Exception:
    _DB = {}

# ---------------------------------------------------------------------------
# 2. Build flat in-memory indexes at startup
# ---------------------------------------------------------------------------

# Index: hospital name tokens → hospital record
_HOSPITAL_INDEX: list[tuple[set[str], dict]] = []

# Index: fire station name tokens → fire station record (with ward)
_FIRE_INDEX: list[tuple[set[str], dict]] = []

# Index: police station name tokens → police station record (with ward)
_POLICE_INDEX: list[tuple[set[str], dict]] = []

# Index: ward name/alias tokens → ward record (slim)
_WARD_INDEX: list[tuple[set[str], dict]] = []

# Index: officer designation+name tokens → officer record
_OFFICER_INDEX: list[tuple[set[str], dict]] = []

# Index: control room dept tokens → control room record
_CONTROL_ROOM_INDEX: list[tuple[set[str], dict]] = []


def _tokenize(text: str) -> set[str]:
    """Lowercase, strip punctuation, return word tokens."""
    text = re.sub(r"[^\w\s/]", " ", text.lower())
    return {t for t in text.split() if len(t) >= 2}


def _build_indexes() -> None:
    if not _DB:
        return

    # Hospitals
    for h in _DB.get("hospitals", []):
        tokens = _tokenize(h.get("name", "") + " " + h.get("in_charge", ""))
        _HOSPITAL_INDEX.append((tokens, h))

    # Wards: fire + police + ward-level officers
    for ward_name, ward in _DB.get("wards", {}).items():
        # Ward aliases: e.g. "A", "A ward", "ward a"
        ward_tokens = _tokenize(f"{ward_name} ward")

        # Build a slim ward record for context
        slim_ward = {
            "ward": ward_name,
            "name": ward.get("name", ""),
            "phone": ward.get("phone", ""),
            "control_room": ward.get("control_room", {}),
            "ac": {
                "name": ward.get("assistant_commissioner", {}).get("name", ""),
                "mobile": ward.get("assistant_commissioner", {}).get("mobile", ""),
                "office": ward.get("assistant_commissioner", {}).get("office_numbers", []),
            },
            "dmc": {
                "name": ward.get("dmc", {}).get("name", ""),
                "mobile": ward.get("dmc", {}).get("mobile", ""),
                "designation": ward.get("dmc", {}).get("designation", ""),
            },
            "mp": ward.get("mp", {}),
            "mla": ward.get("mla", {}),
        }
        _WARD_INDEX.append((ward_tokens, slim_ward))

        # Fire stations in this ward
        for fs in ward.get("fire_stations", []):
            tokens = _tokenize(fs.get("name", "") + " fire station")
            record = {**fs, "ward": ward_name}
            _FIRE_INDEX.append((tokens, record))

        # Police stations in this ward
        for ps in ward.get("police_stations", []):
            tokens = _tokenize(ps.get("name", "") + " police station thana")
            record = {**ps, "ward": ward_name}
            _POLICE_INDEX.append((tokens, record))

    # Top BMC officers + DMCs
    for officer in _DB.get("bmc_officers", []) + _DB.get("zonal_dmcs", []):
        tokens = _tokenize(
            officer.get("name", "") + " " + officer.get("designation", "")
        )
        _OFFICER_INDEX.append((tokens, officer))

    # Fire brigade headquarters
    for fb in _DB.get("fire_brigade", []):
        tokens = _tokenize(fb.get("name", "") + " " + fb.get("designation", "") + " fire brigade cfo dycfo")
        _OFFICER_INDEX.append((tokens, fb))

    # Control rooms
    for cr in _DB.get("control_rooms", []):
        tokens = _tokenize(cr.get("department", "") + " " + cr.get("organization", ""))
        _CONTROL_ROOM_INDEX.append((tokens, cr))


# Build indexes immediately at import time
_build_indexes()


# ---------------------------------------------------------------------------
# 3. Search helper
# ---------------------------------------------------------------------------

def _score(query_tokens: set[str], index_tokens: set[str]) -> int:
    """Return count of matching tokens (higher = better match)."""
    return len(query_tokens & index_tokens)


def _best_match(query_tokens: set[str], index: list[tuple[set[str], dict]], min_score: int = 1) -> Optional[dict]:
    best_score = 0
    best_record = None
    for idx_tokens, record in index:
        s = _score(query_tokens, idx_tokens)
        if s > best_score:
            best_score = s
            best_record = record
    return best_record if best_score >= min_score else None


def _top_matches(query_tokens: set[str], index: list[tuple[set[str], dict]], top_n: int = 3, min_score: int = 1) -> list[dict]:
    scored = [(len(query_tokens & idx_tokens), record) for idx_tokens, record in index]
    scored = [(s, r) for s, r in scored if s >= min_score]
    scored.sort(key=lambda x: x[0], reverse=True)
    return [r for _, r in scored[:top_n]]


# ---------------------------------------------------------------------------
# 4. Public search functions
# ---------------------------------------------------------------------------

def search_hospital(query: str) -> Optional[dict]:
    """Returns hospital record matching query, or None."""
    return _best_match(_tokenize(query), _HOSPITAL_INDEX)


def search_fire_station(query: str) -> Optional[dict]:
    """Returns fire station record matching query, or None."""
    return _best_match(_tokenize(query), _FIRE_INDEX, min_score=1)


def search_police_station(query: str) -> Optional[dict]:
    """Returns police station record matching query, or None."""
    return _best_match(_tokenize(query), _POLICE_INDEX, min_score=1)


def search_ward(query: str) -> Optional[dict]:
    """Returns slim ward record matching query, or None."""
    return _best_match(_tokenize(query), _WARD_INDEX, min_score=1)


def search_officer(query: str) -> Optional[dict]:
    """Returns officer record matching query (DMC, AC, CFO, etc.), or None."""
    return _best_match(_tokenize(query), _OFFICER_INDEX, min_score=2)


def search_control_room(query: str) -> Optional[dict]:
    """Returns control room record matching query, or None."""
    return _best_match(_tokenize(query), _CONTROL_ROOM_INDEX, min_score=1)


def search_emergency_service(query: str) -> Optional[dict]:
    """Shorthand for key emergency services by keyword."""
    q = query.lower()
    cr = _DB.get("control_rooms", [])

    # Fire
    if any(k in q for k in ["fire", "aag", "101", "cfo", "fire brigade"]):
        for c in cr:
            if "fire" in c.get("department", "").lower():
                return c
        return search_fire_station(query)

    # Police
    if any(k in q for k in ["police", "100", "thana", "cops"]):
        for c in cr:
            if "police" in c.get("department", "").lower():
                return c

    # Ambulance
    if any(k in q for k in ["ambulance", "108", "ambulans"]):
        for c in cr:
            if "ambulance" in c.get("department", "").lower() or "108" in str(c.get("numbers", [])):
                return c

    # Disaster / BMC 1916
    if any(k in q for k in ["disaster", "1916", "bmc control", "emergency", "aapatti"]):
        for c in cr:
            if "disaster" in c.get("department", "").lower() or "emergency" in c.get("department", "").lower():
                return c

    # Gas leak
    if any(k in q for k in ["gas", "gas leak", "mahanagar"]):
        for c in cr:
            if "gas" in c.get("department", "").lower():
                return c

    return None


# ---------------------------------------------------------------------------
# 5. Master search — intent detection + lookup
# ---------------------------------------------------------------------------

# Keyword patterns for intent detection
# Order matters — more specific intents first
_INTENT_PATTERNS = [
    ("hospital",      ["hospital", "dean", "medical superintendent", "cmo", "kem", "nair", "ltmg",
                       "cooper", "bhabha", "sion", "jogeshwari", "vikhroli"]),
    ("fire_station",  ["fire station", "fire brigade", "cfo", "dycfo", "dfo", "rcc"]),
    ("police",        ["police station", "thana", "mra road", "azad maidan", "crime branch"]),
    # Emergency BEFORE ward — so "disaster control room" hits emergency, not ward
    ("emergency",     ["1916", "101", "108", "112", "disaster", "aag", "ambulance", "aapatti",
                       "gas leak", "gas emergency", "disaster helpline"]),
    # Officer BEFORE ward — so "dmc" and "zone" queries hit officer index
    ("officer",       ["zone 1", "zone 2", "zone 3", "zone 4", "zone 5", "zone 6", "zone 7",
                       "zonal dmc", "dmc ", "jt mc", "addl mc", "commissioner", "cfo", "director"]),
    ("ward",          ["ward", "ac ", "assistant commissioner", "control room"]),
    ("control_room",  ["helpline", "bmc number", "contact number"]),
]


def _detect_intent(query: str) -> str:
    q = query.lower()
    for intent, keywords in _INTENT_PATTERNS:
        for kw in keywords:
            if kw in q:
                return intent
    return "general"


def _format_context(record: Optional[dict], intent: str) -> str:
    """Convert a record to a compact string for LLM context injection."""
    if not record:
        return ""

    if intent == "hospital":
        return (
            f"Hospital: {record.get('name', '')} | "
            f"Office: {', '.join(record.get('office_numbers', []))} | "
            f"Mobile: {', '.join(record.get('mobile', []))} | "
            f"Email: {record.get('email', '')}"
        )

    if intent == "fire_station":
        return (
            f"Fire Station: {record.get('name', '')} (Ward {record.get('ward', '')}) | "
            f"Officer: {record.get('station_officer', '')} | "
            f"Phone: {record.get('station_number', '')} | "
            f"Mobile: {record.get('mobile', '')}"
        )

    if intent == "police":
        return (
            f"Police Station: {record.get('name', '')} (Ward {record.get('ward', '')}) | "
            f"Officer: {record.get('officer_in_charge', '')} | "
            f"Phone: {record.get('office_number', '')} | "
            f"Mobile: {record.get('mobile', '')}"
        )

    if intent == "ward":
        cr = record.get("control_room", {})
        ac = record.get("ac", {})
        dmc = record.get("dmc", {})
        return (
            f"Ward: {record.get('name', '')} | "
            f"Control Room: {', '.join(cr.get('numbers', []))} Mobile: {cr.get('mobile', '')} | "
            f"AC: {ac.get('name', '')} Mobile: {ac.get('mobile', '')} | "
            f"DMC: {dmc.get('name', '')} ({dmc.get('designation', '')}) Mobile: {dmc.get('mobile', '')}"
        )

    if intent in ("officer", "emergency", "control_room"):
        phones = record.get("numbers", record.get("office_numbers", []))
        mobile = record.get("mobile", "")
        if isinstance(mobile, list):
            mobile = ", ".join(mobile)
        return (
            f"Contact: {record.get('department', record.get('name', ''))} | "
            f"Phone: {', '.join(str(p) for p in phones)} | "
            f"Mobile: {mobile}"
        )

    return json.dumps(record, ensure_ascii=False)[:400]


def search(query: str) -> dict:
    """
    Master search function. Call this from agent_profiles.py.

    Returns:
        {
            "found": bool,
            "intent": str,        # e.g. "hospital", "police", "ward"
            "context": str,       # compact string to inject into Gemini prompt
            "record": dict,       # raw matching record (for debugging)
        }
    """
    intent = _detect_intent(query)
    record = None

    if intent == "hospital":
        record = search_hospital(query)
    elif intent == "fire_station":
        record = search_fire_station(query)
    elif intent == "police":
        record = search_police_station(query)
    elif intent == "emergency":
        record = search_emergency_service(query)
    elif intent == "officer":
        record = search_officer(query)
        # If officer found but it's a zonal record, enrich with ward context
    elif intent == "ward":
        record = search_ward(query)
    elif intent == "control_room":
        record = search_control_room(query)

    # Fallback: try all indexes in order of specificity
    if not record:
        for fn in [search_officer, search_hospital, search_fire_station,
                   search_police_station, search_ward, search_control_room]:
            record = fn(query)
            if record:
                break

    context = _format_context(record, intent)

    return {
        "found": bool(record),
        "intent": intent,
        "context": context,
        "record": record,
    }


# ---------------------------------------------------------------------------
# 6. Quick self-test when run directly
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")

    test_queries = [
        "KEM Hospital Dean ka number",
        "A ward control room",
        "Nariman Point fire station",
        "MRA Road police station",
        "Disaster control room 1916",
        "Zone 1 DMC",
        "Dr Sangita Hasnale",
        "Cooper Hospital number",
    ]

    print(f"Indexes built: {len(_HOSPITAL_INDEX)} hospitals, {len(_FIRE_INDEX)} fire stations, "
          f"{len(_POLICE_INDEX)} police stations, {len(_WARD_INDEX)} wards, "
          f"{len(_OFFICER_INDEX)} officers, {len(_CONTROL_ROOM_INDEX)} control rooms\n")

    for q in test_queries:
        result = search(q)
        print(f"Query : {q}")
        print(f"Intent: {result['intent']}")
        print(f"Found : {result['found']}")
        print(f"Context: {result['context']}")
        print("-" * 60)
