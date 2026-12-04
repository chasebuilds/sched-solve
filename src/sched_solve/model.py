"""Core data model: staff, rules, demand, shifts and the problem instance.

Time inside the solver is measured in 30-minute slots from midnight (0..48).
Files use HH:MM; the independent checker works in minutes.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field

SLOT_MIN = 30
SLOTS_PER_DAY = 24 * 60 // SLOT_MIN
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
PERIODS = ("morning", "midday", "evening")


class SchedError(Exception):
    """A user-facing input or usage error (bad file, unknown staff id, ...)."""


@dataclass(frozen=True)
class Staff:
    id: str
    name: str
    roles: frozenset[str]
    min_hours: float
    max_hours: float
    hourly_cost: float
    # weekday index (0 = Monday) -> windows as (start_min, end_min)
    availability: dict[int, tuple[tuple[int, int], ...]]
    time_off: frozenset[dt.date] = frozenset()
    prefers: str = ""
    avoid_closing: bool = False
    minor: bool = False


@dataclass(frozen=True)
class Weights:
    cost: float = 1.0
    preference: float = 15.0
    avoid_closing: float = 20.0
    fairness_weekend: float = 40.0
    fairness_closing: float = 40.0
    under_coverage: float = 500.0
    over_coverage: float = 4.0
    min_hours: float = 10.0


@dataclass(frozen=True)
class Rules:
    start_date: dt.date = dt.date(2026, 1, 5)
    days: int = 7
    min_shift_hours: float = 3.0
    max_shift_hours: float = 8.0
    length_step_minutes: int = 30
    min_rest_hours: float = 10.0
    max_consecutive_days: int = 5
    break_over_hours: float = 6.0
    break_minutes: int = 30
    max_weekly_hours: float = 48.0
    overtime_threshold_hours: float = 40.0
    overtime_multiplier: float = 1.5
    minor_max_hours_day: float = 8.0
    minor_max_hours_week: float = 18.0
    coverage_mode: str = "hard"
    weights: Weights = field(default_factory=Weights)
    iterations: int = 100000
    seed: int = 1
    history: int = 400

    # Slot conversions used by the solver (the checker uses minutes instead).
    @property
    def min_len(self) -> int:
        return round(self.min_shift_hours * 60 / SLOT_MIN)

    @property
    def max_len(self) -> int:
        return round(self.max_shift_hours * 60 / SLOT_MIN)

    @property
    def len_step(self) -> int:
        return max(1, self.length_step_minutes // SLOT_MIN)

    @property
    def rest_slots(self) -> int:
        return math.ceil(self.min_rest_hours * 60 / SLOT_MIN)

    @property
    def break_slots(self) -> int:
        return math.ceil(self.break_minutes / SLOT_MIN)

    @property
    def break_over_slots(self) -> int:
        return round(self.break_over_hours * 60 / SLOT_MIN)


@dataclass(frozen=True)
class Shift:
    """One shift on one day, in slots. Day and staff live in the schedule key."""

    start: int
    end: int
    role: str
    brk_start: int | None = None
    brk_end: int | None = None

    @property
    def length(self) -> int:
        return self.end - self.start

    @property
    def paid(self) -> int:
        b = 0 if self.brk_start is None else self.brk_end - self.brk_start
        return self.length - b

    def working_slots(self) -> list[int]:
        return [
            t
            for t in range(self.start, self.end)
            if self.brk_start is None or not (self.brk_start <= t < self.brk_end)
        ]


# A schedule maps (staff_id, day_index) to a Shift.
Schedule = dict[tuple[str, int], Shift]


@dataclass(frozen=True)
class ShiftRow:
    """File-level shift record in minutes, used by the checker, CSV and ICS."""

    staff_id: str
    date: dt.date
    start: int
    end: int
    role: str
    break_start: int | None = None
    break_end: int | None = None


class Instance:
    def __init__(self, staff: list[Staff], demand: dict[tuple[int, str], list[int]], rules: Rules):
        self.staff = staff
        self.rules = rules
        self.demand = demand
        ids = [s.id for s in staff]
        if len(set(ids)) != len(ids):
            raise SchedError("duplicate staff id")
        self.by_id = {s.id: s for s in staff}
        self.dates = [rules.start_date + dt.timedelta(days=i) for i in range(rules.days)]
        self.roles = sorted({r for (_, r) in demand} | {r for s in staff for r in s.roles})
        self.open = [SLOTS_PER_DAY] * rules.days
        self.close = [0] * rules.days
        for (d, _), req in demand.items():
            for t, v in enumerate(req):
                if v > 0:
                    self.open[d] = min(self.open[d], t)
                    self.close[d] = max(self.close[d], t + 1)
        self._shift_cache: dict[tuple[int, int, str], Shift] = {}

    @property
    def days(self) -> int:
        return self.rules.days

    def weekday(self, d: int) -> int:
        return self.dates[d].weekday()

    def is_weekend(self, d: int) -> bool:
        return self.weekday(d) >= 5

    def week_of(self, d: int) -> int:
        return d // 7

    @property
    def weeks(self) -> int:
        return (self.days + 6) // 7

    def req(self, d: int, role: str) -> list[int]:
        return self.demand.get((d, role)) or [0] * SLOTS_PER_DAY

    def role_demanded(self, d: int, role: str) -> bool:
        return any(self.req(d, role))

    def shift(self, start: int, end: int, role: str) -> Shift:
        """Build a shift with the rule-mandated break placed in the middle."""
        key = (start, end, role)
        sh = self._shift_cache.get(key)
        if sh is None:
            r = self.rules
            length = end - start
            if length > r.break_over_slots and r.break_slots > 0:
                b0 = start + (length - r.break_slots) // 2
                sh = Shift(start, end, role, b0, b0 + r.break_slots)
            else:
                sh = Shift(start, end, role)
            self._shift_cache[key] = sh
        return sh

    def windows(self, d: int) -> list[tuple[int, int]]:
        """Candidate (start, end) pairs on the 30-minute grid inside the day's demand span."""
        r = self.rules
        lo, hi = self.open[d], self.close[d]
        out = []
        for length in range(r.min_len, r.max_len + 1, r.len_step):
            for s in range(lo, hi - length + 1):
                out.append((s, s + length))
        return out

    def weekly_cap_hours(self, st: Staff) -> float:
        cap = min(st.max_hours, self.rules.max_weekly_hours)
        if st.minor:
            cap = min(cap, self.rules.minor_max_hours_week)
        return cap


