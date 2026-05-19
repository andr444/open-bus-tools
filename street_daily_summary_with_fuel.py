"""
street_daily_summary.py
=======================
Fetches bus data for a defined street corridor for a single "transit day" —
defined as 04:00 on the target date through 03:59:59 the following morning —
and saves a summary CSV with one row per line, including the earliest and
latest snapshot time recorded for each line on that day.

Configure BBOX at the top of this file with your street's bounding box
(diagonal corner coordinates).

Usage:
    python street_daily_summary.py YYYY_MM_DD

Example:
    python street_daily_summary.py 2026_04_28
    → covers 2026-04-28 04:00:00 through 2026-04-29 03:59:59

Output files (saved next to this script):
    street_YYYY.MM.DD_daily_summary.csv
    street_YYYY.MM.DD_hourly_breakdown.csv
    street_YYYY.MM.DD_propulsion.csv

Summary columns : line_number, operator, unique_trips, earliest_bus, latest_bus
Breakdown columns: hour_bucket, unique_rides  (last row = TOTAL)

The last row of the summary is a SUMMARY row with totals/extremes across all lines.

Requirements:
    pip install requests
"""

import os, csv, re, sys, time, requests
from datetime import date, datetime, timezone, timedelta
from collections import defaultdict

BASE    = "https://open-bus-stride-api.hasadna.org.il"
OUT_DIR = os.path.dirname(os.path.abspath(__file__))

# ── DST handling ──────────────────────────────────────────────────────────────
_DST_START = date(2026, 3, 27)

def _offset_str(d):
    return "+03:00" if d >= _DST_START else "+02:00"

def _israel_tz(d):
    hours = 3 if d >= _DST_START else 2
    return timezone(timedelta(hours=hours))

def to_israel_time(ts, ref_date):
    """Convert an ISO timestamp string to Israel local time (DST-aware)."""
    if not ts:
        return ts
    try:
        dt = datetime.fromisoformat(str(ts))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        utc_date = dt.astimezone(timezone.utc).date()
        local_dt = dt.astimezone(_israel_tz(utc_date))
        return local_dt.strftime(f"%Y-%m-%dT%H:%M:%S{_offset_str(utc_date)}")
    except Exception:
        return ts

def fmt_datetime(ts):
    """Format ISO timestamp as 'YYYY-MM-DD HH:MM:SS' for output."""
    try:
        return ts[:10] + " " + ts[11:19]
    except Exception:
        return ts

# ── Street corridor bounding box ──────────────────────────────────────────────
# Set these to the diagonal corner coordinates of your street segment.
# lat_min / lat_max : south / north bounds
# lon_min / lon_max : west / east bounds
BBOX = dict(
    lat__greater_or_equal=0.0,   # ← replace with your southern latitude
    lat__lower_or_equal=0.0,     # ← replace with your northern latitude
    lon__greater_or_equal=0.0,   # ← replace with your western longitude
    lon__lower_or_equal=0.0,     # ← replace with your eastern longitude
)

# ── CLI ───────────────────────────────────────────────────────────────────────
if len(sys.argv) < 2:
    print()
    print("  street_daily_summary.py — street corridor daily summary")
    print()
    print("  Usage:   python street_daily_summary.py YYYY_MM_DD")
    print("  Example: python street_daily_summary.py 2026_04_28")
    print()
    print("  Transit day runs from 04:00 on the given date")
    print("  through 03:59:59 the following morning.")
    print()
    sys.exit(1)

TARGET_DATE = sys.argv[1]

if not re.match(r'^\d{4}_\d{2}_\d{2}$', TARGET_DATE):
    print(f"\n  ERROR: '{TARGET_DATE}' is not a valid date. Expected YYYY_MM_DD\n")
    sys.exit(1)

_d      = date.fromisoformat(TARGET_DATE.replace("_", "-"))
_d_next = _d + timedelta(days=1)

# Each endpoint uses the offset for its own date
TIME_FROM = f"{_d.isoformat()}T04:00:00{_offset_str(_d)}"
TIME_TO   = f"{_d_next.isoformat()}T03:59:59{_offset_str(_d_next)}"
DATE_STR  = _d.isoformat()
FILE_DATE = TARGET_DATE.replace("_", ".")

