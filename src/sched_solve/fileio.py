"""Parse staff.csv, demand.csv and rules.toml; read and write schedule files.

Every parse error raises SchedError with the file name and line number.
"""

from __future__ import annotations

import csv
import dataclasses
import datetime as dt
import io
import re
import tomllib
from pathlib import Path

from .model import (
    PERIODS,
    SLOT_MIN,
    SLOTS_PER_DAY,
    WEEKDAYS,
    Instance,
    Rules,
    SchedError,
    ShiftRow,
    Staff,
    Weights,
    fmt_time,
)

STAFF_COLS = ("id", "name", "roles", "min_hours", "max_hours", "hourly_cost")
DEMAND_COLS = ("day", "start", "end", "role", "required")
TRUE = {"1", "true", "yes", "y", "x"}
FALSE = {"", "0", "false", "no", "n"}


# ---------- small parsers ----------


def parse_time(text: str, where: str = "") -> int:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", text or "")
    if not m:
        raise SchedError(f"{where}: bad time {text!r} (use HH:MM)")
    h, mi = int(m.group(1)), int(m.group(2))
    if mi >= 60 or h > 24 or (h == 24 and mi):
        raise SchedError(f"{where}: time out of range {text!r}")
    return h * 60 + mi


def parse_bool(text: str, where: str = "") -> bool:
    v = (text or "").strip().lower()
    if v in TRUE:
        return True
    if v in FALSE:
        return False
    raise SchedError(f"{where}: expected yes/no, got {text!r}")


def parse_float(text: str, where: str, lo: float = 0.0) -> float:
    try:
        v = float(text)
    except (TypeError, ValueError):
        raise SchedError(f"{where}: expected a number, got {text!r}") from None
    if v != v or v < lo:
        raise SchedError(f"{where}: {text!r} must be >= {lo}")
    return v


def parse_date(text: str, where: str = "") -> dt.date:
    try:
        return dt.date.fromisoformat(text.strip())
    except ValueError:
        raise SchedError(f"{where}: bad date {text!r} (use YYYY-MM-DD)") from None


def parse_windows(text: str, where: str) -> tuple[tuple[int, int], ...]:
    """'07:00-15:00|17:00-21:00', 'all', or '-'/'' for unavailable."""
    v = (text or "").strip().lower()
    if v in ("", "-", "off", "none"):
        return ()
    if v in ("all", "any", "*"):
        return ((0, 24 * 60),)
    out = []
    for part in v.split("|"):
        if "-" not in part:
            raise SchedError(f"{where}: bad window {part!r} (use HH:MM-HH:MM)")
        a, b = part.split("-", 1)
        s, e = parse_time(a, where), parse_time(b, where)
        if e <= s:
            raise SchedError(f"{where}: window {part!r} ends before it starts")
        out.append((s, e))
    return tuple(sorted(out))


def parse_dates(text: str, where: str) -> frozenset[dt.date]:
    """'2026-01-07|2026-01-09..2026-01-11'."""
    out: set[dt.date] = set()
    for part in (text or "").split("|"):
        part = part.strip()
        if not part:
            continue
        if ".." in part:
            a, b = (parse_date(x, where) for x in part.split("..", 1))
            if b < a:
                raise SchedError(f"{where}: range {part!r} is reversed")
            while a <= b:
                out.add(a)
                a += dt.timedelta(days=1)
        else:
            out.add(parse_date(part, where))
    return frozenset(out)


def _read_csv(path: Path | str, required: tuple[str, ...]) -> list[tuple[int, dict[str, str]]]:
    p = Path(path)
    if not p.exists():
        raise SchedError(f"{p.name}: file not found")
    text = p.read_text(encoding="utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise SchedError(f"{p.name}: empty file")
    fields = [(f or "").strip().lower() for f in reader.fieldnames]
    missing = [c for c in required if c not in fields]
    if missing:
        raise SchedError(f"{p.name}: missing column(s) {', '.join(missing)}")
    rows = []
    for raw in reader:
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items() if k is not None}
        if not any(row.values()) or row.get(fields[0], "").startswith("#"):
            continue
        rows.append((reader.line_num, row))
    return rows


