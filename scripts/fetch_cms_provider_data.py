import argparse
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROVIDER_DATASET = "4pq5-n9py"
DEFICIENCY_DATASET = "r5ix-sfxw"
API_BASE = "https://data.cms.gov/provider-data/api/1/datastore/query"
SPRINGFIELD_IL = (39.7817, -89.6501)
FETCH_ATTEMPTS = 3
FETCH_TIMEOUT = 45


def fetch_dataset(dataset: str, conditions: list[tuple[str, str]], limit: int = 5000, offset: int = 0) -> dict:
    params: dict[str, str | int] = {"limit": limit, "offset": offset}
    for index, (field, value) in enumerate(conditions):
        params[f"conditions[{index}][property]"] = field
        params[f"conditions[{index}][value]"] = value
        params[f"conditions[{index}][operator]"] = "="
    url = f"{API_BASE}/{dataset}/0?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "Caregos CMS ETL"})
    last_error: BaseException | None = None
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as response:
                return json.loads(response.read().decode("utf-8"))
        except (TimeoutError, urllib.error.URLError, OSError) as error:
            last_error = error
            if attempt < FETCH_ATTEMPTS:
                time.sleep(attempt * 2)
    raise RuntimeError(f"CMS fetch failed for {dataset} offset {offset}: {last_error}") from last_error


def fetch_all(dataset: str, conditions: list[tuple[str, str]], page_size: int = 500) -> list[dict]:
    rows: list[dict] = []
    offset = 0
    while True:
        payload = fetch_dataset(dataset, conditions, limit=page_size, offset=offset)
        batch = payload.get("results", [])
        rows.extend(batch)
        if len(batch) < page_size:
            return rows
        offset += page_size


def to_float(value, default: float = 0.0) -> float:
    try:
        if value in (None, ""):
            return default
        return float(str(value).replace(",", ""))
    except ValueError:
        return default


def to_int(value, default: int = 0) -> int:
    return int(round(to_float(value, float(default))))


def optional_number(value, digits: int = 0):
    """Return None when CMS leaves a measure blank, so it is never shown as zero."""
    if value in (None, ""):
        return None
    try:
        number = float(str(value).replace(",", ""))
    except ValueError:
        return None
    return round(number, digits) if digits else int(round(number))