OUT_PATH        = os.path.join(OUT_DIR, f"street_{FILE_DATE}_daily_summary.csv")
BREAKDOWN_PATH  = os.path.join(OUT_DIR, f"street_{FILE_DATE}_hourly_breakdown.csv")
PROPULSION_PATH = os.path.join(OUT_DIR, f"street_{FILE_DATE}_propulsion.csv")

# ── MOT bus fleet data (propulsion lookup) ────────────────────────────────────
MOT_CSV = os.path.join(OUT_DIR, "2026.05.10 - buses_info_from_MOT.csv")

def load_propulsion_lookup():
    """Return {str(bus_license_id): PropulsionType_nm} from MOT fleet CSV."""
    lookup = {}
    if not os.path.exists(MOT_CSV):
        print(f"  ⚠  MOT fleet CSV not found ({os.path.basename(MOT_CSV)}) — propulsion data unavailable.")
        return lookup
    with open(MOT_CSV, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            lid = str(row.get("bus_license_id", "")).strip()
            pt  = (row.get("PropulsionType_nm") or "Unknown").strip()
            if lid:
                lookup[lid] = pt
    return lookup

BUCKET_HOURS = list(range(4, 24)) + list(range(0, 4))

def bucket_label(h):
    return f"{h:02d}:00-{(h+1)%24:02d}:00"

OUTPUT_FIELDS = [
    "line_number",
    "operator",
    "unique_trips",
    "earliest_bus",
    "latest_bus",
]

# ── Existing-file guard ───────────────────────────────────────────────────────
_existing = [p for p in [OUT_PATH, BREAKDOWN_PATH, PROPULSION_PATH] if os.path.exists(p)]
if _existing:
    print()
    print(f"  ⚠  Output files already exist and will be overwritten:")
    for p in _existing:
        print(f"       {os.path.basename(p)}  ({os.path.getsize(p)/1024:.1f} KB)")
    print()
    if input("  Continue and overwrite? [y/N]: ").strip().lower() != "y":
        print("  Aborted.")
        sys.exit(0)
    print()

# ── Fetch with retry ──────────────────────────────────────────────────────────
def fetch_page(offset, retries=5):
    delay = 10
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(
                f"{BASE}/siri_vehicle_locations/list",
                params={**BBOX,
                        "recorded_at_time_from": TIME_FROM,
                        "recorded_at_time_to":   TIME_TO,
                        "get_count": "false",
                        "limit": 500,
                        "offset": offset},
                timeout=180,
            )
            resp.raise_for_status()
            return resp.json()
        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError,
                requests.exceptions.HTTPError) as e:
            if attempt == retries:
                raise
            print(f"\n    ⚠  Error (attempt {attempt}/{retries}), retrying in {delay}s: {e}")
            time.sleep(delay)
            delay *= 2


def fetch_gtfs_names(line_refs):
    if not line_refs:
        return {}
    result = {}
    try:
        resp = requests.get(
            f"{BASE}/gtfs_routes/list",
            params={"line_refs": ",".join(str(r) for r in line_refs),
                    "date_from": DATE_STR, "date_to": DATE_STR,
                    "get_count": "false", "limit": 500},
            timeout=60,
        )
        for r in resp.json():
            if r["line_ref"] not in result:
                result[r["line_ref"]] = r
    except Exception:
        pass

    missing = [lr for lr in line_refs if lr not in result]
    if missing:
        try:
            resp2 = requests.get(
                f"{BASE}/gtfs_routes/list",
                params={"line_refs": ",".join(str(r) for r in missing),
                        "get_count": "false", "limit": 500},
                timeout=60,
            )
            for r in resp2.json():
                if r["line_ref"] not in result:
                    result[r["line_ref"]] = r
        except Exception:
            pass
    return result


