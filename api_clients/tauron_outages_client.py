import hashlib
import json
import logging
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from utils.api_utils import resilient_get, ttl_cache

logger = logging.getLogger(__name__)

TAURON_AREA_OUTAGES_URL = "https://www.tauron-dystrybucja.pl/waapi/outages/area"
TAURON_STREETS_URL = "https://www.tauron-dystrybucja.pl/waapi/enum/geo/streets"
TAURON_OUTAGES_PAGE_URL = "https://www.tauron-dystrybucja.pl/wylaczenia"

KATOWICE_PROVINCE_GAID = 24
KATOWICE_DISTRICT_GAID = 109
KATOWICE_COMMUNE_GAID = 1709
KATOWICE_CITY_GAID = 9

TYPE_PLANNED = 1
TYPE_UNPLANNED = 2
ALL_STREETS_KEY = "*"

KATOWICE_LAT_MIN = 50.13
KATOWICE_LAT_MAX = 50.32
KATOWICE_LNG_MIN = 18.89
KATOWICE_LNG_MAX = 19.13

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json",
}

_ALL_STREET_ALIASES = {"*", "all", "all katowice", "katowice", "cale katowice", "wszystkie"}
_STREET_PREFIX_RE = re.compile(r"^(?:ul|al|pl|os)\.?\s+|^(?:skwer|rondo)\s+", re.IGNORECASE)
_PUNCT_TO_SPACE_RE = re.compile(r"[-,./;:]+")
_CITY_HEADER_RE = re.compile(r"(?:^|\n)\s*([^\n:]{2,60}?)\s*:")


def normalize_polish_text(text: str) -> str:
    """Lowercase text, transliterate Polish characters (including ł -> l), and collapse whitespace."""
    if not text:
        return ""
    lowered = str(text).lower().replace("ł", "l")
    decomposed = unicodedata.normalize("NFKD", lowered)
    without_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(without_marks.split())


def normalize_street_key(street: Optional[str]) -> str:
    """Normalize a user street input into a canonical matching key, or '*' for all of Katowice."""
    if street is None:
        return ALL_STREETS_KEY
    raw = str(street).strip()
    if not raw:
        return ALL_STREETS_KEY
    if normalize_polish_text(raw) in _ALL_STREET_ALIASES:
        return ALL_STREETS_KEY

    stripped = _STREET_PREFIX_RE.sub("", raw).strip()
    cleaned = _PUNCT_TO_SPACE_RE.sub(" ", stripped)
    normalized = normalize_polish_text(cleaned)
    if not normalized or normalized in _ALL_STREET_ALIASES:
        return ALL_STREETS_KEY
    return normalized


def _clean_message(message: Optional[str]) -> str:
    if not message:
        return ""
    return str(message).replace("\r\n", "\n").replace("\r", "\n").strip()


def _is_katowice_city_label(city_label: str) -> bool:
    norm = normalize_polish_text(city_label)
    return norm == "katowice" or norm.startswith(("katowice ", "katowice-", "katowice,"))


def extract_katowice_message_segment(message: str) -> str:
    """
    Extract only the Katowice section(s) from a TAURON outage message.

    If no explicit '<City>:' headers exist, return the cleaned message as-is.
    If explicit city headers exist and none is Katowice, return ''.
    """
    cleaned = _clean_message(message)
    if not cleaned:
        return ""

    matches = list(_CITY_HEADER_RE.finditer(cleaned))
    if not matches:
        return cleaned

    katowice_parts: List[str] = []
    for idx, match in enumerate(matches):
        city_name = match.group(1)
        start = match.start() if cleaned[match.start()] != "\n" else match.start() + 1
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(cleaned)
        if _is_katowice_city_label(city_name):
            part = cleaned[start:end].strip()
            if part:
                katowice_parts.append(part)

    return "\n".join(katowice_parts)


def is_katowice_outage(item: Dict[str, Any]) -> bool:
    """
    Determine whether a TAURON OutageItem pertains to Katowice.

    TAURON's area endpoint leaks nearby regional outages sharing IdsWWW 224
    (e.g., Goczałkowice-Zdrój, Pszczyna). Filter by explicit city text first,
    then fall back to Katowice's bounding box when no city headers are present.
    """
    if not isinstance(item, dict):
        return False

    cleaned = _clean_message(item.get("Message"))
    norm_msg = normalize_polish_text(cleaned)
    if re.search(r"(?<!\w)katowice(?!\w)", norm_msg):
        return True

    if _CITY_HEADER_RE.search(cleaned):
        return False

    center = item.get("Center")
    if isinstance(center, dict):
        try:
            lat = float(center.get("lat"))
            lng = float(center.get("lng"))
        except (TypeError, ValueError):
            return True
        return KATOWICE_LAT_MIN <= lat <= KATOWICE_LAT_MAX and KATOWICE_LNG_MIN <= lng <= KATOWICE_LNG_MAX

    return True