def fmt_time(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def slot_time(slot: int) -> str:
    return fmt_time(slot * SLOT_MIN)


def to_rows(inst: Instance, sched: Schedule) -> list[ShiftRow]:
    rows = []
    for (sid, d), sh in sorted(sched.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        rows.append(
            ShiftRow(
                sid,
                inst.dates[d],
                sh.start * SLOT_MIN,
                sh.end * SLOT_MIN,
                sh.role,
                None if sh.brk_start is None else sh.brk_start * SLOT_MIN,
                None if sh.brk_end is None else sh.brk_end * SLOT_MIN,
            )
        )
    return rows


def from_rows(inst: Instance, rows: list[ShiftRow]) -> Schedule:
    """Convert file rows back to slots. Rows must already be on the grid and in the horizon."""
    index = {d: i for i, d in enumerate(inst.dates)}
    sched: Schedule = {}
    for r in rows:
        if r.date not in index:
            raise SchedError(f"{r.staff_id}: {r.date} is outside the planning horizon")
        if any(v is not None and v % SLOT_MIN for v in (r.start, r.end, r.break_start, r.break_end)):
            raise SchedError(f"{r.staff_id} {r.date}: times must be on the 30-minute grid")
        key = (r.staff_id, index[r.date])
        if key in sched:
            raise SchedError(f"{r.staff_id} has two shifts on {r.date}")
        bs = None if r.break_start is None else r.break_start // SLOT_MIN
        be = None if r.break_end is None else r.break_end // SLOT_MIN
        sched[key] = Shift(r.start // SLOT_MIN, r.end // SLOT_MIN, r.role, bs, be)
    return sched