# ---------- staff ----------


def load_staff(path: Path | str) -> list[Staff]:
    name = Path(path).name
    out = []
    seen = set()
    for line, row in _read_csv(path, STAFF_COLS):
        w = f"{name} line {line}"
        sid = row["id"]
        if not sid:
            raise SchedError(f"{w}: empty id")
        if sid in seen:
            raise SchedError(f"{w}: duplicate staff id {sid!r}")
        seen.add(sid)
        roles = frozenset(r.strip().lower() for r in row["roles"].split("|") if r.strip())
        if not roles:
            raise SchedError(f"{w}: staff {sid!r} has no roles")
        mn = parse_float(row["min_hours"], f"{w} min_hours")
        mx = parse_float(row["max_hours"], f"{w} max_hours")
        if mn > mx:
            raise SchedError(f"{w}: min_hours {mn} is above max_hours {mx}")
        avail = {}
        for i, wd in enumerate(WEEKDAYS):
            avail[i] = parse_windows(row.get(wd, "all") if wd in row else "all", f"{w} {wd}")
        prefers = row.get("prefers", "").lower()
        if prefers and prefers not in PERIODS:
            raise SchedError(f"{w}: prefers must be one of {', '.join(PERIODS)} or empty")
        out.append(
            Staff(
                id=sid,
                name=row["name"] or sid,
                roles=roles,
                min_hours=mn,
                max_hours=mx,
                hourly_cost=parse_float(row["hourly_cost"], f"{w} hourly_cost"),
                availability=avail,
                time_off=parse_dates(row.get("time_off", ""), f"{w} time_off"),
                prefers=prefers,
                avoid_closing=parse_bool(row.get("avoid_closing", ""), f"{w} avoid_closing"),
                minor=parse_bool(row.get("minor", ""), f"{w} minor"),
            )
        )
    if not out:
        raise SchedError(f"{name}: no staff rows")
    return out


# ---------- demand ----------


