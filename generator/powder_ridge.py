"""Synthetic maintenance data for Powder Ridge, a fictional ski resort (docs/model.md, sections 2, 3, 11).

The generator first builds clean, internally consistent data (every work order has its asset ID, failure
mode, technician and labor; every part is linked), then plants the gaps listed in section 11 and records
each one in _planted.json. The tool never reads _planted.json; tests use it as the answer key.

Everything random comes from one random.Random(seed). Without --seed a seed is drawn and recorded in
_planted.json, so any dataset can be regenerated exactly.
"""

from __future__ import annotations

import csv
import json
import random
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

FAILURE_MODES_TOML = Path(__file__).resolve().parent.parent / "mro_completeness" / "failure_modes.toml"

PERIOD_START = datetime(2023, 11, 1)
PERIOD_END = datetime(2026, 10, 31, 23, 59)
SENSOR_WINDOW_HOURS = 72  # matches tasks.toml; used to plant abnormal readings before failures
READING_INTERVAL_HOURS = 12

# --- Assets ---------------------------------------------------------------------------------

CHAIRLIFT_NAMES = [
    "Base Camp Quad", "Summit Express", "Fox Run Triple", "Bluebird Six", "Ridgeline Double",
    "Glacier Quad",
]
CHAIRLIFT_LOCATIONS = ["Base area", "Summit", "Fox Run", "Bluebird Bowl", "Ridgeline", "Glacier"]
SNOW_GUN_TRAILS = ["Lower Ridgeline", "Fox Run", "Easy Street", "Bluebird", "Timberline"]
TECHNICIANS = [
    "A. Moreau", "J. Lindqvist", "K. Tanaka", "R. Okafor", "S. Novak", "M. Haddad", "T. Brennan",
    "L. Ferreira",
]

# --- Operating seasons (when failures happen and sensors report) ----------------------------


def _windows(pairs: list[tuple[tuple[int, int, int], tuple[int, int, int]]]) -> list[tuple[datetime, datetime]]:
    return [(datetime(*start), datetime(*end)) for start, end in pairs]


OPERATING_SEASONS = {
    # Chairlifts run in winter and for summer sightseeing and biking.
    "chairlift": _windows([
        ((2023, 12, 1), (2024, 4, 15)), ((2024, 6, 15), (2024, 9, 30)),
        ((2024, 12, 1), (2025, 4, 15)), ((2025, 6, 15), (2025, 9, 30)),
        ((2025, 12, 1), (2026, 4, 15)), ((2026, 6, 15), (2026, 9, 30)),
    ]),
    "snowcat": _windows([
        ((2023, 11, 15), (2024, 4, 30)), ((2024, 11, 15), (2025, 4, 30)),
        ((2025, 11, 15), (2026, 4, 30)),
    ]),
    "snow_gun": _windows([
        ((2023, 11, 1), (2024, 3, 15)), ((2024, 11, 1), (2025, 3, 15)),
        ((2025, 11, 1), (2026, 3, 15)),
    ]),
}
PREVENTIVE_SEASONS = _windows([
    ((2024, 5, 1), (2024, 10, 31)), ((2025, 5, 1), (2025, 10, 31)), ((2026, 5, 1), (2026, 10, 31)),
])

# --- Failure modes ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FailureProfile:
    asset_type: str
    base_count: int | None  # corrective work orders over the whole period; None = rare (1 to 3)
    repair_hours: tuple[float, float]
    symptoms: list[str]  # each contains a keyword for this mode from failure_modes.toml
    parts: list[tuple[str, str]]  # (part_number, description)
    abnormal_metrics: list[tuple[str, str]] = field(default_factory=list)  # (metric, "high" | "low")


