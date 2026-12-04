"""Command line: solve, check, generate, bench, explain, ics."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, checker, generate, ics, report
from .explain import explain, resolve_day
from .fileio import (
    load_demand,
    load_instance,
    load_rules,
    load_staff,
    read_schedule,
    write_schedule_csv,
    write_shifts_csv,
)
from .model import Instance, SchedError, from_rows, to_rows

EXIT_OK, EXIT_VIOLATIONS, EXIT_INPUT, EXIT_INFEASIBLE = 0, 1, 2, 3


def _instance(args) -> Instance:
    folder = Path(args.instance) if args.instance else None
    if folder and not folder.is_dir():
        raise SchedError(f"instance folder not found: {folder}")
    staff = Path(args.staff) if args.staff else folder / "staff.csv" if folder else None
    demand = Path(args.demand) if args.demand else folder / "demand.csv" if folder else None
    rules = Path(args.rules) if args.rules else folder / "rules.toml" if folder else None
    if not (staff and demand and rules):
        raise SchedError("give --instance DIR or all of --staff, --demand and --rules")
    if folder and not (args.staff or args.demand or args.rules):
        return load_instance(folder)
    r = load_rules(rules)
    return Instance(load_staff(staff), load_demand(demand, r), r)


def _add_instance_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--instance", "-i", help="folder with staff.csv, demand.csv and rules.toml")
    p.add_argument("--staff", help="staff.csv (overrides the folder)")
    p.add_argument("--demand", help="demand.csv (overrides the folder)")
    p.add_argument("--rules", help="rules.toml (overrides the folder)")


def cmd_solve(args) -> int:
    from .solver import solve

    inst = _instance(args)
    warm = from_rows(inst, read_schedule(args.warm)) if args.warm else None
    res = solve(inst, seed=args.seed, iterations=args.iterations, warm=warm)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = to_rows(inst, res.schedule)
    write_schedule_csv(out / "schedule.csv", inst, rows)
    write_shifts_csv(out / "shifts.csv", rows)
    ics.write_all(inst, rows, out / "ics")
    title = args.title or f"{Path(args.instance).name if args.instance else 'Shop'} schedule"
    page = report.build(inst, res.schedule, title=title, status=res.status, diagnosis=res.diagnosis,
                        stats={**res.stats, "seconds": round(res.seconds, 2)}, breakdown=res.breakdown)
    report.write(out / "report.html", page)
    b = res.breakdown
    print(f"status: {res.status}  objective {b.total:.2f}  cost {b.wages + b.overtime:.2f}  "
          f"under {b.under_slots / 2:g} h  over {b.over_slots / 2:g} h  "
          f"fairness {b.weekend_var:.2f}/{b.closing_var:.2f}  {res.seconds:.1f}s")
    print(f"wrote {out / 'schedule.csv'}, shifts.csv, report.html, ics/ ({len(inst.staff)} calendars)")
    if res.diagnosis:
        print("diagnosis:")
        for line in res.diagnosis:
            print("  " + line)
    return EXIT_OK if res.status == "feasible" else EXIT_INFEASIBLE


def cmd_check(args) -> int:
    inst = _instance(args)
    rows = read_schedule(args.schedule)
    vs = checker.check(inst, rows)
    hard = checker.hard_violations(vs)
    for v in vs:
        print(("HARD " if v.hard else "soft ") + str(v))
    print(f"{len(hard)} hard violation(s), {len(vs) - len(hard)} soft finding(s) in {len(rows)} shifts")
    return EXIT_VIOLATIONS if hard else EXIT_OK


def cmd_generate(args) -> int:
    path = generate.write(args.out, args.staff_count, args.weeks, args.seed, args.shop)
    print(f"wrote {path / 'staff.csv'}, demand.csv, rules.toml ({args.staff_count} staff, {args.weeks} week(s))")
    return EXIT_OK


def cmd_bench(args) -> int:
    from . import bench

    text = bench.run(seed=args.seed, cpsat_limit=args.cpsat_limit, use_cpsat=not args.no_cpsat)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(text)
    return EXIT_OK


def cmd_explain(args) -> int:
    inst = _instance(args)
    sched = from_rows(inst, read_schedule(args.schedule))
    days = range(inst.days) if args.day is None else [resolve_day(inst, args.day)]
    for d in days:
        for line in explain(inst, sched, args.staff_id, d).lines:
            print(line)
    return EXIT_OK


def cmd_ics(args) -> int:
    inst = _instance(args)
    rows = read_schedule(args.schedule)
    paths = ics.write_all(inst, rows, args.out)
    print(f"wrote {len(paths)} calendar(s) to {args.out}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sched-solve", description="Staff shift scheduler with its own solver.")
    p.add_argument("--version", action="version", version=f"sched-solve {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("solve", help="build a schedule and write CSV, ICS and the HTML report")
    _add_instance_args(s)
    s.add_argument("--out", "-o", default="out", help="output folder (default: out)")
    s.add_argument("--seed", type=int, help="random seed (default: rules.toml)")
    s.add_argument("--iterations", type=int, help="LAHC iterations (default: rules.toml)")
    s.add_argument("--warm", help="start from an existing schedule file (repaired first)")
    s.add_argument("--title", help="report title")
    s.set_defaults(func=cmd_solve)

    c = sub.add_parser("check", help="check a schedule against every rule")
    _add_instance_args(c)
    c.add_argument("schedule", help="shifts.csv or schedule.csv")
    c.set_defaults(func=cmd_check)

    g = sub.add_parser("generate", help="write a synthetic shop")
    g.add_argument("--out", "-o", required=True)
    g.add_argument("--staff", dest="staff_count", type=int, default=8)
    g.add_argument("--weeks", type=int, default=1, choices=[1, 2, 3, 4])
    g.add_argument("--seed", type=int, default=1)
    g.add_argument("--shop", choices=sorted(generate.SHOPS), default="cafe")
    g.set_defaults(func=cmd_generate)

    b = sub.add_parser("bench", help="run the benchmark suite")
    b.add_argument("--out", help="write markdown here (default: print)")
    b.add_argument("--seed", type=int, default=1)
    b.add_argument("--cpsat-limit", type=float, default=20.0)
    b.add_argument("--no-cpsat", action="store_true")
    b.set_defaults(func=cmd_bench)

    e = sub.add_parser("explain", help="why is a person (not) scheduled on a day")
    _add_instance_args(e)
    e.add_argument("schedule")
    e.add_argument("staff_id")
    e.add_argument("day", nargs="?", help="mon..sun (first match), YYYY-MM-DD or day index; omit for all")
    e.set_defaults(func=cmd_explain)

    x = sub.add_parser("ics", help="export one .ics calendar per staff member")
    _add_instance_args(x)
    x.add_argument("schedule")
    x.add_argument("--out", "-o", default="ics")
    x.set_defaults(func=cmd_ics)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except SchedError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_INPUT


if __name__ == "__main__":
    raise SystemExit(main())
