"""Moves keep hard feasibility, incremental objective matches the full one, exact optimum, determinism."""

import random
import zlib

import pytest
from conftest import MON, make, staff

from sched_solve import checker, generate
from sched_solve.model import to_rows
from sched_solve.objective import evaluate
from sched_solve.solver import State, exact, solve
from sched_solve.solver.heuristic import greedy, repair
from sched_solve.solver.moves import MOVES, chain, try_move


def staff_side(inst, sched):
    return [v for v in checker.check(inst, to_rows(inst, sched)) if v.code != "COVERAGE"]


@pytest.fixture
def built():
    inst = generate.instance(8, 1, seed=3)
    st = State(inst)
    greedy(st, random.Random(0))
    # Open a few holes so the coverage-driven moves (block, chain) have work to do.
    st.apply([(s, d, None) for s in range(0, st.n, 3) for d in range(st.D)])
    assert st.deficits()
    return inst, st


@pytest.mark.parametrize("name", sorted(MOVES))
def test_every_move_keeps_feasibility_or_is_rejected(built, name):
    inst, st = built
    rng = random.Random(zlib.crc32(name.encode()) % 1000)
    fn = MOVES[name][0]
    kept_any = rejected_any = False
    for _ in range(400):
        before, total = st.snapshot(), st.total
        changes = fn(st, rng)
        if not changes:
            continue
        kept, delta, undo = try_move(st, changes)
        if kept:
            kept_any = True
            assert not staff_side(inst, st.schedule())
            assert st.total == pytest.approx(evaluate(inst, st.schedule()).total, abs=1e-6)
            assert st.total == pytest.approx(total + delta)
            if rng.random() < 0.5:  # undo half of them to keep wandering around the start
                st.revert(undo)
                assert st.assign == before and st.total == total
        else:
            rejected_any = True
            assert st.assign == before and st.total == total
    assert kept_any, f"{name} never produced a feasible move"
    assert kept_any or rejected_any


def test_chain_move_keeps_feasibility(built):
    inst, st = built
    rng = random.Random(5)
    for _ in range(60):
        before, total = st.snapshot(), st.total
        kept, delta, undos = chain(st, rng)
        if kept:
            assert not staff_side(inst, st.schedule())
            assert st.total == pytest.approx(total + delta)
            for u in reversed(undos):
                st.revert(u)
        assert st.assign == before and st.total == pytest.approx(total)


def test_infeasible_change_is_rejected():
    inst = make([staff("A", off=[MON])])
    st = State(inst)
    kept, _, _ = try_move(st, [(0, 0, inst.shift(20, 28, "front"))])
    assert not kept and st.assign[0][0] is None


def test_repair_drops_illegal_shifts():
    inst = make([staff("A", max_h=8)])
    st = State(inst)
    for d in range(3):
        st.assign[0][d] = inst.shift(16, 32, "front")
    st.recompute()
    assert not st.staff_ok(0)
    assert repair(st) >= 2
    assert st.staff_ok(0) and not staff_side(inst, st.schedule())


@pytest.mark.parametrize("n,days,seed", [(3, 2, 1), (3, 3, 2), (4, 3, 1), (4, 3, 2), (4, 3, 3), (4, 3, 5)])
def test_hits_exact_optimum_on_tiny_instances(n, days, seed):
    inst = generate.tiny(n, days, seed, roles=2)
    _, opt = exact(inst)
    res = solve(inst, seed=1)
    assert res.breakdown.total == pytest.approx(opt, abs=1e-6)
    assert not staff_side(inst, res.schedule)


def test_exact_uses_only_checker_feasible_plans():
    inst = generate.tiny(3, 3, 4)
    sched, _ = exact(inst)
    assert not staff_side(inst, sched)


def test_determinism_same_seed_same_schedule():
    inst = generate.instance(6, 1, seed=2)
    a = solve(inst, seed=7, iterations=5000)
    b = solve(inst, seed=7, iterations=5000)
    assert a.schedule == b.schedule
    assert a.breakdown.total == b.breakdown.total


def test_result_passes_checker_and_matches_objective():
    inst = generate.instance(10, 2, seed=4)
    res = solve(inst, seed=1, iterations=20000)
    assert not staff_side(inst, res.schedule)
    assert res.breakdown.total == pytest.approx(evaluate(inst, res.schedule).total)
    assert res.breakdown.total < res.stats["greedy_objective"] + 1e-9
