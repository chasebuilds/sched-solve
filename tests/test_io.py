"""CSV and TOML parsing edge cases."""

import datetime as dt
from pathlib import Path

import pytest

from sched_solve.fileio import (
    load_demand,
    load_instance,
    load_rules,
    load_staff,
    parse_rules,
    parse_time,
    parse_windows,
    read_schedule,
    write_schedule_csv,
    write_shifts_csv,
)
from sched_solve.model import Rules, SchedError, to_rows

HEAD = ("id,name,roles,min_hours,max_hours,hourly_cost,mon,tue,wed,thu,fri,sat,sun,"
        "time_off,prefers,avoid_closing,minor\n")


def write(tmp_path, name, text, encoding="utf-8"):
    p = tmp_path / name
    p.write_text(text, encoding=encoding)
    return p


def test_staff_with_bom_comments_blank_lines_and_ranges(tmp_path):
    p = write(tmp_path, "staff.csv", "﻿" + HEAD
              + "A1,Ada Test,front|Back,0,20,15,all,07:00-12:00|16:00-20:00,-,,all,all,all,"
              "2026-01-07..2026-01-09|2026-01-11,evening,yes,no\n"
              "\n# comment row,,,,,\n")
    [s] = load_staff(p)
    assert s.roles == {"front", "back"}
    assert s.availability[1] == ((420, 720), (960, 1200))
    assert s.availability[2] == () and s.availability[3] == ()
    assert len(s.time_off) == 4 and dt.date(2026, 1, 8) in s.time_off
    assert s.avoid_closing and not s.minor and s.prefers == "evening"


def test_missing_weekday_columns_mean_always_available(tmp_path):
    p = write(tmp_path, "staff.csv", "id,name,roles,min_hours,max_hours,hourly_cost\nA,A,front,0,10,12\n")
    assert load_staff(p)[0].availability[6] == ((0, 1440),)


@pytest.mark.parametrize("line,msg", [
    ("A,A,front,0,10,15,25:00-26:00,,,,,,,,,,", "time out of range"),
    ("A,A,front,0,10,15,12:00-08:00,,,,,,,,,,", "ends before it starts"),
    ("A,A,front,20,10,15,all,,,,,,,,,,", "above max_hours"),
    ("A,A,,0,10,15,all,,,,,,,,,,", "no roles"),
    ("A,A,front,0,ten,15,all,,,,,,,,,,", "expected a number"),
    ("A,A,front,0,10,15,all,,,,,,,2026-02-30,,,", "bad date"),
    ("A,A,front,0,10,15,all,,,,,,,2026-01-09..2026-01-01,,,", "reversed"),
    ("A,A,front,0,10,15,all,,,,,,,,night,,", "prefers must be"),
    ("A,A,front,0,10,15,all,,,,,,,,,maybe,", "expected yes/no"),
])
def test_staff_errors_are_clear(tmp_path, line, msg):
    p = write(tmp_path, "staff.csv", HEAD + line + "\n")
    with pytest.raises(SchedError, match=msg) as e:
        load_staff(p)
    assert "staff.csv line 2" in str(e.value)


def test_duplicate_staff_id(tmp_path):
    p = write(tmp_path, "staff.csv", HEAD + "A,A,f,0,1,1,all\nA,B,f,0,1,1,all\n")
    with pytest.raises(SchedError, match="duplicate staff id"):
        load_staff(p)


def test_missing_column_and_missing_file(tmp_path):
    with pytest.raises(SchedError, match="missing column"):
        load_staff(write(tmp_path, "staff.csv", "id,name,roles\nA,A,front\n"))
    with pytest.raises(SchedError, match="file not found"):
        load_staff(tmp_path / "nope.csv")
    with pytest.raises(SchedError, match="empty file"):
        load_staff(write(tmp_path, "empty.csv", ""))


def test_time_parsing():
    assert parse_time("24:00") == 1440 and parse_time(" 7:30 ") == 450
    for bad in ("24:30", "7", "07:60", "ab:cd", ""):
        with pytest.raises(SchedError):
            parse_time(bad)
    assert parse_windows("ALL", "x") == ((0, 1440),)
    assert parse_windows("off", "x") == ()