def slugify(value: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return text or "facility"


def title_case_name(value: str) -> str:
    small = {"of", "and", "the", "on", "at"}
    words = []
    for word in value.split():
        lower = word.lower()
        words.append(lower if lower in small else lower[:1].upper() + lower[1:])
    return " ".join(words)


def haversine(lat: float, lon: float, origin: tuple[float, float] = SPRINGFIELD_IL) -> float:
    if not lat or not lon:
        return 0.0
    lat1, lon1 = map(math.radians, origin)
    lat2, lon2 = map(math.radians, (lat, lon))
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return round(3958.8 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 1)


def severity_bucket(code: str) -> tuple[str, str, str]:
    code = (code or "").upper()
    scope = {"A": "Isolated", "D": "Isolated", "G": "Isolated", "J": "Isolated", "B": "Pattern", "E": "Pattern", "H": "Pattern", "K": "Pattern", "C": "Widespread", "F": "Widespread", "I": "Widespread", "L": "Widespread"}.get(code, "Isolated")
    if code in {"G", "H", "I"}:
        return scope, "high", "Actual harm"
    if code in {"J", "K", "L"}:
        return scope, "high", "Immediate jeopardy"
    if code in {"D", "E", "F"}:
        return scope, "mid", "Potential for harm"
    return scope, "low", "No actual harm"


def deficiency_to_public(row: dict) -> dict:
    tag = str(row.get("deficiency_tag_number") or "").lstrip("0")
    code = row.get("scope_severity_code", "")
    scope, sev, harm = severity_bucket(code)
    survey = "Complaint investigation" if row.get("complaint_deficiency") == "Y" else row.get("survey_type", "Health")
    return {
        "date": row.get("survey_date", ""),
        "ftag": f"{row.get('deficiency_prefix', 'F')}-{tag or '000'}",
        "scope": scope,
        "sev": sev,
        "harm": harm,
        "text": row.get("deficiency_description", ""),
        "survey": survey,
        "category": row.get("deficiency_category", ""),
    }


def normalize_provider(row: dict, defs: list[dict]) -> dict:
    ccn = row.get("cms_certification_number_ccn", "")
    beds = to_int(row.get("number_of_certified_beds"))
    residents = to_float(row.get("average_number_of_residents_per_day"))
    occupancy = round((residents / beds) * 100) if beds and residents else None
    lat = to_float(row.get("latitude"))
    lon = to_float(row.get("longitude"))
    name = title_case_name(row.get("provider_name", ""))
    abuse = str(row.get("abuse_icon", "")).upper() == "Y"
    sff_status = row.get("special_focus_status", "")
    return {
        "id": f"{slugify(name)}-{ccn}",
        "ccn": ccn,
        "name": name,
        "city": f"{title_case_name(row.get('citytown', ''))}, {row.get('state', '')}",
        "address": f"{title_case_name(row.get('provider_address', ''))}, {title_case_name(row.get('citytown', ''))}, {row.get('state', '')} {row.get('zip_code', '')}",
        "ownership": row.get("ownership_type", ""),
        "beds": beds,
        "occupancy": occupancy,
        "overall": to_int(row.get("overall_rating"), 0),
        "health": to_int(row.get("health_inspection_rating"), 0),
        "staffing": to_int(row.get("staffing_rating"), 0),
        "qm": to_int(row.get("qm_rating"), 0),
        "rnHrs": optional_number(row.get("reported_rn_staffing_hours_per_resident_per_day"), 2),
        "totalHrs": optional_number(row.get("reported_total_nurse_staffing_hours_per_resident_per_day"), 2),
        "turnover": optional_number(row.get("total_nursing_staff_turnover")),
        "deficiencies": len(defs),
        "sevHigh": len([item for item in defs if item.get("sev") == "high"]),
        "fines": to_int(row.get("total_amount_of_fines_in_dollars")),
        "sff": bool(sff_status),
        "sffStatus": sff_status,
        "abuse": abuse,
        "distance": haversine(lat, lon),
    }


def build_public_data(providers: list[dict], raw_defs_by_ccn: dict[str, list[dict]]) -> tuple[list[dict], dict[str, list[dict]]]:
    # Keep every finding CMS returns: counts on the site are derived from this list.
    defs_by_ccn = {
        ccn: [deficiency_to_public(item) for item in sorted(rows, key=lambda item: item.get("survey_date", ""), reverse=True)]
        for ccn, rows in raw_defs_by_ccn.items()
    }
    facilities = [
        normalize_provider(row, defs_by_ccn.get(row.get("cms_certification_number_ccn", ""), []))
        for row in providers
    ]
    facilities.sort(key=lambda item: (item["city"], item["name"]))
    public_defs = {facility["id"]: defs_by_ccn.get(facility["ccn"], []) for facility in facilities}
    return facilities, public_defs


def build_metadata(providers: list[dict], facilities: list[dict], state: str, county: str) -> dict:
    return {
        "source": "CMS Provider Data Catalog",
        "providerDataset": PROVIDER_DATASET,
        "deficiencyDataset": DEFICIENCY_DATASET,
        "state": state,
        "county": county,
        "facilityCount": len(facilities),
        "processingDates": sorted({row.get("processing_date", "") for row in providers if row.get("processing_date")}),
    }


def write_public_outputs(out: Path, raw_dir: Path, metadata: dict, facilities: list[dict], public_defs: dict) -> None:
    (raw_dir / "public_facilities_sangamon_il.json").write_text(json.dumps({"metadata": metadata, "facilities": facilities, "defs": public_defs}, ensure_ascii=True, indent=2), encoding="utf-8")
    write_data_js(out, metadata, facilities, public_defs)


def js_assign(name: str, value) -> str:
    return f"window.{name} = {json.dumps(value, ensure_ascii=True, indent=2)};"


def write_data_js(out: Path, metadata: dict, facilities: list[dict], public_defs: dict[str, list[dict]]) -> None:
    js = "\n".join(
        [
            "/* Generated from CMS Provider Data Catalog. Do not edit by hand.",
            f"   Dataset: Provider Information ({PROVIDER_DATASET}), Health Deficiencies ({DEFICIENCY_DATASET}). */",
            js_assign("DATA_SOURCE", metadata),
            js_assign("FACILITIES", facilities),
            "window.DEFS = " + json.dumps(public_defs, ensure_ascii=True, indent=2) + ";",
            "window.DEFICIENCIES = window.DEFS[window.FACILITIES[0]?.id] || [];",
            "",
        ]
    )
    out.write_text(js, encoding="utf-8")


def use_cached_public_data(raw_dir: Path, out: Path, error: BaseException) -> bool:
    cache_path = raw_dir / "public_facilities_sangamon_il.json"
    if not cache_path.exists():
        return False

    cached = json.loads(cache_path.read_text(encoding="utf-8"))
    metadata = cached.get("metadata")
    facilities = cached.get("facilities")
    public_defs = cached.get("defs")
    if not isinstance(metadata, dict) or not isinstance(facilities, list) or not isinstance(public_defs, dict):
        return False

    metadata = {**metadata, "cacheFallback": True}
    write_data_js(out, metadata, facilities, public_defs)
    print(
        json.dumps(
            {
                "status": "cached",
                "reason": str(error),
                "facilities": len(facilities),
                "out": str(out),
                "cache": str(cache_path),
                "source": metadata,
            },
            indent=2,
        )
    )
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch CMS Provider Data and generate styles/data.js.")
    parser.add_argument("--state", default="IL")
    parser.add_argument("--county", default="Sangamon")
    parser.add_argument("--out", default=str(ROOT / "styles" / "data.js"))
    parser.add_argument("--raw-dir", default=str(ROOT / "content" / "cms"))
    parser.add_argument("--from-cache", action="store_true", help="Rebuild public data from the cached raw CMS files without network access.")
    args = parser.parse_args()

    raw_dir = Path(args.raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)

    if args.from_cache:
        providers = json.loads((raw_dir / "provider_info_sangamon_il.json").read_text(encoding="utf-8"))
        raw_defs_by_ccn = json.loads((raw_dir / "health_deficiencies_sangamon_il.json").read_text(encoding="utf-8"))
        facilities, public_defs = build_public_data(providers, raw_defs_by_ccn)
        metadata = build_metadata(providers, facilities, args.state, args.county)
        write_public_outputs(Path(args.out), raw_dir, metadata, facilities, public_defs)
        print(json.dumps({"status": "rebuilt", "facilities": len(facilities), "out": args.out, "source": metadata}, indent=2))
        return

    try:
        providers = fetch_all(PROVIDER_DATASET, [("state", args.state), ("countyparish", args.county)])
        if not providers:
            raise SystemExit(f"No CMS provider rows found for {args.county}, {args.state}.")

        raw_defs_by_ccn: dict[str, list[dict]] = {}
        for row in providers:
            ccn = row.get("cms_certification_number_ccn", "")
            raw_defs = fetch_all(DEFICIENCY_DATASET, [("cms_certification_number_ccn", ccn)], page_size=500)
            raw_defs.sort(key=lambda item: item.get("survey_date", ""), reverse=True)
            raw_defs_by_ccn[ccn] = raw_defs

        facilities, public_defs = build_public_data(providers, raw_defs_by_ccn)
        metadata = build_metadata(providers, facilities, args.state, args.county)

        (raw_dir / "provider_info_sangamon_il.json").write_text(json.dumps(providers, ensure_ascii=True, indent=2), encoding="utf-8")
        (raw_dir / "health_deficiencies_sangamon_il.json").write_text(json.dumps(raw_defs_by_ccn, ensure_ascii=True, indent=2), encoding="utf-8")
        write_public_outputs(Path(args.out), raw_dir, metadata, facilities, public_defs)
        print(json.dumps({"status": "ok", "facilities": len(facilities), "out": args.out, "source": metadata}, indent=2))
    except Exception as error:
        if use_cached_public_data(raw_dir, Path(args.out), error):
            return
        raise


if __name__ == "__main__":
    main()