def parse_route_endpoints(route_long_name):
    if not route_long_name or "<->" not in route_long_name:
        return route_long_name or "", ""
    parts        = route_long_name.split("<->")
    route_from   = parts[0].strip()
    route_to_raw = parts[1].strip()
    route_to     = re.sub(r'-\d+#\d*$', '', route_to_raw).strip()
    return route_from, route_to


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print(f"  street_daily_summary.py — {DATE_STR}")
    print("=" * 60)
    print(f"  Transit day: {TIME_FROM}  →  {TIME_TO}")
    print()

    # ── Fetch all snapshots ───────────────────────────────────────────────────
    print("[1/3] Fetching SIRI vehicle locations...")
    records, offset = [], 0
    while True:
        page = fetch_page(offset)
        if not page:
            break
        records.extend(page)
        print(f"  fetched {len(records)}...", end="\r")
        if len(page) < 500:
            break
        offset += 500
    print(f"  → {len(records)} total snapshots.        ")

    if not records:
        print("No records found. Exiting.")
        return

    # ── GTFS enrichment ───────────────────────────────────────────────────────
    print("[2/3] Fetching GTFS route names...")
    line_refs = list({r["siri_route__line_ref"] for r in records
                      if r.get("siri_route__line_ref")})
    gtfs = fetch_gtfs_names(line_refs)
    print(f"  → Matched {len(gtfs)} of {len(line_refs)} GTFS routes.")

    # ── Load MOT propulsion lookup ────────────────────────────────────────────
    propulsion_lookup = load_propulsion_lookup()
    print(f"  → Loaded {len(propulsion_lookup)} vehicles from MOT fleet data.")

    # ── Aggregate by line_number + hourly buckets ────────────────────────────
    print("[3/3] Building summary, hourly breakdown, and propulsion breakdown...")

    OPERATOR_NAMES = {
        "מטרופולין": "Metropoline",
        "תנופה":     "Tnufa",
    }

    def translate_operator(name):
        return OPERATOR_NAMES.get((name or "").strip(), name)

    def resolve_line(lr):
        g = gtfs.get(lr, {})
        return g.get("route_short_name") or str(lr)

    by_line      = {}
    bucket_rides = defaultdict(set)   # hour -> set of ride_ids
    all_ride_ids = set()
    ride_to_veh  = {}                 # ride_id -> vehicle_ref (first seen)

    for r in records:
        lr          = r.get("siri_route__line_ref")
        line_number = resolve_line(lr)
        g           = gtfs.get(lr, {})
        operator    = translate_operator(g.get("agency_name") or str(r.get("siri_route__operator_ref", "")))
        ride_id     = r.get("siri_ride__id")
        veh_ref     = str(r.get("siri_ride__vehicle_ref") or "").strip()
        rec_time    = to_israel_time(r.get("recorded_at_time", ""), _d)

        # ── Summary accumulation ──
        if line_number not in by_line:
            by_line[line_number] = {
                "operator":    operator,
                "rides":       set(),
                "earliest_ts": rec_time,
                "latest_ts":   rec_time,
            }
        entry = by_line[line_number]
        if ride_id:
            entry["rides"].add(ride_id)
            all_ride_ids.add(ride_id)
            if ride_id not in ride_to_veh and veh_ref:
                ride_to_veh[ride_id] = veh_ref
        if rec_time and (not entry["earliest_ts"] or rec_time < entry["earliest_ts"]):
            entry["earliest_ts"] = rec_time
        if rec_time and (not entry["latest_ts"] or rec_time > entry["latest_ts"]):
            entry["latest_ts"] = rec_time

        # ── Hourly bucket accumulation ──
        if ride_id and rec_time:
            try:
                h = int(rec_time[11:13])
                bucket_rides[h].add(ride_id)
            except Exception:
                pass

    # ── Build and write summary CSV ───────────────────────────────────────────
    rows = sorted(
        [{"line_number":  ln,
          "operator":     v["operator"],
          "unique_trips": len(v["rides"]),
          "earliest_bus": fmt_datetime(v["earliest_ts"]),
          "latest_bus":   fmt_datetime(v["latest_ts"])}
         for ln, v in by_line.items()],
        key=lambda x: -x["unique_trips"],
    )

    all_earliest = [r["earliest_bus"] for r in rows if r["earliest_bus"]]
    all_latest   = [r["latest_bus"]   for r in rows if r["latest_bus"]]
    rows.append({
        "line_number":  "SUMMARY",
        "operator":     "",
        "unique_trips": len(all_ride_ids),   # distinct ride IDs, not sum of per-line counts
        "earliest_bus": min(all_earliest) if all_earliest else "",
        "latest_bus":   max(all_latest)   if all_latest   else "",
    })

    with open(OUT_PATH, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=OUTPUT_FIELDS)
        w.writeheader()
        w.writerows(rows)
    print(f"  Saved {len(rows)} rows → {os.path.basename(OUT_PATH)}")

    # ── Build and write hourly breakdown CSV ──────────────────────────────────
    breakdown_rows = [{"hour_bucket": bucket_label(h), "unique_rides": len(bucket_rides[h])}
                      for h in BUCKET_HOURS]
    breakdown_rows.append({"hour_bucket": "TOTAL", "unique_rides": len(all_ride_ids)})

    with open(BREAKDOWN_PATH, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["hour_bucket", "unique_rides"])
        w.writeheader()
        w.writerows(breakdown_rows)
    print(f"  Saved {len(breakdown_rows)} rows → {os.path.basename(BREAKDOWN_PATH)}")

    # ── Propulsion breakdown ──────────────────────────────────────────────────
    PROPULSION_NAMES = {
        "דיזל":          "Diesel",
        "חשמל":          "Electric",
        "חשמלי":         "Electric",
        "גז טבעי דחוס":  "Compressed Natural Gas",
    }

    def translate_propulsion(pt):
        return PROPULSION_NAMES.get(pt.strip(), pt)

    propulsion_counts = defaultdict(set)   # propulsion_type -> set of ride_ids
    for ride_id in all_ride_ids:
        veh = ride_to_veh.get(ride_id, "")
        pt  = translate_propulsion(propulsion_lookup.get(veh, "Unknown")) if veh else "Unknown"
        propulsion_counts[pt].add(ride_id)

    total_matched = sum(len(v) for k, v in propulsion_counts.items() if k != "Unknown")
    total_rides   = len(all_ride_ids)

    prop_rows = sorted(
        [{"propulsion_type": pt,
          "unique_rides":    len(rides),
          "percentage":      f"{100 * len(rides) / total_rides:.1f}%" if total_rides else "0%"}
         for pt, rides in propulsion_counts.items()],
        key=lambda x: -x["unique_rides"],
    )

    with open(PROPULSION_PATH, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["propulsion_type", "unique_rides", "percentage"])
        w.writeheader()
        w.writerows(prop_rows)
    print(f"  Saved {len(prop_rows)} rows → {os.path.basename(PROPULSION_PATH)}")
    print(f"  (matched {total_matched} of {total_rides} rides to MOT fleet data)")

    # ── Print to terminal ─────────────────────────────────────────────────────
    summary = rows[-1]
    data_rows = rows[:-1]
    print()
    print(f"  ── DAILY SUMMARY ────────────────────────────────")
    print(f"  {'Line':<10}  {'Operator':<25}  {'Trips':>6}  {'Earliest':<20}  {'Latest':<20}")
    print(f"  {'-'*10}  {'-'*25}  {'-'*6}  {'-'*20}  {'-'*20}")
    for r in data_rows:
        print(f"  {r['line_number']:<10}  {r['operator']:<25}  {r['unique_trips']:>6}  {r['earliest_bus']:<20}  {r['latest_bus']:<20}")
    print(f"  {'-'*10}  {'-'*25}  {'-'*6}  {'-'*20}  {'-'*20}")
    print(f"  {'SUMMARY':<10}  {'':25}  {summary['unique_trips']:>6}  {summary['earliest_bus']:<20}  {summary['latest_bus']:<20}")
    print(f"  ─────────────────────────────────────────────────")
    print()
    print(f"  ── HOURLY BREAKDOWN ─────────────────────────────")
    print(f"  {'Hour bucket':<16}  {'Rides':>6}")
    print(f"  {'-'*16}  {'-'*6}")
    for r in breakdown_rows[:-1]:
        bar = "█" * r["unique_rides"]
        print(f"  {r['hour_bucket']:<16}  {r['unique_rides']:>6}  {bar}")
    print(f"  {'-'*16}  {'-'*6}")
    print(f"  {'TOTAL':<16}  {breakdown_rows[-1]['unique_rides']:>6}")
    print()
    print(f"  ── PROPULSION BREAKDOWN ─────────────────────────")
    print(f"  {'Propulsion type':<25}  {'Rides':>6}  {'%':>7}")
    print(f"  {'-'*25}  {'-'*6}  {'-'*7}")
    for r in prop_rows:
        print(f"  {r['propulsion_type']:<25}  {r['unique_rides']:>6}  {r['percentage']:>7}")
    print(f"  ─────────────────────────────────────────────────")
    print(f"\nDone!")


if __name__ == "__main__":
    main()
