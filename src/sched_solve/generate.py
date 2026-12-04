"""Synthetic shops for demos, tests and benchmarks. All names are invented."""

from __future__ import annotations

import datetime as dt
import random
from pathlib import Path

from .fileio import write_demand_csv, write_rules_toml, write_staff_csv
from .model import WEEKDAYS, Instance, Rules, Staff, Weights

FIRST = ["Avery", "Briar", "Calla", "Dorian", "Ember", "Fennel", "Galen", "Hollis", "Iris", "Juniper",
         "Kestrel", "Linden", "Marlo", "Nell", "Orrin", "Perrin", "Quill", "Rowan", "Sable", "Tamsin",
         "Ulla", "Vesper", "Wren", "Xavi", "Yarrow", "Zinnia", "Alder", "Bram", "Corin", "Delphine"]
LAST = ["Ashgrove", "Brindle", "Copperfield", "Dunmore", "Elderby", "Fairweather", "Greenhollow",
        "Hartwell", "Ivesdale", "Juneberry", "Kettleby", "Larkspur", "Mossbank", "Nettlefold",
        "Oakhurst", "Pebbleton", "Quarrington", "Rookwood", "Stillwater", "Thistlewood"]

SHOPS = {
    # roles with share of demand, weekday open/close hour, weekend open/close hour (None = closed)
    "cafe": {"roles": {"barista": 0.5, "cashier": 0.35, "lead": 0.15}, "week": (7, 19), "end": (8, 17)},
    "retail": {"roles": {"sales": 0.5, "cashier": 0.3, "stock": 0.2}, "week": (9, 21), "end": (10, 18)},
    "clinic": {"roles": {"reception": 0.6, "intake": 0.4}, "week": (8, 18), "end": (9, 13)},
}
# Relative traffic by hour of day.
CURVE = {6: .5, 7: .8, 8: 1.0, 9: .9, 10: .8, 11: 1.0, 12: 1.2, 13: 1.1, 14: .8, 15: .8, 16: .9,
         17: 1.0, 18: .9, 19: .7, 20: .6, 21: .5}


