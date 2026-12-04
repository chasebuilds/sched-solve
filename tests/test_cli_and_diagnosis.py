"""End-to-end CLI, infeasible instances, explanations, report and the optional CP-SAT baseline."""

import datetime as dt
import re

import pytest
from conftest import MON, flat_demand, make, staff

from sched_solve import checker, generate, report
from sched_solve.cli import main
from sched_solve.explain import explain, resolve_day
from sched_solve.fileio import write_demand_csv, write_rules_toml, write_staff_csv
from sched_solve.model import Rules, SchedError
from sched_solve.solver import diagnose, exact, solve
from sched_solve.solver.cpsat import available


def test_infeasible_instance_gives_diagnosis_not_crash():
    inst = make([staff("A"), staff("B", roles=("back",))], demand=flat_demand(7, "08:00", "12:00", n=3))
    pre = diagnose(inst)
    assert pre and "needs 3, only 1 qualified staff are available" in pre[0]
    res = solve(inst, iterations=2000)
    assert res.status == "infeasible"
    assert any(line.startswith("unmet:") for line in res.diagnosis)
    assert not [v for v in res.violations if v.hard and v.code != "COVERAGE"]


def test_everyone_on_time_off_is_diagnosed():
    inst = make([staff("A", off=[MON + dt.timedelta(days=i) for i in range(7)])])
    res = solve(inst, iterations=500)
    assert res.status == "infeasible" and not res.schedule
    assert "only 0 qualified" in res.diagnosis[0]


def test_soft_coverage_mode_is_feasible_with_penalty():
    inst = make([staff("A")], demand=flat_demand(7, "08:00", "12:00", n=2), coverage_mode="soft")
    res = solve(inst, iterations=1000)
    assert res.status == "feasible" and res.breakdown.under_slots > 0


def test_explain_names_binding_constraints():
    inst = make([staff("A", off=[MON + dt.timedelta(days=2)]), staff("B", max_h=8)])
    sched = {("A", 0): inst.shift(28, 44, "front"), ("B", 0): inst.shift(12, 28, "front")}
    off = explain(inst, sched, "A", 2)
    assert off.binding == [("TIME_OFF", 1)] and "time off" in off.lines[0]
    rest = explain(inst, sched, "A", 1)  # A closed at 22:00 Monday
    assert "REST" in dict(rest.binding)
    capped = explain(inst, sched, "B", 3)  # B already has 7.5 paid hours of an 8 h cap
    assert dict(capped.binding).get("WEEKLY_HOURS") == capped.candidates
    on = explain(inst, sched, "A", 0)
    assert on.scheduled and "14:00-22:00" in on.lines[0]
    with pytest.raises(SchedError):
        explain(inst, sched, "nobody", 0)


def test_resolve_day():
    inst = make([staff("A")])
    assert resolve_day(inst, "wed") == 2 and resolve_day(inst, "2026-01-11") == 6 and resolve_day(inst, "3") == 3
    with pytest.raises(SchedError):
        resolve_day(inst, "2027-01-01")


def test_report_is_self_contained():
    inst = generate.instance(6, 1, seed=1)
    res = solve(inst, iterations=3000)
    page = report.build(inst, res.schedule, title="Test shop", stats=res.stats)
    assert page.startswith("<!doctype html>")
    assert "<svg" in page and 'class="heat"' in page and 'class="gantt"' in page
    assert not re.search(r"<script[^>]+src=", page)
    assert not re.search(r"<link[^>]+href=", page)
    assert "http://" not in page and "https://" not in page
    assert "backdrop-filter" in page and 'class="dock glass"' in page
    assert chr(0x2014) not in page


def test_cli_end_to_end(tmp_path, capsys):
    shop = tmp_path / "shop"
    assert main(["generate", "--out", str(shop), "--staff", "6", "--seed", "2"]) == 0
    out = tmp_path / "out"
    code = main(["solve", "-i", str(shop), "-o", str(out), "--iterations", "3000", "--seed", "3"])
    assert code in (0, 3)
    for f in ("schedule.csv", "shifts.csv", "report.html"):
        assert (out / f).exists()
    assert len(list((out / "ics").glob("*.ics"))) == 6
    assert main(["check", "-i", str(shop), str(out / "shifts.csv")]) == (0 if code == 0 else 1)
    assert main(["check", "-i", str(shop), str(out / "schedule.csv")]) == (0 if code == 0 else 1)
    assert main(["explain", "-i", str(shop), str(out / "shifts.csv"), "S01", "tue"]) == 0
    assert main(["ics", "-i", str(shop), str(out / "shifts.csv"), "-o", str(tmp_path / "cal")]) == 0
    text = capsys.readouterr().out
    assert "status:" in text and "S01" not in text.split("status:")[0]


def test_cli_check_flags_bad_schedule(tmp_path, capsys):
    shop = tmp_path / "shop"
    main(["generate", "--out", str(shop), "--staff", "5"])
    bad = tmp_path / "bad.csv"
    bad.write_text("staff_id,date,start,end,role\nS01,2026-01-05,02:00,03:00,nope\nZZ,2026-01-05,08:00,12:00,barista\n")
    assert main(["check", "-i", str(shop), str(bad)]) == 1
    out = capsys.readouterr().out
    for code in ("ROLE", "MIN_LENGTH", "UNKNOWN_STAFF", "COVERAGE"):
        assert code in out


def test_cli_input_errors_exit_2(tmp_path, capsys):
    assert main(["solve", "-i", str(tmp_path / "missing")]) == 2
    shop = tmp_path / "shop"
    shop.mkdir()
    write_staff_csv(shop / "staff.csv", [staff("A")])
    write_demand_csv(shop / "demand.csv", [("mon", 480, 720, "front", 1)])
    (shop / "rules.toml").write_text("[horizon]\ndays = 99\n")
    assert main(["solve", "-i", str(shop)]) == 2
    assert "between 1 and 28" in capsys.readouterr().err


def test_cli_infeasible_exit_code(tmp_path):
    shop = tmp_path / "shop"
    shop.mkdir()
    write_staff_csv(shop / "staff.csv", [staff("A")])
    write_demand_csv(shop / "demand.csv", [("mon", 480, 720, "front", 4)])
    write_rules_toml(shop / "rules.toml", Rules(iterations=500))
    assert main(["solve", "-i", str(shop), "-o", str(tmp_path / "o")]) == 3
    assert (tmp_path / "o" / "report.html").exists()


@pytest.mark.skipif(not available(), reason="OR-Tools not installed")
@pytest.mark.parametrize("seed", [1, 2])
def test_cpsat_matches_exact_on_tiny(seed):
    from sched_solve.solver.cpsat import solve_cpsat

    inst = generate.tiny(4, 3, seed, roles=2)
    _, opt = exact(inst)
    cp = solve_cpsat(inst, time_limit=20, workers=2)
    assert cp["status"] == "OPTIMAL"
    assert cp["objective"] == pytest.approx(opt, abs=1e-6)
    hard = [v for v in checker.check(inst, report.to_rows(inst, cp["schedule"])) if v.hard and v.code != "COVERAGE"]
    assert not hard