# The base counts are invented for the demo, not measured from real equipment.
FAILURE_PROFILES: dict[str, FailureProfile] = {
    "brake_fault": FailureProfile(
        "chairlift", 9, (2, 10),
        ["Service brake slow to engage on daily stop test",
         "Rollback of about 1 m on restart after e-stop",
         "Stopping distance over limit on morning check",
         "Brake fault alarm on drive panel, lift stopped 20 min"],
        [("LFT-1101", "Brake pad set"), ("LFT-1102", "Brake caliper seal kit")],
        [("motor_current_a", "high")],
    ),
    "gearbox_wear": FailureProfile(
        "chairlift", 7, (8, 72),
        ["Gearbox whining under load",
         "Oil sample from gearbox shows metal particles",
         "Grinding gear noise at full speed"],
        [("LFT-1201", "Gearbox oil 20 L"), ("LFT-1202", "Gearbox output shaft seal")],
        [("gearbox_temp_c", "high"), ("vibration_mm_s", "high")],
    ),
    "bullwheel_bearing": FailureProfile(
        "chairlift", 7, (12, 96),
        ["Knocking from bullwheel at top terminal",
         "Bullwheel bearing running hot",
         "Low rumble at bullwheel, bearing suspected"],
        [("LFT-1301", "Bullwheel bearing"), ("LFT-1302", "Bearing grease 5 kg")],
        [("vibration_mm_s", "high")],
    ),
    "drive_motor_fault": FailureProfile(
        "chairlift", 7, (3, 24),
        ["Drive trip on overcurrent during morning start",
         "Main motor running hot, VFD fault code",
         "Motor will not come up to speed"],
        [("LFT-1401", "Main contactor"), ("LFT-1402", "Drive cooling fan")],
        [("motor_current_a", "high")],
    ),
    "haul_rope_wear": FailureProfile(
        "chairlift", None, (24, 120),
        ["Broken wire found on haul rope during inspection",
         "Haul rope diameter reduced near splice"],
        [("LFT-1501", "Haul rope splice kit")],
        [("vibration_mm_s", "high")],
    ),
    "hydraulic_leak": FailureProfile(
        "snowcat", 14, (2, 12),
        ["Hydraulic oil leaking from blade cylinder",
         "Leak at tiller hose fitting, oil on snow",
         "Hydraulic pressure dropping, reservoir low"],
        [("CAT-2101", "Hydraulic hose assembly"), ("CAT-2102", "Hydraulic oil 20 L"),
         ("CAT-2103", "O-ring kit")],
    ),
    "engine_overheat": FailureProfile(
        "snowcat", 8, (2, 10),
        ["Engine temp warning on long climb, coolant low",
         "Overheating on long grooming shifts",
         "Radiator packed with snow, overheat alarm"],
        [("CAT-2201", "Coolant 20 L"), ("CAT-2202", "Thermostat"), ("CAT-2203", "Radiator hose")],
    ),
    "track_damage": FailureProfile(
        "snowcat", None, (6, 48),
        ["Bent grouser bars on left track",
         "Track belt cut on rocks near summit",
         "Missing cleat on right track"],
        [("CAT-2301", "Grouser bar"), ("CAT-2302", "Track belt section")],
    ),
    "nozzle_clog": FailureProfile(
        "snow_gun", 30, (0.5, 3),
        ["Nozzles clogged, poor spray pattern",
         "Several nozzles plugged with sediment",
         "Uneven spray pattern, wet snow"],
        [("SNG-3101", "Nozzle set"), ("SNG-3102", "Inline water filter")],
        [("water_pressure_bar", "high"), ("air_flow_m3_min", "low")],
    ),
    "valve_freeze": FailureProfile(
        "snow_gun", 20, (1, 6),
        ["Water valve frozen shut overnight",
         "Valve will not open, iced up",
         "Drain valve froze, gun will not start"],
        [("SNG-3201", "Water valve assembly"), ("SNG-3202", "Heat trace cable")],
        [("water_pressure_bar", "low"), ("air_flow_m3_min", "low")],
    ),
    "hose_burst": FailureProfile(
        "snow_gun", 11, (1, 5),
        ["Supply hose burst at hydrant",
         "Hose split at coupling, water spraying",
         "Burst hose at hydrant connection"],
        [("SNG-3301", "Supply hose 1.5 in, 25 m"), ("SNG-3302", "Hose coupling")],
        [("water_pressure_bar", "low")],
    ),
}

PREVENTIVE_WORK = {
    "chairlift": (["Scheduled annual inspection", "Routine lubrication of sheaves",
                   "Regulatory load test"],
                  [("LFT-1001", "Grease cartridge"), ("LFT-1002", "Sheave liner")]),
    "snowcat": (["Annual 500 h service", "End-of-season inspection", "Pre-season service"],
                [("CAT-2001", "Engine oil filter"), ("CAT-2002", "Fuel filter")]),
    "snow_gun": (["Pre-season check and pressure test", "End-of-season drain and store"],
                 [("SNG-3001", "O-ring set")]),
}
PREVENTIVE_BASE_COUNT = 80

# --- Planted gap rates (section 11) ---------------------------------------------------------