def make(n_staff: int = 8, weeks: int = 1, seed: int = 1, shop: str = "cafe",
         start: dt.date = dt.date(2026, 1, 5)) -> tuple[list[Staff], list[tuple], Rules]:
    rng = random.Random(seed)
    spec = SHOPS[shop]
    roles = list(spec["roles"])
    days = 7 * weeks
    names = rng.sample([f"{f} {lname}" for f in FIRST for lname in LAST], n_staff)
    staff = []
    for i in range(n_staff):
        k = 1 if rng.random() < 0.5 else 2
        rs = set(rng.sample(roles[:-1] if len(roles) > 2 and rng.random() < 0.8 else roles, k))
        if i < len(roles):
            rs.add(roles[i])  # every role has someone
        minor = n_staff >= 8 and rng.random() < 0.1
        mx = 18 if minor else rng.choice([20, 24, 32, 40, 40])
        mn = 0 if minor else max(0, mx - rng.choice([8, 12, 16]))
        avail = {}
        for wd in range(7):
            wkend = wd >= 5
            o, c = spec["end"] if wkend else spec["week"]
            roll = rng.random()
            if roll < 0.15:
                avail[wd] = ()
            elif roll < 0.65 and not minor:
                avail[wd] = ((0, 24 * 60),)
            elif roll < 0.82:
                avail[wd] = ((o * 60, min(c, o + 8) * 60),)
            else:
                avail[wd] = ((max(o, c - 8) * 60, c * 60),)
        off = set()
        if rng.random() < 0.3:
            off.add(start + dt.timedelta(days=rng.randrange(days)))
        staff.append(Staff(
            id=f"S{i + 1:02d}", name=names[i], roles=frozenset(rs), min_hours=float(mn),
            max_hours=float(mx), hourly_cost=float(rng.choice([15, 16, 17, 18, 19, 21, 23])),
            availability=avail, time_off=frozenset(off),
            prefers=rng.choice(["", "", "morning", "midday", "evening"]),
            avoid_closing=rng.random() < 0.25, minor=minor,
        ))
    # Make sure every role has a reasonable bench of qualified people.
    for role, share in spec["roles"].items():
        want = max(2, round(n_staff * max(share, 0.3)))
        have = [i for i, s in enumerate(staff) if role in s.roles]
        pool = [i for i in range(n_staff) if i not in have]
        for i in rng.sample(pool, max(0, min(want - len(have), len(pool)))):
            s = staff[i]
            staff[i] = Staff(**{**s.__dict__, "roles": s.roles | {role}})
    capacity = sum(s.max_hours for s in staff) * 0.55
    raw = []
    for wd in range(7):
        o, c = spec["end"] if wd >= 5 else spec["week"]
        for h in range(o, c, 2):
            load = (CURVE.get(h, .6) + CURVE.get(h + 1, .6)) / 2 * (1.15 if wd >= 4 else 1.0)
            raw.append((wd, h, min(h + 2, c), load))
    hours_per_unit = sum((e - h) * load for _, h, e, load in raw)
    scale = capacity / hours_per_unit
    blocks = []
    for wd, h, e, load in raw:
        for role, share in spec["roles"].items():
            qualified = sum(1 for s in staff if role in s.roles)
            floor = 1 if role == roles[0] else 0  # the main role is always staffed
            n = max(floor, min(round(load * scale * share), max(1, qualified // 2)))
            if n:
                blocks.append((WEEKDAYS[wd], h * 60, e * 60, role, n))
    rules = Rules(start_date=start, days=days)
    return staff, blocks, rules


def write(out: Path | str, n_staff: int = 8, weeks: int = 1, seed: int = 1, shop: str = "cafe") -> Path:
    p = Path(out)
    p.mkdir(parents=True, exist_ok=True)
    staff, blocks, rules = make(n_staff, weeks, seed, shop)
    write_staff_csv(p / "staff.csv", staff)
    write_demand_csv(p / "demand.csv", blocks)
    write_rules_toml(p / "rules.toml", rules)
    return p


def instance(n_staff: int = 8, weeks: int = 1, seed: int = 1, shop: str = "cafe") -> Instance:
    """Build in memory, going through the same demand expansion as the file loader."""
    import tempfile

    from .fileio import load_demand

    staff, blocks, rules = make(n_staff, weeks, seed, shop)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "demand.csv"
        write_demand_csv(path, blocks)
        demand = load_demand(path, rules)
    return Instance(staff, demand, rules)


def tiny(n_staff: int = 3, days: int = 2, seed: int = 1, roles: int = 1) -> Instance:
    """Small enough for the exact baseline: a 3-hour window, shifts of 2 to 3 hours."""
    rng = random.Random(seed)
    role_names = ["front", "back"][:roles]
    staff = []
    for i in range(n_staff):
        rs = {role_names[i % roles]} | ({rng.choice(role_names)} if rng.random() < 0.5 else set())
        avail = {wd: ((rng.choice([600, 630, 660]), rng.choice([720, 780])),) if rng.random() < 0.85 else ()
                 for wd in range(7)}
        staff.append(Staff(
            id=f"T{i + 1}", name=f"Tiny {FIRST[i]}", roles=frozenset(rs), min_hours=float(rng.choice([0, 2, 3])),
            max_hours=float(rng.choice([3, 5, 6])), hourly_cost=float(rng.choice([15, 18, 21])),
            availability=avail, prefers=rng.choice(["", "morning", "midday"]),
            avoid_closing=rng.random() < 0.4,
        ))
    rules = Rules(start_date=dt.date(2026, 1, 9), days=days, min_shift_hours=2, max_shift_hours=3,
                  min_rest_hours=10, break_over_hours=2.5, break_minutes=30,
                  weights=Weights(under_coverage=60))
    demand = {}
    for d in range(days):
        for role in role_names:
            req = [0] * 48
            for t in range(20, 26):  # 10:00-13:00
                req[t] = rng.choice([0, 1, 1, 2]) if role == "front" else rng.choice([0, 1])
            if any(req):
                demand[(d, role)] = req
    return Instance(staff, demand or {(0, role_names[0]): [0] * 20 + [1] * 6 + [0] * 22}, rules)
