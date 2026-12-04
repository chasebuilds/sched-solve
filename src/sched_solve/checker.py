"""Independent constraint checker: the test oracle.

It works on file-level rows (dates and minutes, datetime arithmetic) and does not import
the solver or its slot-based incremental checks. If the solver and this module disagree,
the tests fail.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass

from .model import Instance, ShiftRow

GRID = 30

CODES = {
    "UNKNOWN_STAFF": "staff id not in staff.csv",
    "HORIZON": "date outside the planning horizon",
    "GRID": "time not on the 30-minute grid",
    "ORDER": "shift ends before it starts",
    "DOUBLE": "more than one shift on a day",
    "ROLE": "staff member is not qualified for the role",
    "TIME_OFF": "shift on a time-off date",
    "AVAILABILITY": "shift outside the availability window",
    "OPEN_HOURS": "shift outside the hours with demand that day",
    "MIN_LENGTH": "shift shorter than the minimum length",
    "MAX_LENGTH": "shift longer than the maximum length",
    "BREAK": "missing or misplaced break",
    "REST": "not enough rest between shifts",
    "CONSECUTIVE": "too many consecutive working days",
    "WEEKLY_HOURS": "weekly hours above the cap",
    "MINOR_DAY": "minor works more than the daily cap",
    "MINOR_WEEK": "minor works more than the weekly cap",
    "COVERAGE": "required headcount not met",
}


@dataclass(frozen=True)
class Violation:
    code: str
    staff: str
    date: dt.date | None
    message: str
    hard: bool = True

    def __str__(self) -> str:
        where = f"{self.staff} " if self.staff else ""
        when = f"{self.date.isoformat()} " if self.date else ""
        return f"[{self.code}] {where}{when}{self.message}"


def _hm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def _worked(r: ShiftRow) -> int:
    b = (r.break_end - r.break_start) if r.break_start is not None and r.break_end is not None else 0
    return r.end - r.start - b


def _open_span(inst: Instance, date: dt.date) -> tuple[int, int] | None:
    """First and last minute with any demand on that date, across roles."""
    if date not in inst.dates:
        return None
    d = inst.dates.index(date)
    marks = [i for role in inst.roles for i, n in enumerate(inst.demand.get((d, role), ())) if n > 0]
    if not marks:
        return None
    return min(marks) * GRID, (max(marks) + 1) * GRID


def _staff_violations(inst: Instance, sid: str, rows: list[ShiftRow]) -> list[Violation]:
    rules = inst.rules
    st = inst.by_id[sid]
    out: list[Violation] = []

    def v(code: str, date, msg: str) -> None:
        out.append(Violation(code, sid, date, msg))

    first, last = inst.dates[0], inst.dates[-1]
    per_date: dict[dt.date, list[ShiftRow]] = defaultdict(list)
    for r in rows:
        per_date[r.date].append(r)
        if not first <= r.date <= last:
            v("HORIZON", r.date, f"outside {first}..{last}")
        times = [r.start, r.end] + [x for x in (r.break_start, r.break_end) if x is not None]
        if any(x % GRID for x in times):
            v("GRID", r.date, "times must fall on :00 or :30")
        if r.end <= r.start:
            v("ORDER", r.date, f"{_hm(r.start)}-{_hm(r.end)}")
            continue
        if r.role not in st.roles:
            v("ROLE", r.date, f"not qualified for {r.role} (has {', '.join(sorted(st.roles))})")
        if r.date in st.time_off:
            v("TIME_OFF", r.date, "booked on a time-off date")
        windows = st.availability.get(r.date.weekday(), ())
        if not any(a <= r.start and r.end <= b for a, b in windows):
            v("AVAILABILITY", r.date, f"{_hm(r.start)}-{_hm(r.end)} is outside availability")
        span = _open_span(inst, r.date)
        if span is None or not (span[0] <= r.start and r.end <= span[1]):
            v("OPEN_HOURS", r.date, "shop has no demand at those times" if span is None
              else f"outside {_hm(span[0])}-{_hm(span[1])}")
        length_min = r.end - r.start
        if length_min < rules.min_shift_hours * 60:
            v("MIN_LENGTH", r.date, f"{length_min / 60:g} h < {rules.min_shift_hours:g} h")
        if length_min > rules.max_shift_hours * 60:
            v("MAX_LENGTH", r.date, f"{length_min / 60:g} h > {rules.max_shift_hours:g} h")
        has_break = r.break_start is not None and r.break_end is not None
        if (r.break_start is None) != (r.break_end is None):
            v("BREAK", r.date, "break needs both a start and an end")
        if has_break and not (r.start < r.break_start < r.break_end < r.end):
            v("BREAK", r.date, "break must sit strictly inside the shift")
        if length_min > rules.break_over_hours * 60 and rules.break_minutes > 0:
            if not has_break:
                v("BREAK", r.date, f"shift over {rules.break_over_hours:g} h needs a break")
            elif r.break_end - r.break_start < rules.break_minutes:
                v("BREAK", r.date, f"break shorter than {rules.break_minutes} min")
        if st.minor and _worked(r) > rules.minor_max_hours_day * 60:
            v("MINOR_DAY", r.date, f"{_worked(r) / 60:g} h > {rules.minor_max_hours_day:g} h")

    for date, rs in per_date.items():
        if len(rs) > 1:
            v("DOUBLE", date, f"{len(rs)} shifts on one day")

    # Rest: compare real datetimes of consecutive shifts.
    spans = sorted(
        (dt.datetime.combine(r.date, dt.time()) + dt.timedelta(minutes=r.start),
         dt.datetime.combine(r.date, dt.time()) + dt.timedelta(minutes=r.end), r.date)
        for r in rows if r.end > r.start
    )
    for (_, end_a, _), (start_b, _, date_b) in zip(spans, spans[1:], strict=False):
        gap = (start_b - end_a).total_seconds() / 3600
        if gap < rules.min_rest_hours:
            v("REST", date_b, f"{gap:g} h rest < {rules.min_rest_hours:g} h")

    # Consecutive working days.
    worked = sorted(per_date)
    run = 0
    prev = None
    for date in worked:
        run = run + 1 if prev is not None and (date - prev).days == 1 else 1
        if run == rules.max_consecutive_days + 1:
            v("CONSECUTIVE", date, f"day {run} in a row > {rules.max_consecutive_days}")
        prev = date

    # Weekly hours per 7-day block from the horizon start.
    weekly: dict[int, int] = defaultdict(int)
    for r in rows:
        if r.end > r.start:
            weekly[(r.date - first).days // 7] += _worked(r)
    cap = min(st.max_hours, rules.max_weekly_hours)
    for wk, minutes in sorted(weekly.items()):
        start = first + dt.timedelta(days=7 * wk)
        if minutes > cap * 60:
            v("WEEKLY_HOURS", start, f"week {wk + 1}: {minutes / 60:g} h > {cap:g} h")
        if st.minor and minutes > rules.minor_max_hours_week * 60:
            v("MINOR_WEEK", start, f"week {wk + 1}: {minutes / 60:g} h > {rules.minor_max_hours_week:g} h")
    return out


def coverage_gaps(inst: Instance, rows: list[ShiftRow]) -> list[tuple[dt.date, str, int, int, int, int]]:
    """Runs of (date, role, start_min, end_min, required, staffed) where staffed < required."""
    gaps = []
    for d, date in enumerate(inst.dates):
        for role in inst.roles:
            need = inst.demand.get((d, role))
            if not need:
                continue
            here = [r for r in rows if r.date == date and r.role == role]
            run = None
            for i, req in enumerate(need):
                m0 = i * GRID
                have = sum(
                    1 for r in here
                    if r.start <= m0 and m0 + GRID <= r.end
                    and not (r.break_start is not None and r.break_start <= m0 < r.break_end)
                )
                short = req > have
                key = (req, have)
                if short and run and run[2] == key and run[1] == m0:
                    run[1] = m0 + GRID
                else:
                    if run:
                        gaps.append((date, role, run[0], run[1], *run[2]))
                    run = [m0, m0 + GRID, key] if short else None
            if run:
                gaps.append((date, role, run[0], run[1], *run[2]))
    return gaps


def check(inst: Instance, rows: list[ShiftRow], *, coverage: bool = True,
          staff_ids: set[str] | None = None) -> list[Violation]:
    out: list[Violation] = []
    by_staff: dict[str, list[ShiftRow]] = defaultdict(list)
    for r in rows:
        if staff_ids is not None and r.staff_id not in staff_ids:
            continue
        if r.staff_id not in inst.by_id:
            out.append(Violation("UNKNOWN_STAFF", r.staff_id, r.date, "not in staff.csv"))
            continue
        by_staff[r.staff_id].append(r)
    for sid in sorted(by_staff):
        out.extend(_staff_violations(inst, sid, by_staff[sid]))
    if coverage:
        hard = inst.rules.coverage_mode == "hard"
        for date, role, a, b, req, have in coverage_gaps(inst, rows):
            out.append(Violation("COVERAGE", "", date,
                                 f"{role} {_hm(a)}-{_hm(b)}: {have} staffed, {req} required", hard))
    return out


def hard_violations(vs: list[Violation]) -> list[Violation]:
    return [v for v in vs if v.hard]