def load_demand(path: Path | str, rules: Rules) -> dict[tuple[int, str], list[int]]:
    """Rows keyed by weekday apply to every matching date; a row keyed by an ISO date
    replaces the weekday rows for that date and role."""
    name = Path(path).name
    dates = [rules.start_date + dt.timedelta(days=i) for i in range(rules.days)]
    by_weekday: dict[tuple[int, str], list[tuple[int, int, int]]] = {}
    by_date: dict[tuple[dt.date, str], list[tuple[int, int, int]]] = {}
    for line, row in _read_csv(path, DEMAND_COLS):
        w = f"{name} line {line}"
        s, e = parse_time(row["start"], w), parse_time(row["end"], w)
        if e <= s:
            raise SchedError(f"{w}: block ends before it starts")
        if s % SLOT_MIN or e % SLOT_MIN:
            raise SchedError(f"{w}: block times must be on the 30-minute grid")
        try:
            req = int(row["required"])
        except ValueError:
            raise SchedError(f"{w}: required must be a whole number") from None
        if req < 0:
            raise SchedError(f"{w}: required must be >= 0")
        role = row["role"].lower()
        if not role:
            raise SchedError(f"{w}: empty role")
        day = row["day"].lower()[:3]
        if day in WEEKDAYS:
            by_weekday.setdefault((WEEKDAYS.index(day), role), []).append((s, e, req))
        else:
            by_date.setdefault((parse_date(row["day"], w), role), []).append((s, e, req))
    roles = {r for (_, r) in by_weekday} | {r for (_, r) in by_date}
    demand: dict[tuple[int, str], list[int]] = {}
    for d, date in enumerate(dates):
        for role in roles:
            blocks = by_date.get((date, role), by_weekday.get((date.weekday(), role), []))
            if not blocks:
                continue
            req = [0] * SLOTS_PER_DAY
            for s, e, n in blocks:
                for t in range(s // SLOT_MIN, e // SLOT_MIN):
                    req[t] = max(req[t], n)
            if any(req):
                demand[(d, role)] = req
    if not demand:
        raise SchedError(f"{name}: no demand falls inside the planning horizon")
    return demand


# ---------- rules ----------

RULE_SECTIONS = {
    "horizon": {"start_date": "start_date", "days": "days"},
    "shifts": {
        "min_hours": "min_shift_hours",
        "max_hours": "max_shift_hours",
        "length_step_minutes": "length_step_minutes",
    },
    "rest": {"min_rest_hours": "min_rest_hours", "max_consecutive_days": "max_consecutive_days"},
    "breaks": {"required_over_hours": "break_over_hours", "break_minutes": "break_minutes"},
    "hours": {
        "max_weekly_hours": "max_weekly_hours",
        "overtime_threshold_hours": "overtime_threshold_hours",
        "overtime_multiplier": "overtime_multiplier",
    },
    "minors": {"max_hours_per_day": "minor_max_hours_day", "max_hours_per_week": "minor_max_hours_week"},
    "coverage": {"mode": "coverage_mode"},
    "solver": {"iterations": "iterations", "seed": "seed", "history": "history"},
}


def parse_rules(text: str, name: str = "rules.toml") -> Rules:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise SchedError(f"{name}: {e}") from None
    kw: dict = {}
    for section, body in data.items():
        if section == "weights":
            if not isinstance(body, dict):
                raise SchedError(f"{name}: [weights] must be a table")
            known = {f.name for f in dataclasses.fields(Weights)}
            bad = set(body) - known
            if bad:
                raise SchedError(f"{name}: unknown key(s) in [weights]: {', '.join(sorted(bad))}")
            for k, v in body.items():
                if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                    raise SchedError(f"{name}: weights.{k} must be a number >= 0")
            kw["weights"] = Weights(**{k: float(v) for k, v in body.items()})
            continue
        if section not in RULE_SECTIONS:
            raise SchedError(f"{name}: unknown section [{section}]")
        if not isinstance(body, dict):
            raise SchedError(f"{name}: [{section}] must be a table")
        for k, v in body.items():
            if k not in RULE_SECTIONS[section]:
                raise SchedError(f"{name}: unknown key {section}.{k}")
            kw[RULE_SECTIONS[section][k]] = v
    defaults = Rules()
    for k, v in list(kw.items()):
        if k == "weights":
            continue
        want = type(getattr(defaults, k))
        if want is dt.date:
            if isinstance(v, str):
                v = parse_date(v, name)
            if not isinstance(v, dt.date) or isinstance(v, dt.datetime):
                raise SchedError(f"{name}: start_date must be a date like 2026-01-05")
        elif want is float:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise SchedError(f"{name}: {k} must be a number")
            v = float(v)
        elif want is int:
            if isinstance(v, bool) or not isinstance(v, int):
                raise SchedError(f"{name}: {k} must be a whole number")
        elif want is str and not isinstance(v, str):
            raise SchedError(f"{name}: {k} must be a string")
        kw[k] = v
    rules = Rules(**kw)
    validate_rules(rules, name)
    return rules


def validate_rules(r: Rules, name: str = "rules.toml") -> None:
    def need(ok: bool, msg: str) -> None:
        if not ok:
            raise SchedError(f"{name}: {msg}")

    need(1 <= r.days <= 28, "horizon.days must be between 1 and 28")
    for label, hours in (("shifts.min_hours", r.min_shift_hours), ("shifts.max_hours", r.max_shift_hours)):
        need(hours > 0 and (hours * 60) % SLOT_MIN == 0, f"{label} must be a positive multiple of 0.5")
    need(r.min_shift_hours <= r.max_shift_hours, "shifts.min_hours is above shifts.max_hours")
    need(r.max_shift_hours <= 16, "shifts.max_hours above 16 is not supported")
    need(r.length_step_minutes > 0 and r.length_step_minutes % SLOT_MIN == 0,
         "shifts.length_step_minutes must be a multiple of 30")
    need(0 <= r.min_rest_hours <= 24, "rest.min_rest_hours must be between 0 and 24")
    need(r.max_consecutive_days >= 1, "rest.max_consecutive_days must be >= 1")
    need(r.break_minutes >= 0 and r.break_over_hours > 0, "breaks values must be positive")
    need(r.overtime_multiplier >= 1, "hours.overtime_multiplier must be >= 1")
    need(r.coverage_mode in ("hard", "soft"), "coverage.mode must be 'hard' or 'soft'")
    need(r.iterations >= 0 and r.history >= 1, "solver.iterations/history must be positive")


def load_rules(path: Path | str) -> Rules:
    p = Path(path)
    if not p.exists():
        raise SchedError(f"{p.name}: file not found")
    return parse_rules(p.read_text(encoding="utf-8-sig"), p.name)


def load_instance(folder: Path | str) -> Instance:
    f = Path(folder)
    rules = load_rules(f / "rules.toml")
    return Instance(load_staff(f / "staff.csv"), load_demand(f / "demand.csv", rules), rules)


# ---------- schedules ----------

LONG_COLS = ("staff_id", "date", "start", "end", "role")
CELL_RE = re.compile(
    r"^\s*(\d{1,2}:\d{2})-(\d{1,2}:\d{2})\s+([\w-]+)(?:\s*,\s*break\s+(\d{1,2}:\d{2})-(\d{1,2}:\d{2}))?\s*$"
)


def write_shifts_csv(path: Path | str, rows: list[ShiftRow]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["staff_id", "date", "start", "end", "role", "break_start", "break_end"])
        for r in rows:
            w.writerow([
                r.staff_id, r.date.isoformat(), fmt_time(r.start), fmt_time(r.end), r.role,
                "" if r.break_start is None else fmt_time(r.break_start),
                "" if r.break_end is None else fmt_time(r.break_end),
            ])


def write_schedule_csv(path: Path | str, inst: Instance, rows: list[ShiftRow]) -> None:
    """Per-staff weekly view: one row per staff member, one column per date, hours per week."""
    cells = {(r.staff_id, r.date): r for r in rows}
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        head = ["staff_id", "name"] + [f"{WEEKDAYS[d.weekday()]} {d.isoformat()}" for d in inst.dates]
        head += [f"hours_week{k + 1}" for k in range(inst.weeks)]
        w.writerow(head)
        for st in inst.staff:
            line = [st.id, st.name]
            hours = [0.0] * inst.weeks
            for i, date in enumerate(inst.dates):
                r = cells.get((st.id, date))
                if r is None:
                    line.append("")
                    continue
                paid = r.end - r.start - ((r.break_end - r.break_start) if r.break_start is not None else 0)
                hours[i // 7] += paid / 60
                cell = f"{fmt_time(r.start)}-{fmt_time(r.end)} {r.role}"
                if r.break_start is not None:
                    cell += f", break {fmt_time(r.break_start)}-{fmt_time(r.break_end)}"
                line.append(cell)
            w.writerow(line + [f"{h:g}" for h in hours])


def read_schedule(path: Path | str) -> list[ShiftRow]:
    """Read either the long shifts.csv or the wide schedule.csv."""
    p = Path(path)
    if not p.exists():
        raise SchedError(f"{p.name}: file not found")
    text = p.read_text(encoding="utf-8-sig")
    header = [h.strip().lower() for h in next(csv.reader(io.StringIO(text)), [])]
    if all(c in header for c in LONG_COLS):
        return _read_long(p)
    if header[:1] == ["staff_id"]:
        return _read_wide(p, text)
    raise SchedError(f"{p.name}: not a schedule file (expected columns {', '.join(LONG_COLS)})")


def _read_long(p: Path) -> list[ShiftRow]:
    out = []
    for line, row in _read_csv(p, LONG_COLS):
        w = f"{p.name} line {line}"
        bs, be = row.get("break_start", ""), row.get("break_end", "")
        if bool(bs) != bool(be):
            raise SchedError(f"{w}: break_start and break_end must both be set or both empty")
        out.append(ShiftRow(
            row["staff_id"], parse_date(row["date"], w), parse_time(row["start"], w),
            parse_time(row["end"], w), row["role"].lower(),
            parse_time(bs, w) if bs else None, parse_time(be, w) if be else None,
        ))
    return out


def _read_wide(p: Path, text: str) -> list[ShiftRow]:
    reader = csv.reader(io.StringIO(text))
    header = next(reader)
    date_cols = []
    for i, h in enumerate(header):
        m = re.search(r"(\d{4}-\d{2}-\d{2})", h)
        if m:
            date_cols.append((i, parse_date(m.group(1), p.name)))
    out = []
    for n, line in enumerate(reader, start=2):
        if not line or not line[0].strip():
            continue
        for i, date in date_cols:
            cell = line[i].strip() if i < len(line) else ""
            if not cell:
                continue
            m = CELL_RE.match(cell)
            w = f"{p.name} line {n}"
            if not m:
                raise SchedError(f"{w}: cannot read cell {cell!r}")
            a, b, role, bs, be = m.groups()
            out.append(ShiftRow(
                line[0].strip(), date, parse_time(a, w), parse_time(b, w), role.lower(),
                parse_time(bs, w) if bs else None, parse_time(be, w) if be else None,
            ))
    return out


def write_rules_toml(path: Path | str, r: Rules) -> None:
    w = r.weights
    text = f"""# Example rules. Every number here is configurable and is NOT legal advice.
# Check the labor law that applies to your shop.

[horizon]
start_date = {r.start_date.isoformat()}
days = {r.days}

[shifts]
min_hours = {r.min_shift_hours:g}
max_hours = {r.max_shift_hours:g}
length_step_minutes = {r.length_step_minutes}

[rest]
min_rest_hours = {r.min_rest_hours:g}   # no "clopening"
max_consecutive_days = {r.max_consecutive_days}

[breaks]
required_over_hours = {r.break_over_hours:g}
break_minutes = {r.break_minutes}

[hours]
max_weekly_hours = {r.max_weekly_hours:g}
overtime_threshold_hours = {r.overtime_threshold_hours:g}   # example threshold, configurable
overtime_multiplier = {r.overtime_multiplier:g}

[minors]
max_hours_per_day = {r.minor_max_hours_day:g}
max_hours_per_week = {r.minor_max_hours_week:g}

[coverage]
mode = "{r.coverage_mode}"   # "hard": unmet demand is a violation; "soft": only a penalty

[weights]
cost = {w.cost:g}
preference = {w.preference:g}
avoid_closing = {w.avoid_closing:g}
fairness_weekend = {w.fairness_weekend:g}
fairness_closing = {w.fairness_closing:g}
under_coverage = {w.under_coverage:g}
over_coverage = {w.over_coverage:g}
min_hours = {w.min_hours:g}

[solver]
iterations = {r.iterations}
seed = {r.seed}
history = {r.history}
"""
    Path(path).write_text(text, encoding="utf-8")


def fmt_windows(ws: tuple[tuple[int, int], ...]) -> str:
    if not ws:
        return "-"
    if ws == ((0, 1440),):
        return "all"
    return "|".join(f"{fmt_time(a)}-{fmt_time(b)}" for a, b in ws)


def write_staff_csv(path: Path | str, staff: list[Staff]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(list(STAFF_COLS) + list(WEEKDAYS) + ["time_off", "prefers", "avoid_closing", "minor"])
        for s in staff:
            w.writerow(
                [s.id, s.name, "|".join(sorted(s.roles)), f"{s.min_hours:g}", f"{s.max_hours:g}",
                 f"{s.hourly_cost:g}"]
                + [fmt_windows(s.availability.get(i, ())) for i in range(7)]
                + ["|".join(sorted(d.isoformat() for d in s.time_off)), s.prefers,
                   "yes" if s.avoid_closing else "no", "yes" if s.minor else "no"]
            )


def write_demand_csv(path: Path | str, blocks: list[tuple[str, int, int, str, int]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(list(DEMAND_COLS))
        for day, s, e, role, n in blocks:
            w.writerow([day, fmt_time(s), fmt_time(e), role, n])