FREE_TEXT_ASSET_REF_SHARE = 0.30  # of all work orders
MISSING_FAILURE_MODE_SHARE = 0.20  # of corrective work orders
MISSING_LABOR_OR_TECHNICIAN_SHARE = 0.08  # of corrective work orders
UNLINKED_PARTS_ISSUE_SHARE = 0.12  # of parts issues
BARE_NUMBER_REFS = 3  # free-text refs that are just a number, so several assets match
NO_MATCH_REFS = ["see notes", "unknown", "same as last time"]  # free text that names no asset
RECENT_CORRECTIVE_EVENTS = 2  # not a gap: repairs whose follow-up window is still open
RECENT_WINDOW = (datetime(2026, 8, 10), datetime(2026, 9, 20))
COMPLETED_BEFORE_REPORTED = 2  # completed_at is the wrong one of the two
REPORTED_AFTER_COMPLETED = 2  # reported_at is the wrong one (say, logged with the wrong date afterwards)
DUPLICATED_WORK_ORDERS = 1
CARELESS_TECHNICIANS = 2  # this many technicians cause most of the missing labor or technician entries
CARELESS_SHARE = 0.75
IMPLAUSIBLE_LABOR = 2  # one 0, one typed without its decimal point and far too large
MISSING_WORK_TYPE = 2
UNKNOWN_WORK_ORDER_PARTS = 2  # parts booked to a mistyped work order number
SENSOR_ERROR_CODE = "-999"
SENSOR_ERROR_READINGS = 6  # 3 days
STUCK_READINGS = 20  # 10 days


# --- Internal working records ---------------------------------------------------------------


@dataclass
class GenAsset:
    asset_id: str
    number: int
    asset_name: str
    asset_type: str
    location: str
    installed_on: date
    ref_variants: list[str]


@dataclass
class GenWorkOrder:
    work_order_id: str
    asset: GenAsset
    work_type: str
    reported_at: datetime
    completed_at: datetime
    symptom_text: str
    failure_mode: str | None
    technician: str
    labor_hours: float
    # What gets written; gaps change these, the fields above keep the truth.
    written: dict[str, str] = field(default_factory=dict)


@dataclass
class GenPartsIssue:
    issue_id: str
    work_order: GenWorkOrder
    part_number: str
    part_description: str
    quantity: int
    issued_at: datetime
    linked: bool = True


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="minutes")


