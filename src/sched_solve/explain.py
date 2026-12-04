"""Answer "why is X not scheduled on day D?" by testing every candidate shift
against the independent checker and naming the rules that block them."""

from __future__ import annotations

import datetime as dt
from collections import Counter
from dataclasses import dataclass

from . import checker
from .model import WEEKDAYS, Instance, SchedError, Schedule, fmt_time, slot_time, to_rows
from .objective import evaluate

PLAIN = {
    "ROLE": "not qualified for the role",
    "TIME_OFF": "approved time off",
    "AVAILABILITY": "outside their availability window",
    "REST": "would break the minimum rest between shifts",
    "CONSECUTIVE": "would exceed the maximum consecutive working days",
    "WEEKLY_HOURS": "would push them over their weekly hour cap",
    "MINOR_DAY": "over the daily cap for minors",
    "MINOR_WEEK": "over the weekly cap for minors",
    "MIN_LENGTH": "shorter than the minimum shift",
    "MAX_LENGTH": "longer than the maximum shift",
    "BREAK": "break rule",
}


@dataclass
class Explanation:
    staff_id: str
    day: int
    scheduled: bool
    binding: list[tuple[str, int]]  # (code, how many candidate shifts it blocks)
    candidates: int
    feasible: int
    lines: list[str]


def resolve_day(inst: Instance, text: str) -> int:
    t = text.strip().lower()
    if t[:3] in WEEKDAYS and not t[:1].isdigit():
        hits = [d for d in range(inst.days) if inst.weekday(d) == WEEKDAYS.index(t[:3])]
        if hits:
            return hits[0]
    else:
        try:
            date = dt.date.fromisoformat(t)
        except ValueError:
            date = None
        if date in inst.dates:
            return inst.dates.index(date)
        if t.isdigit() and int(t) < inst.days:
            return int(t)
    raise SchedError(f"day {text!r} is not in the planning horizon {inst.dates[0]}..{inst.dates[-1]}")


def _blocking(inst: Instance, rows_other, sid: str, date: dt.date, sh) -> set[str]:
    trial = rows_other + to_rows(inst, {(sid, inst.dates.index(date)): sh})
    return {v.code for v in checker.check(inst, trial, coverage=False, staff_ids={sid})}


def explain(inst: Instance, sched: Schedule, staff_id: str, day: int, with_cost: bool = True) -> Explanation:
    if staff_id not in inst.by_id:
        raise SchedError(f"unknown staff id {staff_id!r}")
    st = inst.by_id[staff_id]
    date = inst.dates[day]
    label = f"{st.name} ({staff_id}) on {date.strftime('%a')} {date}"
    sh = sched.get((staff_id, day))
    if sh is not None:
        return Explanation(staff_id, day, True, [], 0, 0, [
            f"{label} is scheduled {slot_time(sh.start)}-{slot_time(sh.end)} as {sh.role}."])
    if date in st.time_off:
        return Explanation(staff_id, day, False, [("TIME_OFF", 1)], 0, 0,
                           [f"{label}: approved time off."])
    if not st.availability.get(date.weekday()):
        return Explanation(staff_id, day, False, [("AVAILABILITY", 1)], 0, 0,
                           [f"{label}: not available on {date.strftime('%A')}s."])
    roles = [r for r in sorted(st.roles) if inst.role_demanded(day, r)]
    if not roles:
        return Explanation(staff_id, day, False, [], 0, 0,
                           [f"{label}: no demand that day for their role(s) ({', '.join(sorted(st.roles))})."])
    mine = [r for r in to_rows(inst, sched) if r.staff_id == staff_id]
    counts: Counter[str] = Counter()
    feasible = []
    total = 0
    for a, b in inst.windows(day):
        for role in roles:
            cand = inst.shift(a, b, role)
            total += 1
            codes = _blocking(inst, mine, staff_id, date, cand)
            if codes:
                counts.update(codes)
            else:
                feasible.append(cand)
    binding = counts.most_common()
    lines = [f"{label} is not scheduled. {total} candidate shift(s) tested, {len(feasible)} feasible."]
    for code, n in binding:
        lines.append(f"- {PLAIN.get(code, code)}: blocks {n} of {total}")
    detail = _context(inst, sched, staff_id, day, {c for c, _ in binding})
    lines.extend(detail)
    if feasible and with_cost:
        base = evaluate(inst, sched).total
        best = None
        for cand in feasible:
            trial = dict(sched)
            trial[(staff_id, day)] = cand
            delta = evaluate(inst, trial).total - base
            if best is None or delta < best[0]:
                best = (delta, cand)
        delta, cand = best
        lines.append(
            f"- feasible but not chosen: the cheapest option, {slot_time(cand.start)}-{slot_time(cand.end)} "
            f"{cand.role}, would raise the objective by {delta:.1f} (cost, over-coverage or fairness)."
            if delta >= 0 else
            f"- a feasible shift {slot_time(cand.start)}-{slot_time(cand.end)} {cand.role} would lower the "
            f"objective by {-delta:.1f}; the search missed it (try more iterations).")
    return Explanation(staff_id, day, False, binding, total, len(feasible), lines)


def _context(inst: Instance, sched: Schedule, sid: str, day: int, codes: set[str]) -> list[str]:
    st = inst.by_id[sid]
    out = []
    if "AVAILABILITY" in codes:
        ws = st.availability.get(inst.dates[day].weekday(), ())
        out.append("  availability that day: " + ", ".join(f"{fmt_time(a)}-{fmt_time(b)}" for a, b in ws))
    if "REST" in codes:
        for dd in (day - 1, day + 1):
            sh = sched.get((sid, dd))
            if sh is not None:
                out.append(f"  neighbouring shift {inst.dates[dd].strftime('%a')} "
                           f"{slot_time(sh.start)}-{slot_time(sh.end)} (rest {inst.rules.min_rest_hours:g} h)")
    if "WEEKLY_HOURS" in codes:
        wk = day // 7
        hours = sum(sh.paid for (s, d), sh in sched.items() if s == sid and d // 7 == wk) / 2
        out.append(f"  already {hours:g} h that week, cap {inst.weekly_cap_hours(st):g} h")
    if "CONSECUTIVE" in codes:
        out.append(f"  max {inst.rules.max_consecutive_days} consecutive days")
    return out


def explain_gap(inst: Instance, sched: Schedule, gap) -> list[str]:
    """Why an under-covered block stayed open: who was qualified and what stopped them."""
    date, role, a, b, req, have = gap
    day = inst.dates.index(date)
    lines = [f"{date} {role} {fmt_time(a)}-{fmt_time(b)}: {have}/{req} staffed"]
    for st in inst.staff:
        if role not in st.roles:
            continue
        sh = sched.get((st.id, day))
        if sh is not None:
            lines.append(f"  {st.name}: already working {slot_time(sh.start)}-{slot_time(sh.end)} {sh.role}")
            continue
        ex = explain(inst, sched, st.id, day, with_cost=False)
        why = "; ".join(PLAIN.get(c, c) for c, _ in ex.binding[:2]) or "free but not used"
        lines.append(f"  {st.name}: {why}")
    return lines
