"""Exact baseline for tiny instances: enumerate every per-staff plan, filter with the
independent checker, then brute-force the product. Only for a few staff and days."""

from __future__ import annotations

import itertools
import math

from .. import checker
from ..model import SLOTS_PER_DAY, Instance, SchedError, Schedule, to_rows
from ..objective import evaluate, fairness, slot_penalty, staff_part
from .state import State


def exact(inst: Instance, limit: int = 3_000_000) -> tuple[Schedule, float]:
    st0 = State(inst)
    plans_per_staff = []
    for s, staff in enumerate(inst.staff):
        options = [[None, *st0.local[s][d]] for d in range(inst.days)]
        size = math.prod(len(o) for o in options)
        if size > limit:
            raise SchedError(f"exact: {staff.id} alone has {size} plans; instance too large")
        plans = []
        for combo in itertools.product(*options):
            sched = {(staff.id, d): sh for d, sh in enumerate(combo) if sh is not None}
            if checker.check(inst, to_rows(inst, sched), coverage=False):
                continue
            value, wk, cl, _ = staff_part(inst, staff, list(combo))
            cover = [((d, sh.role), t) for d, sh in enumerate(combo) if sh is not None
                     for t in sh.working_slots()]
            plans.append((value, wk, cl, cover, combo))
        plans_per_staff.append(plans)
    total = math.prod(len(p) for p in plans_per_staff)
    if total > limit:
        raise SchedError(f"exact: {total} combinations; instance too large")
    keys = [(d, r) for d in range(inst.days) for r in inst.roles]
    need = {k: inst.req(*k) for k in keys}
    best_val, best = math.inf, None
    for pick in itertools.product(*plans_per_staff):
        val = sum(p[0] for p in pick)
        if val >= best_val:
            continue
        val += fairness(inst, [p[1] for p in pick], [p[2] for p in pick])
        if val >= best_val:
            continue
        cov = {k: [0] * SLOTS_PER_DAY for k in keys}
        for p in pick:
            for k, t in p[3]:
                cov[k][t] += 1
        for k, arr in cov.items():
            nd = need[k]
            for t in range(SLOTS_PER_DAY):
                if arr[t] or nd[t]:
                    val += slot_penalty(inst, arr[t], nd[t])
        if val < best_val - 1e-9:
            best_val, best = val, pick
    sched = {(inst.staff[s].id, d): sh for s, p in enumerate(best) for d, sh in enumerate(p[4])
             if sh is not None}
    return sched, evaluate(inst, sched).total