def _random_moment(rng: random.Random, start: datetime, end: datetime) -> datetime:
    minutes = int((end - start).total_seconds() // 60)
    moment = start + timedelta(minutes=rng.randrange(minutes))
    return moment.replace(minute=(moment.minute // 5) * 5)


def _load_domain() -> dict:
    with FAILURE_MODES_TOML.open("rb") as handle:
        return tomllib.load(handle)["asset_types"]


def _build_assets(rng: random.Random) -> list[GenAsset]:
    assets: list[GenAsset] = []

    def installed() -> date:
        return date(rng.randint(1998, 2022), rng.randint(1, 12), rng.randint(1, 28))

    for n in range(1, 7):
        name = f"Chair {n} - {CHAIRLIFT_NAMES[n - 1]}"
        variants = [f"Lift {n}", f"chair {n}", CHAIRLIFT_NAMES[n - 1], f"CL{n}", f"cl {n:02d}"]
        assets.append(GenAsset(f"CL-{n:02d}", n, name, "chairlift", CHAIRLIFT_LOCATIONS[n - 1],
                               installed(), rng.sample(variants, 2)))
    for n in range(1, 9):
        variants = [f"Cat {n}", f"cat #{n}", f"SC{n}", f"Snowcat {n}", f"groomer {n}"]
        assets.append(GenAsset(f"SC-{n:02d}", n, f"Snowcat {n}", "snowcat", "Maintenance shop",
                               installed(), rng.sample(variants, 2)))
    for n in range(1, 27):
        trail = SNOW_GUN_TRAILS[(n - 1) * len(SNOW_GUN_TRAILS) // 26]
        variants = [f"gun {n}", f"SG{n}", f"Gun #{n}", f"snow gun {n}"]
        assets.append(GenAsset(f"SG-{n:02d}", n, f"Snow gun {n}", "snow_gun", trail,
                               installed(), rng.sample(variants, 2)))
    return assets


def _jittered(rng: random.Random, base: int) -> int:
    return max(1, round(base * rng.uniform(0.8, 1.2)))


def _build_work_orders(rng: random.Random, assets: list[GenAsset]) -> list[GenWorkOrder]:
    by_type: dict[str, list[GenAsset]] = {}
    for asset in assets:
        by_type.setdefault(asset.asset_type, []).append(asset)

    drafts: list[GenWorkOrder] = []
    margin = timedelta(hours=SENSOR_WINDOW_HOURS + 24)  # whole sensor window inside the season
    for mode, profile in FAILURE_PROFILES.items():
        count = rng.randint(1, 3) if profile.base_count is None else _jittered(rng, profile.base_count)
        seasons = OPERATING_SEASONS[profile.asset_type]
        for _ in range(count):
            start, end = rng.choice(seasons)
            reported = _random_moment(rng, start + margin, end - timedelta(days=1))
            if profile.asset_type == "chairlift":  # lifts fail while running, in the daytime
                reported = reported.replace(hour=rng.randint(8, 16))
            hours = rng.uniform(*profile.repair_hours)
            crew = rng.choice([1, 1, 2])
            drafts.append(GenWorkOrder(
                work_order_id="",
                asset=rng.choice(by_type[profile.asset_type]),
                work_type="corrective",
                reported_at=reported,
                completed_at=reported + timedelta(minutes=round(hours * 60 / 5) * 5),
                symptom_text=rng.choice(profile.symptoms),
                failure_mode=mode,
                technician=rng.choice(TECHNICIANS),
                labor_hours=round(min(hours, 16) * crew * rng.uniform(0.6, 1.0), 1),
            ))

    # A few lift repairs late in the last summer, so some repairs are too recent to judge whether
    # they held (section 6, "not yet observable") whatever the draw.
    late_summer = [w for w in drafts if w.asset.asset_type == "chairlift"
                   and FAILURE_PROFILES[w.failure_mode].base_count is not None]  # type: ignore[index]
    for work_order in rng.sample(late_summer, RECENT_CORRECTIVE_EVENTS):
        repair = work_order.completed_at - work_order.reported_at
        work_order.reported_at = _random_moment(rng, *RECENT_WINDOW).replace(hour=rng.randint(8, 16))
        work_order.completed_at = work_order.reported_at + repair

    for _ in range(_jittered(rng, PREVENTIVE_BASE_COUNT)):
        asset = rng.choice(assets)
        texts, _parts = PREVENTIVE_WORK[asset.asset_type]
        start, end = rng.choice(PREVENTIVE_SEASONS)
        reported = _random_moment(rng, start, end - timedelta(days=1)).replace(hour=rng.randint(7, 10))
        hours = rng.uniform(2, 8)
        drafts.append(GenWorkOrder(
            work_order_id="",
            asset=asset,
            work_type="preventive",
            reported_at=reported,
            completed_at=reported + timedelta(minutes=round(hours * 60 / 5) * 5),
            symptom_text=rng.choice(texts),
            failure_mode=None,
            technician=rng.choice(TECHNICIANS),
            labor_hours=round(hours * rng.uniform(0.8, 1.0), 1),
        ))

    _separate_lookalikes(drafts)
    drafts.sort(key=lambda w: (w.reported_at, w.asset.asset_id))
    for index, work_order in enumerate(drafts):
        # Every third number is followed by an unused one, like cancelled jobs in a real system. The
        # planted double entry takes one of these, so it sits next to the job it repeats.
        work_order.work_order_id = f"WO-{10001 + index + index // 3}"
        work_order.written = {
            "work_order_id": work_order.work_order_id,
            "asset_ref": work_order.asset.asset_id,
            "work_type": work_order.work_type,
            "reported_at": _iso(work_order.reported_at),
            "completed_at": _iso(work_order.completed_at),
            "symptom_text": work_order.symptom_text,
            "failure_mode": work_order.failure_mode or "",
            "technician": work_order.technician,
            "labor_hours": f"{work_order.labor_hours:.1f}",
        }
    return drafts


def _separate_lookalikes(work_orders: list[GenWorkOrder]) -> None:
    """Move jobs apart when chance puts the same symptom on the same asset within a few hours, so the
    only possible double entry in the data is the planted one."""
    placed: dict[tuple[str, str], list[datetime]] = {}
    for work_order in work_orders:
        taken = placed.setdefault((work_order.asset.asset_id, work_order.symptom_text), [])
        while any(abs(work_order.reported_at - other) < timedelta(hours=6) for other in taken):
            work_order.reported_at -= timedelta(days=1)
            work_order.completed_at -= timedelta(days=1)
        taken.append(work_order.reported_at)


def _plant_sensor_faults(rng: random.Random, rows: list[list[str]]) -> list[dict]:
    """One sensor writes an error code for a few days, and one on another asset gets stuck."""
    series: dict[tuple[str, str], list[list[str]]] = {}
    for row in rows:
        series.setdefault((row[0], row[2]), []).append(row)

    def pick_run(keys: list[tuple[str, str]], length: int) -> tuple[list[list[str]], int]:
        while True:  # until the run lies inside one season
            readings = series[rng.choice(keys)]
            start = rng.randrange(len(readings) - length)
            first, last = (datetime.fromisoformat(readings[i][1]) for i in (start, start + length - 1))
            if last - first == timedelta(hours=READING_INTERVAL_HOURS * (length - 1)):
                return readings, start

    readings, start = pick_run(sorted(series), SENSOR_ERROR_READINGS)
    for row in readings[start:start + SENSOR_ERROR_READINGS]:
        row[3] = SENSOR_ERROR_CODE
    planted = [{"kind": "sensor_error_value", "source": "sensor_readings", "record_id": readings[start][0],
                "metric": readings[start][2], "readings": SENSOR_ERROR_READINGS}]

    others = [key for key in sorted(series) if key[0] != readings[start][0]]
    readings, start = pick_run(others, STUCK_READINGS)
    end = start + STUCK_READINGS
    for row in readings[start:end]:
        row[3] = readings[start][3]
    # A neighbouring reading may happen to have the same value; it belongs to the same run.
    while start > 0 and readings[start - 1][3] == readings[start][3]:
        start -= 1
    while end < len(readings) and readings[end][3] == readings[start][3]:
        end += 1
    planted.append({"kind": "stuck_sensor", "source": "sensor_readings", "record_id": readings[start][0],
                    "metric": readings[start][2], "readings": end - start})
    return planted


def _build_parts_issues(rng: random.Random, work_orders: list[GenWorkOrder]) -> list[GenPartsIssue]:
    issues: list[GenPartsIssue] = []
    for work_order in work_orders:
        if work_order.work_type == "corrective":
            if rng.random() > 0.85:
                continue
            catalog = FAILURE_PROFILES[work_order.failure_mode].parts  # type: ignore[index]
            picks = rng.sample(catalog, rng.randint(1, len(catalog)))
        else:
            if rng.random() > 0.5:
                continue
            picks = [rng.choice(PREVENTIVE_WORK[work_order.asset.asset_type][1])]
        repair = work_order.completed_at - work_order.reported_at
        latest = min(repair, timedelta(hours=20))
        for part_number, description in picks:
            offset = timedelta(minutes=rng.randint(15, max(16, int(latest.total_seconds() // 60))))
            issues.append(GenPartsIssue("", work_order, part_number, description,
                                        rng.choice([1, 1, 1, 2, 4]), work_order.reported_at + offset))
    issues.sort(key=lambda p: (p.issued_at, p.part_number))
    for index, issue in enumerate(issues):
        issue.issue_id = f"PI-{50001 + index}"
    return issues


def _build_sensor_rows(
    rng: random.Random, assets: list[GenAsset], work_orders: list[GenWorkOrder], domain: dict
) -> list[list[str]]:
    """Readings every READING_INTERVAL_HOURS while each asset type operates.

    Asset types with no sensor_normal_ranges in failure_modes.toml (snowcats) get no rows at all. Before
    most corrective failures the matching metrics drift out of the normal range over the sensor window.
    """
    rows: list[list[str]] = []
    window = timedelta(hours=SENSOR_WINDOW_HOURS)
    for asset in assets:
        ranges: dict[str, list[float]] = domain[asset.asset_type].get("sensor_normal_ranges", {})
        if not ranges:
            continue
        # (metric, start, end, target value at end) for failures whose readings drift
        drifts: list[tuple[str, datetime, datetime, float]] = []
        for work_order in work_orders:
            if work_order.asset is not asset or work_order.work_type != "corrective":
                continue
            if rng.random() > 0.75:
                continue  # not every failure shows up in the readings beforehand
            for metric, direction in FAILURE_PROFILES[work_order.failure_mode].abnormal_metrics:  # type: ignore[index]
                low, high = ranges[metric]
                span = high - low
                target = high + 0.2 * span if direction == "high" else low - 0.35 * span
                drifts.append((metric, work_order.reported_at - window, work_order.reported_at, target))

        baselines = {m: (lo + hi) / 2 + rng.uniform(-0.1, 0.1) * (hi - lo) for m, (lo, hi) in ranges.items()}
        for season_start, season_end in OPERATING_SEASONS[asset.asset_type]:
            moment = season_start
            while moment <= season_end:
                for metric, (low, high) in ranges.items():
                    value = baselines[metric] + rng.gauss(0, 0.05 * (high - low))
                    for drift_metric, start, end, target in drifts:
                        if drift_metric == metric and start <= moment <= end:
                            progress = (moment - start) / (end - start)
                            value += (target - baselines[metric]) * progress
                    rows.append([asset.asset_id, _iso(moment), metric, f"{value:.1f}"])
                moment += timedelta(hours=READING_INTERVAL_HOURS)
    return rows


def generate(out_folder: Path | str, seed: int | None = None) -> dict:
    """Write the four CSVs and _planted.json to out_folder. Returns the planted-gap record."""
    if seed is None:
        seed = random.SystemRandom().randrange(2**32)
    rng = random.Random(seed)
    domain = _load_domain()
    out = Path(out_folder)
    out.mkdir(parents=True, exist_ok=True)

    assets = _build_assets(rng)
    work_orders = _build_work_orders(rng, assets)
    issues = _build_parts_issues(rng, work_orders)
    sensor_rows = _build_sensor_rows(rng, assets, work_orders, domain)
    corrective = [w for w in work_orders if w.work_type == "corrective"]

    planted: dict = {
        "seed": seed,
        "organization": "Powder Ridge",
        "period": {"start": _iso(PERIOD_START), "end": _iso(PERIOD_END)},
        "counts": {},
        "free_text_asset_ref": [],
        "missing_failure_mode": [],
        "missing_labor_or_technician": [],
        "unlinked_parts_issue": [],
        "missing_source": [],
        "rare_failure_modes": [],
        "anomalies": [],
        # Not a gap: corrective work orders placed late on purpose so their follow-up window is
        # still open at the end of the data (they should count as not yet observable).
        "recent_corrective_events": [
            w.work_order_id for w in corrective if w.reported_at >= RECENT_WINDOW[0]
        ],
    }

    # Anomalies first, on work orders that get no other gap, so each anomaly is clean to check.
    anomaly_pool = rng.sample(corrective, COMPLETED_BEFORE_REPORTED + DUPLICATED_WORK_ORDERS + 2)
    anomaly_ids = {w.work_order_id for w in anomaly_pool}
    backwards = anomaly_pool[:COMPLETED_BEFORE_REPORTED]
    duplicated = anomaly_pool[COMPLETED_BEFORE_REPORTED:COMPLETED_BEFORE_REPORTED + DUPLICATED_WORK_ORDERS]
    bad_date, bad_hours = anomaly_pool[-2:]
    for work_order in backwards:
        wrong = work_order.reported_at - timedelta(days=1) + timedelta(hours=rng.randint(1, 12))
        wrong = min(wrong, work_order.reported_at - timedelta(hours=1))
        work_order.written["completed_at"] = _iso(wrong)
        planted["anomalies"].append({"kind": "completed_before_reported", "source": "work_orders",
                                     "record_id": work_order.work_order_id,
                                     "wrong_field": "completed_at",
                                     "true_value": _iso(work_order.completed_at)})
    for work_order in duplicated:
        planted["anomalies"].append({"kind": "duplicate_id", "source": "work_orders",
                                     "record_id": work_order.work_order_id})
    bad_date.written["reported_at"] = bad_date.reported_at.strftime("%d/%m/%Y %H:%M")
    planted["anomalies"].append({"kind": "unparseable_value", "source": "work_orders",
                                 "record_id": bad_date.work_order_id, "field": "reported_at",
                                 "written": bad_date.written["reported_at"]})
    hours, minutes = divmod(round(bad_hours.labor_hours * 60), 60)
    bad_hours.written["labor_hours"] = f"{hours}h{minutes:02d}"
    planted["anomalies"].append({"kind": "unparseable_value", "source": "work_orders",
                                 "record_id": bad_hours.work_order_id, "field": "labor_hours",
                                 "written": bad_hours.written["labor_hours"]})

    eligible = [w for w in work_orders if w.work_order_id not in anomaly_ids]
    eligible_corrective = [w for w in eligible if w.work_type == "corrective"]

    # Free-text asset_ref: recurring variants per asset, a few bare numbers, a few that match nothing.
    # Bare numbers and no-match text go on corrective work orders, where they block events. A bare
    # number of 6 or less matches a chairlift, a snowcat and a snow gun, so the ambiguity is real.
    bare = rng.sample([w for w in eligible_corrective if w.asset.number <= 6], BARE_NUMBER_REFS)
    no_match = rng.sample([w for w in eligible_corrective if w not in bare], len(NO_MATCH_REFS))
    variants_needed = round(FREE_TEXT_ASSET_REF_SHARE * len(work_orders)) - len(bare) - len(no_match)
    free_text = bare + no_match + rng.sample(
        [w for w in eligible if w not in bare and w not in no_match], variants_needed)
    free_text.sort(key=lambda w: w.work_order_id)
    for work_order in free_text:
        if work_order in bare:
            kind, text = "bare_number", str(work_order.asset.number)
        elif work_order in no_match:
            kind, text = "no_match", NO_MATCH_REFS[no_match.index(work_order)]
        else:
            kind, text = "variant", rng.choice(work_order.asset.ref_variants)
        work_order.written["asset_ref"] = text
        planted["free_text_asset_ref"].append({
            "work_order_id": work_order.work_order_id, "asset_ref": text,
            "true_asset_id": work_order.asset.asset_id, "kind": kind,
        })

    for work_order in rng.sample(eligible_corrective,
                                 round(MISSING_FAILURE_MODE_SHARE * len(corrective))):
        work_order.written["failure_mode"] = ""
        planted["missing_failure_mode"].append({
            "work_order_id": work_order.work_order_id,
            "true_failure_mode": work_order.failure_mode,
            "symptom_text": work_order.symptom_text,
        })

    # Missing paperwork clusters by person: a couple of technicians rarely fill in their hours.
    careless = rng.sample(TECHNICIANS, CARELESS_TECHNICIANS)
    theirs = [w for w in eligible_corrective if w.technician in careless]
    others = [w for w in eligible_corrective if w.technician not in careless]
    missing_count = round(MISSING_LABOR_OR_TECHNICIAN_SHARE * len(corrective))
    from_careless = min(len(theirs), round(CARELESS_SHARE * missing_count))
    for work_order in (rng.sample(theirs, from_careless)
                       + rng.sample(others, missing_count - from_careless)):
        missing = ("labor_hours" if work_order.technician in careless
                   else rng.choice(["labor_hours", "technician"]))
        work_order.written[missing] = ""
        planted["missing_labor_or_technician"].append(
            {"work_order_id": work_order.work_order_id, "missing": missing,
             "true_technician": work_order.technician})
    planted["careless_technicians"] = sorted(careless)

    for issue in rng.sample(issues, round(UNLINKED_PARTS_ISSUE_SHARE * len(issues))):
        issue.linked = False
        planted["unlinked_parts_issue"].append(
            {"issue_id": issue.issue_id, "true_work_order_id": issue.work_order.work_order_id})

    # The same misalignment with the other field wrong: the record alone can't show which one it is.
    # Only on work orders with no other gap, and on repairs under 24 h so their parts stay findable.
    with_gaps = anomaly_ids | set(planted["recent_corrective_events"]) | {
        gap["work_order_id"] for name in ("free_text_asset_ref", "missing_failure_mode",
                                          "missing_labor_or_technician") for gap in planted[name]}
    late_pool = [w for w in corrective if w.work_order_id not in with_gaps
                 and w.completed_at - w.reported_at < timedelta(hours=24)]
    for work_order in rng.sample(late_pool, REPORTED_AFTER_COMPLETED):
        work_order.written["reported_at"] = _iso(work_order.completed_at
                                                 + timedelta(hours=rng.randint(1, 24)))
        planted["anomalies"].append({"kind": "completed_before_reported", "source": "work_orders",
                                     "record_id": work_order.work_order_id,
                                     "wrong_field": "reported_at",
                                     "true_value": _iso(work_order.reported_at)})

    # Problems people and loggers cause in any system. Each goes on a work order with no other gap.
    used = with_gaps | {a["record_id"] for a in planted["anomalies"]} | {
        p.work_order.work_order_id for p in issues if not p.linked}
    untouched = [w for w in corrective if w.work_order_id not in used
                 # 29 February doesn't exist in most mistyped years, so it would read as unparseable.
                 and (w.completed_at.month, w.completed_at.day) != (2, 29)
                 and w.labor_hours > 2.0 and w.completed_at - w.reported_at > timedelta(hours=1)]
    all_ids = {w.work_order_id for w in work_orders}

    def next_id(work_order: GenWorkOrder) -> str:
        return f"WO-{int(work_order.work_order_id[3:]) + 1}"

    submitted_twice, reported_twice = rng.sample(
        [w for w in untouched if next_id(w) not in all_ids], 2)
    picked = iter(rng.sample([w for w in untouched if w not in (submitted_twice, reported_twice)],
                             1 + IMPLAUSIBLE_LABOR + MISSING_WORK_TYPE))

    def plant(kind: str, source: str, record_id: str, **details: str) -> None:
        planted["anomalies"].append({"kind": kind, "source": source, "record_id": record_id, **details})

    work_order = next(picked)
    true_value = work_order.written["completed_at"]
    year = work_order.completed_at.year
    work_order.written["completed_at"] = true_value.replace(str(year), str(year)[:2] + str(year)[:1:-1], 1)
    plant("future_date", "work_orders", work_order.work_order_id, field="completed_at",
          written=work_order.written["completed_at"], true_value=true_value)
    for number in range(IMPLAUSIBLE_LABOR):
        work_order = next(picked)
        true_value = work_order.written["labor_hours"]
        work_order.written["labor_hours"] = "0" if number == 0 else f"{work_order.labor_hours * 100:.0f}"
        plant("implausible_value", "work_orders", work_order.work_order_id, field="labor_hours",
              written=work_order.written["labor_hours"], true_value=true_value)
    for _ in range(MISSING_WORK_TYPE):
        work_order = next(picked)
        work_order.written["work_type"] = ""
        plant("missing_work_type", "work_orders", work_order.work_order_id, true_value="corrective")

    # One form is submitted twice, so the copy differs only in its number. Another job is reported again
    # a little later, while it is still open, by someone else: from the records alone it could also be
    # a second failure.
    extra_rows: dict[str, dict[str, str]] = {}
    for first_entry in (submitted_twice, reported_twice):
        second_id = next_id(first_entry)
        extra_rows[first_entry.work_order_id] = {**first_entry.written, "work_order_id": second_id}
        plant("double_entry" if first_entry is submitted_twice else "possible_double_entry",
              "work_orders", second_id, same_job_as=first_entry.work_order_id)
    extra_rows[reported_twice.work_order_id].update(
        reported_at=_iso(reported_twice.reported_at + timedelta(minutes=5 * rng.randint(1, 10))),
        technician=rng.choice([t for t in TECHNICIANS if t != reported_twice.technician]))

    linked = [p for p in issues if p.linked]
    mistyped: dict[str, str] = {}
    for issue in rng.sample(linked, UNKNOWN_WORK_ORDER_PARTS):
        true_id = issue.work_order.work_order_id
        mistyped[issue.issue_id] = true_id.replace("WO-10", "WO-01", 1)  # two digits swapped
        plant("unknown_work_order", "parts_issues", issue.issue_id,
              written=mistyped[issue.issue_id], true_value=true_id)
    planted["anomalies"] += _plant_sensor_faults(rng, sensor_rows)

    for asset_type, info in sorted(domain.items()):
        if not info.get("sensor_normal_ranges"):
            planted["missing_source"].append({
                "source": "sensor_readings", "asset_type": asset_type,
                "asset_ids": [a.asset_id for a in assets if a.asset_type == asset_type],
            })

    for mode, profile in FAILURE_PROFILES.items():
        if profile.base_count is None:
            planted["rare_failure_modes"].append({
                "asset_type": profile.asset_type, "failure_mode": mode,
                "events": sum(1 for w in corrective if w.failure_mode == mode),
            })

    # Write. Duplicated work orders appear twice, as if submitted twice.
    work_order_rows = []
    for work_order in work_orders:
        work_order_rows.append(work_order.written)
        if work_order in duplicated:
            work_order_rows.append(dict(work_order.written))
        if work_order.work_order_id in extra_rows:
            work_order_rows.append(extra_rows[work_order.work_order_id])

    _write_csv(out / "assets.csv",
               ["asset_id", "asset_name", "asset_type", "location", "installed_on"],
               [[a.asset_id, a.asset_name, a.asset_type, a.location, a.installed_on.isoformat()]
                for a in assets])
    wo_columns = ["work_order_id", "asset_ref", "work_type", "reported_at", "completed_at",
                  "symptom_text", "failure_mode", "technician", "labor_hours"]
    _write_csv(out / "work_orders.csv", wo_columns,
               [[row[c] for c in wo_columns] for row in work_order_rows])
    _write_csv(out / "parts_issues.csv",
               ["issue_id", "work_order_id", "part_number", "part_description", "quantity", "issued_at"],
               [[p.issue_id, mistyped.get(p.issue_id, p.work_order.work_order_id) if p.linked else "",
                 p.part_number,
                 p.part_description, str(p.quantity), _iso(p.issued_at)] for p in issues])
    _write_csv(out / "sensor_readings.csv", ["asset_id", "measured_at", "metric", "value"], sensor_rows)

    planted["counts"] = {
        "assets": len(assets),
        "work_order_rows": len(work_order_rows),
        "work_orders": len(work_orders),
        # As the tool should count them: without the ones whose work_type was blanked, the form that was
        # submitted twice once, and the possible double entry as its own event.
        "corrective_work_orders": len(corrective) - MISSING_WORK_TYPE + 1,
        "preventive_work_orders": len(work_orders) - len(corrective),
        "missing_work_type": MISSING_WORK_TYPE,
        "parts_issues": len(issues),
        "sensor_readings": len(sensor_rows),
        "free_text_asset_ref": len(planted["free_text_asset_ref"]),
        "missing_failure_mode": len(planted["missing_failure_mode"]),
        "missing_labor_or_technician": len(planted["missing_labor_or_technician"]),
        "unlinked_parts_issue": len(planted["unlinked_parts_issue"]),
        "anomalies": len(planted["anomalies"]),
    }
    (out / "_planted.json").write_text(json.dumps(planted, indent=2) + "\n", encoding="utf-8")
    return planted


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
