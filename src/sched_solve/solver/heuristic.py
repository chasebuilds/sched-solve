"""Greedy construction, hard-constraint repair, late-acceptance hill climbing and a polish pass."""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field

from .. import checker
from ..model import SLOT_MIN, Instance, Schedule, slot_time, to_rows
from ..objective import Breakdown, evaluate
from .moves import MOVES, chain, try_move
from .state import State


@dataclass
class SolveResult:
    schedule: Schedule
    breakdown: Breakdown
    status: str  # "feasible" or "infeasible"
    diagnosis: list[str]
    violations: list[checker.Violation]
    seconds: float
    stats: dict = field(default_factory=dict)


# ---------- pre-solve diagnosis ----------


def diagnose(inst: Instance) -> list[str]:
    """Upper-bound check: blocks where demand exceeds every qualified, available person."""
    out = []
    for (d, role), need in sorted(inst.demand.items()):
        date = inst.dates[d]
        run = None
        for t, req in enumerate(need + [0]):
            m0 = t * SLOT_MIN
            pool = [
                s for s in inst.staff
                if role in s.roles and date not in s.time_off
                and any(a <= m0 and m0 + SLOT_MIN <= b for a, b in s.availability.get(date.weekday(), ()))
            ] if req else []
            bad = req > len(pool)
            key = (req, len(pool))
            if bad and run and run[2] == key:
                run[1] = t + 1
                continue
            if run:
                a, b, (rq, pl) = run
                out.append(f"{date} ({date.strftime('%a')}) {role} {slot_time(a)}-{slot_time(b)}: "
                           f"needs {rq}, only {pl} qualified staff are available")
            run = [t, t + 1, key] if bad else None
    return out


# ---------- greedy ----------


def _runs(st: State):
    """Contiguous under-covered runs as (day, role, start, end, missing staff-slots)."""
    out = []
    for (d, role), need in st.req.items():
        cov = st.cov[(d, role)]
        t = 0
        while t < len(need):
            if cov[t] < need[t]:
                a = t
                miss = 0
                while t < len(need) and cov[t] < need[t]:
                    miss += need[t] - cov[t]
                    t += 1
                out.append((d, role, a, t, miss))
            else:
                t += 1
    return out


def greedy(st: State, rng: random.Random) -> int:
    """Most-constrained block first: fill the gap with the fewest eligible people."""
    w = st.inst.rules.weights
    stuck: set[tuple[int, str, int]] = set()
    placed = 0
    while True:
        runs = [r for r in _runs(st) if (r[0], r[1], r[2]) not in stuck]
        if not runs:
            return placed
        scored = []
        for d, role, a, b, miss in runs:
            elig = [s for s in range(st.n) if st.assign[s][d] is None
                    and any(sh.role == role and sh.start < b and a < sh.end for sh in st.local[s][d])]
            scored.append((len(elig), -miss, d, a, role, b, elig))
        scored.sort(key=lambda x: x[:5])
        n_elig, _, d, a, role, b, elig = scored[0]
        if not n_elig:
            stuck.add((d, role, a))
            continue
        need, cov = st.req[(d, role)], st.cov[(d, role)]
        options = []
        for s in elig:
            rate = st.inst.staff[s].hourly_cost * w.cost * SLOT_MIN / 60
            for sh in st.local[s][d]:
                if sh.role != role or not (sh.start < b and a < sh.end):
                    continue
                gain = sum(w.under_coverage if cov[t] < need[t] else -w.over_coverage
                           for t in sh.working_slots()) - rate * sh.paid
                options.append((-gain, rng.random(), s, sh))
        options.sort(key=lambda x: (x[0], x[1]))
        done = False
        best = None
        for _, _, s, sh in options[:8]:
            kept, delta, undo = try_move(st, [(s, d, sh)])
            if kept:
                st.revert(undo)
                if delta < 0 and (best is None or delta < best[0]):
                    best = (delta, s, sh)
        if best:
            try_move(st, [(best[1], d, best[2])])
            placed += 1
            done = True
        if not done:
            stuck.add((d, role, a))


# ---------- repair ----------