def matches_street(message: str, street_key: str) -> bool:
    """Return True if a TAURON outage message matches the normalized street_key."""
    if not street_key or street_key == ALL_STREETS_KEY:
        return True

    cleaned = _clean_message(message)
    segment = extract_katowice_message_segment(cleaned)
    if not segment:
        if _CITY_HEADER_RE.search(cleaned):
            return False
        segment = cleaned

    prepared = _PUNCT_TO_SPACE_RE.sub(" ", segment)
    normalized_segment = normalize_polish_text(prepared)
    if not normalized_segment:
        return False

    return re.search(rf"(?<!\w){re.escape(street_key)}(?!\w)", normalized_segment) is not None


def parse_iso_utc(ts: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-8601 UTC timestamp (ending with 'Z' or offset) into a UTC datetime."""
    if not isinstance(ts, str) or not ts.strip():
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_outage_hash(type_id: int, start_iso: str, end_iso: str, message: str) -> str:
    """Compute a deterministic SHA-256 content hash for change detection."""
    payload = json.dumps([type_id, start_iso, end_iso, message], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def get_katowice_outages(
    now_utc: Optional[datetime] = None,
    timeout: float = 15.0,
) -> Optional[List[Dict[str, Any]]]:
    """
    Fetch active and upcoming Katowice power outages from TAURON Dystrybucja WAAPI.

    Returns a sorted list of normalized outage dicts, or None if the API request failed.
    """
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    elif now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    else:
        now_utc = now_utc.astimezone(timezone.utc)

    from_date_str = now_utc.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    params = {
        "provinceGAID": KATOWICE_PROVINCE_GAID,
        "districtGAID": KATOWICE_DISTRICT_GAID,
        "communeGAID": KATOWICE_COMMUNE_GAID,
        "fromDate": from_date_str,
        "getLightingSupport": "false",
        "getServicedSwitching": "true",
    }

    try:
        resp = resilient_get(
            TAURON_AREA_OUTAGES_URL,
            params=params,
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
    except requests.exceptions.RequestException as exc:
        logger.warning("TAURON outages request failed: %s", exc)
        return None

    if resp.status_code != 200:
        logger.warning("TAURON outages API returned HTTP %s", resp.status_code)
        return None

    try:
        data = resp.json()
    except ValueError as exc:
        logger.warning("TAURON outages API returned invalid JSON: %s", exc)
        return None

    if not isinstance(data, dict):
        logger.warning("TAURON outages API returned unexpected payload type: %s", type(data).__name__)
        return None

    raw_items = data.get("OutageItems") or []
    if not isinstance(raw_items, list):
        return []

    outages: List[Dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        if item.get("IsActive") is False:
            continue
        outage_id = str(item.get("OutageId") or "").strip()
        if not outage_id:
            continue
        if not is_katowice_outage(item):
            continue

        start_iso = str(item.get("StartDate") or "").strip()
        end_iso = str(item.get("EndDate") or "").strip()
        modified_iso = str(item.get("Modified") or "").strip()

        start_dt = parse_iso_utc(start_iso)
        end_dt = parse_iso_utc(end_iso)
        if end_dt is not None and end_dt < now_utc:
            continue

        try:
            type_id = int(item.get("TypeId") or 0)
        except (TypeError, ValueError):
            type_id = 0

        message = _clean_message(item.get("Message"))
        katowice_message = extract_katowice_message_segment(message) or message
        content_hash = compute_outage_hash(type_id, start_iso, end_iso, katowice_message)

        outages.append(
            {
                "outage_id": outage_id,
                "type_id": type_id,
                "is_planned": type_id == TYPE_PLANNED,
                "is_unplanned": type_id == TYPE_UNPLANNED,
                "start_dt": start_dt,
                "end_dt": end_dt,
                "start_iso": start_iso,
                "end_iso": end_iso,
                "modified_iso": modified_iso,
                "message": message,
                "katowice_message": katowice_message,
                "content_hash": content_hash,
            }
        )

    def _sort_key(entry: Dict[str, Any]):
        urgency = 0 if entry["is_unplanned"] else 1
        start_dt_val = entry["start_dt"]
        has_no_start = 1 if start_dt_val is None else 0
        start_ts = start_dt_val.timestamp() if start_dt_val is not None else 0.0
        return (urgency, has_no_start, start_ts, entry["outage_id"])

    outages.sort(key=_sort_key)
    return outages


@ttl_cache(seconds=3600)
def search_katowice_streets(query: str, timeout: float = 2.0) -> List[Dict[str, Any]]:
    """Search Katowice street names via TAURON's geo street enumeration endpoint."""
    q = (query or "").strip()
    if len(q) < 3:
        return []

    try:
        resp = requests.get(
            TAURON_STREETS_URL,
            params={"ownerGAID": KATOWICE_CITY_GAID, "partName": q},
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        if resp.status_code != 200:
            return []
        raw_list = resp.json()
    except Exception:
        return []

    if not isinstance(raw_list, list):
        return []

    results: List[Dict[str, Any]] = []
    seen_keys = set()
    for entry in raw_list:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("Name") or entry.get("ShortName") or "").strip()
        full_name = str(entry.get("FullName") or name).strip()
        if not name:
            continue
        dedupe_key = (normalize_polish_text(name), normalize_polish_text(full_name))
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        try:
            gaid = int(entry.get("GAID") or 0)
        except (TypeError, ValueError):
            gaid = 0
        results.append({"name": name, "full_name": full_name, "gaid": gaid})

    return results
