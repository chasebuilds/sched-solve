"""The soft objective. One definition shared by the heuristic, the exact baseline and CP-SAT checks.

total = cost * (wages + overtime premium)
      + preference * shifts outside the preferred period
      + avoid_closing * closing shifts for staff who asked to avoid them
      + min_hours * hours short of each staff member's weekly minimum
      + fairness_weekend * variance(weekend days worked per staff)
      + fairness_closing * variance(closing shifts per staff)
      + under_coverage * missing staff-slots + over_coverage * extra staff-slots
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from .model import SLOT_MIN, SLOTS_PER_DAY, Instance, Schedule, Shift, Staff


@dataclass
class Breakdown:
    total: float = 0.0
    wages: float = 0.0
    overtime: float = 0.0
    preference: int = 0
    avoid_closing: int = 0
    min_hours_short: float = 0.0
    weekend_var: float = 0.0
    closing_var: float = 0.0
    under_slots: int = 0
    over_slots: int = 0
    hours: float = 0.0

    def as_dict(self) -> dict:
        return asdict(self)


def period(sh: Shift) -> str:
    mid = (sh.start + sh.end) / 2 * SLOT_MIN
    if mid < 12 * 60:
        return "morning"
    if mid < 16 * 60:
        return "midday"
    return "evening"


def is_closing(inst: Instance, d: int, sh: Shift) -> bool:
    return inst.close[d] > 0 and sh.end >= inst.close[d]


def variance(xs: list[int]) -> float:
    if not xs:
        return 0.0
    m = sum(xs) / len(xs)
    return sum((x - m) ** 2 for x in xs) / len(xs)


def staff_part(inst: Instance, st: Staff, shifts: list[Shift | None]) -> tuple[float, int, int, dict]:
    """Weighted per-staff terms plus (weekend count, closing count) for the fairness terms."""
    r, w = inst.rules, inst.rules.weights
    week_slots = [0] * inst.weeks
    pref = avoid = wk = cl = 0
    for d, sh in enumerate(shifts):
        if sh is None:
            continue
        week_slots[d // 7] += sh.paid
        if st.prefers and period(sh) != st.prefers:
            pref += 1
        closing = is_closing(inst, d, sh)
        if closing:
            cl += 1
            if st.avoid_closing:
                avoid += 1
        if inst.is_weekend(d):
            wk += 1
    wages = ot = short = 0.0
    for slots in week_slots:
        h = slots * SLOT_MIN / 60
        wages += h * st.hourly_cost
        ot += max(0.0, h - r.overtime_threshold_hours) * st.hourly_cost * (r.overtime_multiplier - 1)
        short += max(0.0, st.min_hours - h)
    value = w.cost * (wages + ot) + w.preference * pref + w.avoid_closing * avoid + w.min_hours * short
    parts = {"wages": wages, "overtime": ot, "preference": pref, "avoid_closing": avoid,
             "min_hours_short": short, "hours": sum(week_slots) * SLOT_MIN / 60}
    return value, wk, cl, parts


def slot_penalty(inst: Instance, have: int, need: int) -> float:
    w = inst.rules.weights
    return w.under_coverage * max(0, need - have) + w.over_coverage * max(0, have - need)


def fairness(inst: Instance, wk: list[int], cl: list[int]) -> float:
    w = inst.rules.weights
    return w.fairness_weekend * variance(wk) + w.fairness_closing * variance(cl)


def coverage(inst: Instance, sched: Schedule) -> dict[tuple[int, str], list[int]]:
    cov = {(d, r): [0] * SLOTS_PER_DAY for d in range(inst.days) for r in inst.roles}
    for (_, d), sh in sched.items():
        arr = cov.setdefault((d, sh.role), [0] * SLOTS_PER_DAY)
        for t in sh.working_slots():
            arr[t] += 1
    return cov


def evaluate(inst: Instance, sched: Schedule) -> Breakdown:
    b = Breakdown()
    wks, cls = [], []
    for st in inst.staff:
        shifts = [sched.get((st.id, d)) for d in range(inst.days)]
        value, wk, cl, parts = staff_part(inst, st, shifts)
        b.total += value
        wks.append(wk)
        cls.append(cl)
        b.wages += parts["wages"]
        b.overtime += parts["overtime"]
        b.preference += parts["preference"]
        b.avoid_closing += parts["avoid_closing"]
        b.min_hours_short += parts["min_hours_short"]
        b.hours += parts["hours"]
    b.weekend_var, b.closing_var = variance(wks), variance(cls)
    b.total += fairness(inst, wks, cls)
    for (d, role), arr in coverage(inst, sched).items():
        need = inst.req(d, role)
        for t in range(SLOTS_PER_DAY):
            b.total += slot_penalty(inst, arr[t], need[t])
            b.under_slots += max(0, need[t] - arr[t])
            b.over_slots += max(0, arr[t] - need[t])
    return b