def repair(st: State) -> int:
    """Drop shifts until every staff member passes the hard checks. Returns shifts removed."""
    removed = 0
    for s in range(st.n):
        while not st.staff_ok(s):
            code, d = st.staff_problems(s, first_only=True)[0]
            # Remove the shift on the offending day, or the latest one in that week.
            day = d if st.assign[s][d] is not None else max(
                x for x in range(st.D) if st.assign[s][x] is not None and x // 7 == d // 7)
            st.apply([(s, day, None)])
            removed += 1
    return removed


# ---------- improvement ----------


def ruin_and_recreate(st: State, rng: random.Random) -> None:
    """Kick: clear one person's week or one whole day, then refill greedily."""
    if rng.random() < 0.5:
        s = rng.randrange(st.n)
        changes = [(s, d, None) for d in range(st.D) if st.assign[s][d] is not None]
    else:
        d = rng.randrange(st.D)
        changes = [(s, d, None) for s in range(st.n) if st.assign[s][d] is not None]
    if changes:
        st.apply(changes)
    greedy(st, rng)


def lahc(st: State, iters: int, rng: random.Random, history: int, kick_after: int | None = None) -> dict:
    """Late-acceptance hill climbing with ruin-and-recreate kicks after long stalls."""
    names = list(MOVES)
    weights = [MOVES[n][1] for n in names]
    kick_after = kick_after or max(3000, iters // 25)
    cur = st.total
    hist = [cur] * history
    best, best_assign = cur, st.snapshot()
    tried = dict.fromkeys([*names, "chain"], 0)
    kept = dict.fromkeys([*names, "chain"], 0)
    stall = kicks = 0
    for i in range(iters):
        if stall >= kick_after:
            st.assign = [row[:] for row in best_assign]
            st.recompute()
            ruin_and_recreate(st, rng)
            cur = st.total
            hist = [cur] * history
            stall = 0
            kicks += 1
            if cur < best - 1e-9:
                best, best_assign = cur, st.snapshot()
        stall += 1
        if rng.random() < 0.04:
            name = "chain"
            ok, delta, undos = chain(st, rng)
        else:
            name = rng.choices(names, weights)[0]
            changes = MOVES[name][0](st, rng)
            if not changes:
                continue
            ok, delta, undo = try_move(st, changes)
            undos = [undo]
        tried[name] += 1
        if not ok:
            continue
        new = cur + delta
        v = i % history
        if new <= hist[v] + 1e-9 or new <= cur + 1e-9:
            cur = new
            kept[name] += 1
            if cur < best - 1e-9:
                best, best_assign = cur, st.snapshot()
                stall = 0
        else:
            for undo in reversed(undos):
                st.revert(undo)
        if cur < hist[v]:
            hist[v] = cur
    st.assign = best_assign
    st.recompute()
    return {"tried": tried, "kept": kept, "kicks": kicks}


def polish(st: State, max_evals: int = 60000) -> int:
    """First-improvement descent over every (staff, day, option) until no gain."""
    evals = improved = 0
    changed = True
    while changed and evals < max_evals:
        changed = False
        for s in range(st.n):
            for d in range(st.D):
                cur = st.assign[s][d]
                for opt in [None, *st.local[s][d]]:
                    if opt == cur:
                        continue
                    evals += 1
                    ok, delta, undo = try_move(st, [(s, d, opt)])
                    if ok and delta < -1e-9:
                        improved += 1
                        changed = True
                        cur = opt
                    elif ok:
                        st.revert(undo)
                if evals >= max_evals:
                    return improved
    return improved


# ---------- entry point ----------


def solve(inst: Instance, seed: int | None = None, iterations: int | None = None,
          warm: Schedule | None = None, polish_evals: int = 60000) -> SolveResult:
    t0 = time.perf_counter()
    r = inst.rules
    seed = r.seed if seed is None else seed
    iterations = r.iterations if iterations is None else iterations
    rng = random.Random(seed)
    pre = diagnose(inst)
    st = State(inst, warm)
    removed = repair(st)
    placed = greedy(st, rng)
    greedy_obj = st.total
    stats = lahc(st, iterations, rng, r.history)
    polished = polish(st, polish_evals)
    # Coverage rescue: if open slots remain that the upper bound says could be filled,
    # spend up to three more half-length rounds on them (same rng, so still deterministic).
    rescue = 0
    while st.deficits() and not pre and rescue < 3 and iterations:
        rescue += 1
        lahc(st, max(1, iterations // 2), rng, r.history)
        polished += polish(st, polish_evals)
    stats["rescue_rounds"] = rescue
    removed += repair(st)  # safety net; should be a no-op
    sched = st.schedule()
    bd = evaluate(inst, sched)
    rows = to_rows(inst, sched)
    vs = checker.check(inst, rows)
    staff_hard = [v for v in vs if v.hard and v.code != "COVERAGE"]
    if staff_hard:  # the oracle disagrees with the solver's own checks
        raise AssertionError("solver produced a schedule the checker rejects: " + str(staff_hard[0]))
    hard = checker.hard_violations(vs)
    diagnosis = list(pre)
    if hard:
        from ..explain import explain_gap  # local import keeps module graph acyclic

        for v in hard[:12]:
            diagnosis.append(f"unmet: {v.date} {v.message}")
        for gap in checker.coverage_gaps(inst, rows)[:6]:
            diagnosis.extend("  " + line for line in explain_gap(inst, sched, gap)[:4])
    return SolveResult(
        schedule=sched,
        breakdown=bd,
        status="infeasible" if hard else "feasible",
        diagnosis=diagnosis,
        violations=vs,
        seconds=time.perf_counter() - t0,
        stats={"seed": seed, "iterations": iterations, "greedy_shifts": placed,
               "greedy_objective": greedy_obj, "repair_removed": removed,
               "polish_improvements": polished, **stats},
    )
