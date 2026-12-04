"""The independent checker on hand-built cases: one test per rule."""

import datetime as dt
import random

import pytest
from conftest import MON, flat_demand, make, staff

from sched_solve import checker
from sched_solve.model import ShiftRow, to_rows
from sched_solve.solver.state import State


def row(sid, day, start, end, role="front", brk=None):
    h = lambda s: int(s[:2]) * 60 + int(s[3:])  # noqa: E731
    return ShiftRow(sid, MON + dt.timedelta(days=day), h(start), h(end), role,
                    h(brk[0]) if brk else None, h(brk[1]) if brk else None)


def codes(inst, rows, coverage=False):
    return {v.code for v in checker.check(inst, rows, coverage=coverage)}


@pytest.fixture
def inst():
    return make([staff("A"), staff("B")])


def test_clean_schedule_has_no_staff_violations(inst):
    assert codes(inst, [row("A", 0, "08:00", "14:00"), row("B", 0, "14:00", "20:00")]) == set()


def test_unknown_staff(inst):
    assert codes(inst, [row("Z", 0, "08:00", "12:00")]) == {"UNKNOWN_STAFF"}


def test_outside_horizon(inst):
    assert "HORIZON" in codes(inst, [row("A", 9, "08:00", "12:00")])


def test_off_grid(inst):
    assert "GRID" in codes(inst, [row("A", 0, "08:15", "12:15")])


def test_end_before_start(inst):
    assert "ORDER" in codes(inst, [row("A", 0, "12:00", "08:00")])


def test_two_shifts_same_day(inst):
    assert "DOUBLE" in codes(inst, [row("A", 0, "08:00", "11:00"), row("A", 0, "15:00", "19:00")])


def test_role_qualification(inst):
    assert codes(inst, [row("A", 0, "08:00", "12:00", role="back")]) == {"ROLE"}


def test_time_off():
    i = make([staff("A", off=[MON])])
    assert codes(i, [row("A", 0, "08:00", "12:00")]) == {"TIME_OFF"}


def test_availability_window():
    i = make([staff("A", avail=dict.fromkeys(range(7), ((8 * 60, 12 * 60),)))])
    assert codes(i, [row("A", 0, "08:00", "12:00")]) == set()
    assert codes(i, [row("A", 0, "08:00", "13:00")]) == {"AVAILABILITY"}


def test_open_hours(inst):
    assert codes(inst, [row("A", 0, "04:00", "08:00")]) == {"OPEN_HOURS"}


def test_min_and_max_length(inst):
    assert codes(inst, [row("A", 0, "08:00", "10:00")]) == {"MIN_LENGTH"}
    assert codes(inst, [row("A", 0, "08:00", "17:00", brk=("12:00", "12:30"))]) == {"MAX_LENGTH"}


def test_break_required_and_placed_inside(inst):
    assert codes(inst, [row("A", 0, "08:00", "15:00")]) == {"BREAK"}
    assert codes(inst, [row("A", 0, "08:00", "15:00", brk=("11:00", "11:30"))]) == set()
    assert codes(inst, [row("A", 0, "08:00", "15:00", brk=("08:00", "08:30"))]) == {"BREAK"}
    assert codes(inst, [row("A", 0, "08:00", "15:00", brk=("11:00", "11:15"))]) >= {"BREAK"}


def test_rest_between_shifts_no_clopening(inst):
    rows = [row("A", 0, "14:00", "22:00", brk=("18:00", "18:30")), row("A", 1, "06:00", "12:00")]
    assert codes(inst, rows) == {"REST"}
    ok = [row("A", 0, "14:00", "20:00"), row("A", 1, "06:00", "12:00")]
    assert codes(inst, ok) == set()


def test_consecutive_days(inst):
    rows = [row("A", d, "08:00", "12:00") for d in range(6)]
    assert codes(inst, rows) == {"CONSECUTIVE"}
    assert codes(inst, rows[:5]) == set()


def test_weekly_hours_cap():
    i = make([staff("A", max_h=20)])
    rows = [row("A", d, "08:00", "16:00", brk=("11:30", "12:00")) for d in range(3)]  # 22.5 h
    assert codes(i, rows) == {"WEEKLY_HOURS"}


def test_shop_weekly_cap_applies_too():
    i = make([staff("A", max_h=60)], max_weekly_hours=10)
    assert codes(i, [row("A", d, "08:00", "12:00") for d in range(3)]) == {"WEEKLY_HOURS"}


def test_minor_daily_cap():
    i = make([staff("M", minor=True)], minor_max_hours_day=4)
    assert codes(i, [row("M", 0, "08:00", "13:00")]) == {"MINOR_DAY"}


def test_minor_weekly_cap():
    i = make([staff("M", minor=True)], minor_max_hours_week=18)
    rows = [row("M", d, "08:00", "13:00") for d in range(4)]  # 20 h
    assert codes(i, rows) == {"MINOR_WEEK"}


def test_coverage_hard_and_soft():
    i = make([staff("A")], demand=flat_demand(7, "08:00", "12:00", n=2))
    vs = checker.check(i, [row("A", 0, "08:00", "12:00")])
    cov = [v for v in vs if v.code == "COVERAGE"]
    assert cov and all(v.hard for v in cov)
    assert "1 staffed, 2 required" in cov[0].message
    soft = make([staff("A")], demand=flat_demand(7, "08:00", "12:00", n=2), coverage_mode="soft")
    assert not checker.hard_violations(checker.check(soft, [row("A", 0, "08:00", "12:00")]))


def test_break_slots_do_not_count_as_coverage():
    i = make([staff("A")], demand=flat_demand(7, "08:00", "15:00"))
    gaps = checker.coverage_gaps(i, [row("A", 0, "08:00", "15:00", brk=("11:00", "11:30"))])
    assert (MON, "front", 660, 690, 1, 0) in gaps


@pytest.mark.parametrize("seed", range(8))
def test_solver_checks_agree_with_checker(seed):
    """Random schedules: the solver's slot checks and the checker must agree per person."""
    rng = random.Random(seed)
    people = [staff("A", max_h=24), staff("B", minor=True), staff("C", off=[MON + dt.timedelta(days=2)],
              avail={d: ((8 * 60, 16 * 60),) if d % 2 else ALL_DAY for d in range(7)}, roles=("front", "back"))]
    i = make(people, minor_max_hours_day=6)
    st = State(i)
    for _ in range(20):
        for s in range(st.n):
            for d in range(st.D):
                if rng.random() < 0.6:
                    a = rng.randrange(i.open[d], i.close[d] - 6)
                    b = min(i.close[d], a + rng.randrange(4, 18))
                    st.assign[s][d] = i.shift(a, b, rng.choice(["front", "back"]))
                else:
                    st.assign[s][d] = None
        rows = to_rows(i, st.schedule())
        for s, person in enumerate(people):
            mine = checker.check(i, rows, coverage=False, staff_ids={person.id})
            assert st.staff_ok(s) == (not mine), (person.id, mine, st.staff_problems(s))


ALL_DAY = ((0, 24 * 60),)
