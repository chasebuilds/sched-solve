import datetime as dt

import pytest

from sched_solve.model import Instance, Rules, Staff

MON = dt.date(2026, 1, 5)  # a Monday
ALL = ((0, 24 * 60),)


def staff(sid="A", roles=("front",), max_h=40.0, min_h=0.0, avail=None, minor=False, off=(), **kw):
    return Staff(
        id=sid, name=f"Person {sid}", roles=frozenset(roles), min_hours=min_h, max_hours=max_h,
        hourly_cost=kw.pop("cost", 15.0), availability=avail or dict.fromkeys(range(7), ALL),
        time_off=frozenset(off), minor=minor, **kw,
    )


def flat_demand(days=7, start="06:00", end="22:00", role="front", n=1):
    a = int(start[:2]) * 2 + int(start[3:]) // 30
    b = int(end[:2]) * 2 + int(end[3:]) // 30
    return {(d, role): [n if a <= t < b else 0 for t in range(48)] for d in range(days)}


def make(staff_list, demand=None, **rules):
    r = Rules(start_date=MON, **rules)
    return Instance(staff_list, demand or flat_demand(r.days), r)


@pytest.fixture
def mk():
    return make
