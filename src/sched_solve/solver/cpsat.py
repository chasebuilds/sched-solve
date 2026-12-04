"""Optional OR-Tools CP-SAT baseline (pip install sched-solve[cpsat]).

Same candidate shifts, same hard rules, same objective. The returned schedule is
re-scored with sched_solve.objective so both solvers are compared on one yardstick.
"""

from __future__ import annotations

import time

from ..model import SLOT_MIN, SLOTS_PER_DAY, Instance, Schedule
from ..objective import evaluate, is_closing, period
from .state import State


def available() -> bool:
    try:
        import ortools.sat.python.cp_model  # noqa: F401
    except ImportError:
        return False
    return True


def solve_cpsat(inst: Instance, time_limit: float = 20.0, workers: int = 4, seed: int = 1):
    from ortools.sat.python import cp_model

    t0 = time.perf_counter()
    r, w = inst.rules, inst.rules.weights
    st = State(inst)
    m = cp_model.CpModel()
    x = {}  # (s, d, i) -> bool
    work = {}
    obj = []
    cover: dict[tuple[int, str, int], list] = {}
    wk_vars, cl_vars = [], []
    for s, staff in enumerate(inst.staff):
        week_paid = [[] for _ in range(inst.weeks)]
        wk_terms, cl_terms = [], []
        starts, ends = {}, {}
        for d in range(inst.days):
            cands = st.local[s][d]
            vs = []
            for i, sh in enumerate(cands):
                v = m.new_bool_var(f"x{s}_{d}_{i}")
                x[(s, d, i)] = v
                vs.append(v)
                week_paid[d // 7].append(sh.paid * v)
                pen = 0.0
                if staff.prefers and period(sh) != staff.prefers:
                    pen += w.preference
                if is_closing(inst, d, sh):
                    cl_terms.append(v)
                    if staff.avoid_closing:
                        pen += w.avoid_closing
                if pen:
                    obj.append(pen * v)
                for t in sh.working_slots():
                    cover.setdefault((d, sh.role, t), []).append(v)
            wd = m.new_bool_var(f"w{s}_{d}")
            m.add(sum(vs) == wd) if vs else m.add(wd == 0)
            work[(s, d)] = wd
            if inst.is_weekend(d):
                wk_terms.append(wd)
            starts[d] = sum(sh.start * x[(s, d, i)] for i, sh in enumerate(cands)) if cands else 0
            ends[d] = sum(sh.end * x[(s, d, i)] for i, sh in enumerate(cands)) if cands else 0
        for d in range(inst.days - 1):
            m.add(SLOTS_PER_DAY - ends[d] + starts[d + 1] >= r.rest_slots).only_enforce_if(
                [work[(s, d)], work[(s, d + 1)]])
        k = r.max_consecutive_days + 1
        for d in range(inst.days - k + 1):
            m.add(sum(work[(s, e)] for e in range(d, d + k)) <= r.max_consecutive_days)
        cap = st.cap_slots[s]
        rate = staff.hourly_cost * SLOT_MIN / 60
        thr = int(r.overtime_threshold_hours * 60 // SLOT_MIN)
        for terms in week_paid:
            paid = m.new_int_var(0, cap, f"p{s}")
            m.add(paid == sum(terms))
            ot = m.new_int_var(0, cap, f"ot{s}")
            m.add(ot >= paid - thr)
            short = m.new_int_var(0, 7 * SLOTS_PER_DAY, f"sh{s}")
            m.add(short >= int(round(staff.min_hours * 60 / SLOT_MIN)) - paid)
            obj += [w.cost * rate * paid, w.cost * rate * (r.overtime_multiplier - 1) * ot,
                    w.min_hours * 0.5 * short]
        wk = m.new_int_var(0, inst.days, f"wk{s}")
        m.add(wk == sum(wk_terms))
        cl = m.new_int_var(0, inst.days, f"cl{s}")
        m.add(cl == sum(cl_terms))
        wk_vars.append(wk)
        cl_vars.append(cl)
    n = len(inst.staff)
    for weight, vs in ((w.fairness_weekend, wk_vars), (w.fairness_closing, cl_vars)):
        if not weight:
            continue
        sqs = []
        for v in vs:
            sq = m.new_int_var(0, inst.days ** 2, "sq")
            m.add_multiplication_equality(sq, [v, v])
            sqs.append(sq)
        tot = m.new_int_var(0, n * inst.days, "tot")
        m.add(tot == sum(vs))
        tot2 = m.new_int_var(0, (n * inst.days) ** 2, "tot2")
        m.add_multiplication_equality(tot2, [tot, tot])
        obj += [weight / n * sq for sq in sqs]
        obj.append(-weight / (n * n) * tot2)
    for (d, role), need in st.req.items():
        for t in range(SLOTS_PER_DAY):
            vs = cover.get((d, role, t), [])
            if not vs and not need[t]:
                continue
            under = m.new_int_var(0, need[t], "u")
            over = m.new_int_var(0, len(vs), "o")
            m.add(sum(vs) - need[t] == over - under)
            obj += [w.under_coverage * under, w.over_coverage * over]
    m.minimize(sum(obj))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = workers
    solver.parameters.random_seed = seed
    code = solver.solve(m)
    status = solver.status_name(code)
    sched: Schedule = {}
    if code in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for (s, d, i), v in x.items():
            if solver.value(v):
                sched[(inst.staff[s].id, d)] = st.local[s][d][i]
    score = evaluate(inst, sched).total if sched else float("nan")
    return {"schedule": sched, "objective": score, "status": status,
            "bound": solver.best_objective_bound, "seconds": time.perf_counter() - t0}
