"""
street_compare_line_dates.py
=============================
Compares the number of distinct bus trips for a specific bus line on two dates,
restricted to a defined street corridor and a specific operator.

Counts unique (ride_id, vehicle_ref) pairs per transit day.
Transit day: 04:00 on the given date through 03:59:59 the following morning.

Configure BBOX and OPERATOR_NAME at the top of this file for your street.

Usage:
    python street_compare_line_dates.py LINE_NUMBER DATE_A DATE_B

Example:
    python street_compare_line_dates.py 29 2026_04_27 2026_04_28

Data source: Open Bus Stride API (https://open-bus-stride-api.hasadna.org.il)

Requirements:
    pip install requests
"""

import re, sys, time, requests
from datetime import date, timedelta

BASE = "https://open-bus-stride-api.hasadna.org.il"

# ── Operator filter ───────────────────────────────────────────────────────────
OPERATOR_NAME = "מטרופולין"   # Operator name as it appears in GTFS agency_name

# ── Street corridor bounding box — configure for your street ─────────────────
BBOX = dict(
    lat__greater_or_equal=32.169357,
    lat__lower_or_equal=32.175686,
    lon__greater_or_equal=34.851139,
    lon__lower_or_equal=34.853193,
)

# ── DST handling ──────────────────────────────────────────────────────────────
_DST_START = date(2026, 3, 27)

def _offset_str(d):
    return "+03:00" if d >= _DST_START else "+02:00"

# ── CLI ───────────────────────────────────────────────────────────────────────
if len(sys.argv) < 4:
    print()
    print("  street_compare_line_dates.py — compare trip counts for a line on two dates")
    print()
    print("  Usage:   python street_compare_line_dates.py LINE_NUMBER DATE_A DATE_B")
    print("  Example: python street_compare_line_dates.py 29 2026_04_27 2026_04_28")
    print()
    sys.exit(1)

LINE_NUMBER = sys.argv[1]

def parse_date(s):
    if not re.match(r'^\d{4}_\d{2}_\d{2}$', s):
        print(f"\n  ERROR: '{s}' is not a valid date. Expected YYYY_MM_DD\n")
        sys.exit(1)
    return date.fromisoformat(s.replace("_", "-"))

DATE_A = parse_date(sys.argv[2])
DATE_B = parse_date(sys.argv[3])

# ── Helpers ───────────────────────────────────────────────────────────────────

def transit_window(d):
    nxt = d + timedelta(days=1)
    return (f"{d.isoformat()}T04:00:00{_offset_str(d)}",
            f"{nxt.isoformat()}T03:59:59{_offset_str(nxt)}")


def fetch_with_retry(url, params, retries=5):
    delay = 10
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, params=params, timeout=180)
            r.raise_for_status()
            return r.json()
        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError,
                requests.exceptions.HTTPError) as e:
            if attempt == retries:
                raise
            print(f"    ⚠  Retry {attempt}/{retries} in {delay}s: {e}")
            time.sleep(delay)
            delay *= 2


def is_metropoline(row):
    """Return True if this GTFS route belongs to Metropoline."""
    agency = (row.get("agency_name") or "").strip()
    return OPERATOR_NAME in agency or "metropoline" in agency.lower()


def get_line_refs(line_number, date_str):
    """Return list of siri line_refs for the given route_short_name, Metropoline only."""
    result = {}
    try:
        data = fetch_with_retry(
            f"{BASE}/gtfs_routes/list",
            {"route_short_name": line_number,
             "date_from": date_str, "date_to": date_str,
             "get_count": "false", "limit": 500}
        )
        for r in data:
            if is_metropoline(r):
                result[r["line_ref"]] = True
    except Exception:
        pass
    if not result:
        # Fallback without date filter
        try:
            data = fetch_with_retry(
                f"{BASE}/gtfs_routes/list",
                {"route_short_name": line_number,
                 "get_count": "false", "limit": 500}
            )
            for r in data:
                if is_metropoline(r):
                    result[r["line_ref"]] = True
        except Exception:
            pass
    return list(result.keys())


def count_rides_for_date(line_refs, d):
    """Count distinct (ride_id, vehicle_ref) pairs for given line_refs in the rectangle."""
    if not line_refs:
        return 0

    line_refs_set = set(line_refs)
    time_from, time_to = transit_window(d)
    ride_ids = set()
    offset   = 0

    while True:
        page = fetch_with_retry(
            f"{BASE}/siri_vehicle_locations/list",
            {**BBOX,
             "recorded_at_time_from": time_from,
             "recorded_at_time_to":   time_to,
             "get_count": "false",
             "limit": 500,
             "offset": offset}
        )
        if not page:
            break
        for r in page:
            # Filter by line_ref in Python — API param may be silently ignored
            if r.get("siri_route__line_ref") not in line_refs_set:
                continue
            rid = r.get("siri_ride__id")
            veh = r.get("siri_ride__vehicle_ref")
            if rid and veh:
                ride_ids.add((rid, veh))
        if len(page) < 500:
            break
        offset += 500
        print(f"    fetched {offset} records...", end="\r")

    return len(ride_ids)

# ── Main ──────────────────────────────────────────────────────────────────────

print()
print(f"  Comparing line {LINE_NUMBER} ({OPERATOR_NAME}) on street corridor  |  {DATE_A}  vs  {DATE_B}")
print()

# Resolve line refs
print(f"  Looking up line refs for line {LINE_NUMBER}...")
line_refs_a = get_line_refs(LINE_NUMBER, DATE_A.isoformat())
line_refs_b = get_line_refs(LINE_NUMBER, DATE_B.isoformat())
all_refs    = list(set(line_refs_a + line_refs_b))
print(f"  Found {len(all_refs)} line ref(s): {all_refs}")
print()

# Count rides per date
print(f"  Counting rides on {DATE_A}...")
count_a = count_rides_for_date(all_refs, DATE_A)
print(f"  → {count_a} rides.          ")

print(f"  Counting rides on {DATE_B}...")
count_b = count_rides_for_date(all_refs, DATE_B)
print(f"  → {count_b} rides.          ")

# ── Print table ───────────────────────────────────────────────────────────────
print()
print(f"  {'Line':<10}  {str(DATE_A):<14}  {str(DATE_B):<14}")
print(f"  {'-'*10}  {'-'*14}  {'-'*14}")
print(f"  {LINE_NUMBER:<10}  {count_a:<14}  {count_b:<14}")
print()