def test_demand_weekday_rows_and_date_override(tmp_path):
    p = write(tmp_path, "demand.csv",
              "day,start,end,role,required\nmon,08:00,12:00,Front,2\nMonday,12:00,24:00,front,1\n"
              "2026-01-12,09:00,10:00,front,3\n2027-01-01,09:00,10:00,front,9\n")
    d = load_demand(p, Rules(start_date=dt.date(2026, 1, 5), days=14))
    assert d[(0, "front")][16] == 2 and d[(0, "front")][47] == 1
    assert d[(7, "front")][18] == 3 and d[(7, "front")][16] == 0  # the date row replaces Monday's rows
    assert (1, "front") not in d


@pytest.mark.parametrize("row,msg", [
    ("mon,08:15,12:00,front,1", "30-minute grid"),
    ("mon,12:00,08:00,front,1", "ends before"),
    ("mon,08:00,12:00,front,-1", ">= 0"),
    ("mon,08:00,12:00,front,1.5", "whole number"),
    ("mon,08:00,12:00,,1", "empty role"),
    ("someday,08:00,12:00,front,1", "bad date"),
])
def test_demand_errors(tmp_path, row, msg):
    p = write(tmp_path, "demand.csv", "day,start,end,role,required\n" + row + "\n")
    with pytest.raises(SchedError, match=msg):
        load_demand(p, Rules())


def test_demand_outside_horizon_is_an_error(tmp_path):
    p = write(tmp_path, "demand.csv", "day,start,end,role,required\n2030-01-01,08:00,12:00,front,1\n")
    with pytest.raises(SchedError, match="no demand"):
        load_demand(p, Rules())


def test_rules_parse_and_defaults():
    r = parse_rules('[horizon]\nstart_date = 2026-03-02\ndays = 14\n[rest]\nmin_rest_hours = 11\n'
                    '[weights]\nfairness_weekend = 0\n[coverage]\nmode = "soft"\n')
    assert r.start_date == dt.date(2026, 3, 2) and r.days == 14 and r.min_rest_hours == 11.0
    assert r.weights.fairness_weekend == 0 and r.weights.cost == 1.0 and r.coverage_mode == "soft"
    assert parse_rules('[horizon]\nstart_date = "2026-03-02"\n').start_date == dt.date(2026, 3, 2)
    assert parse_rules("") == Rules()


@pytest.mark.parametrize("text,msg", [
    ("[horizon]\nstrat_date = 2026-01-01\n", "unknown key horizon.strat_date"),
    ("[shift]\nmin_hours = 3\n", "unknown section"),
    ("[weights]\nspeed = 1\n", "unknown key"),
    ("[weights]\ncost = -1\n", ">= 0"),
    ("[rest]\nmax_consecutive_days = 4.5\n", "whole number"),
    ("[rest]\nmin_rest_hours = true\n", "must be a number"),
    ("[shifts]\nmin_hours = 3.25\n", "multiple of 0.5"),
    ("[shifts]\nmin_hours = 9\n", "above shifts.max_hours"),
    ("[coverage]\nmode = \"maybe\"\n", "coverage.mode"),
    ("[horizon]\ndays = 0\n", "between 1 and 28"),
    ("[horizon\n", "rules.toml"),
])
def test_rules_errors(text, msg):
    with pytest.raises(SchedError, match=msg):
        parse_rules(text)


def test_rules_file_with_bom(tmp_path):
    p = write(tmp_path, "rules.toml", "﻿[horizon]\ndays = 3\n")
    assert load_rules(p).days == 3


def test_schedule_round_trip_long_and_wide(tmp_path):
    inst = load_instance(Path(__file__).parent.parent / "examples" / "cafe")
    sched = {("B01", 0): inst.shift(14, 30, "lead"), ("C01", 1): inst.shift(16, 24, "cashier")}
    rows = to_rows(inst, sched)
    write_shifts_csv(tmp_path / "shifts.csv", rows)
    write_schedule_csv(tmp_path / "schedule.csv", inst, rows)
    assert read_schedule(tmp_path / "shifts.csv") == rows
    assert sorted(read_schedule(tmp_path / "schedule.csv"), key=str) == sorted(rows, key=str)


def test_schedule_file_errors(tmp_path):
    with pytest.raises(SchedError, match="not a schedule"):
        read_schedule(write(tmp_path, "x.csv", "a,b\n1,2\n"))
    bad = "staff_id,name,mon 2026-01-05\nB01,X,whenever\n"
    with pytest.raises(SchedError, match="cannot read cell"):
        read_schedule(write(tmp_path, "s.csv", bad))
    half = "staff_id,date,start,end,role,break_start,break_end\nB01,2026-01-05,07:00,15:00,lead,11:00,\n"
    with pytest.raises(SchedError, match="both be set"):
        read_schedule(write(tmp_path, "h.csv", half))
