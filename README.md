# sched-solve

A staff shift scheduler for a small shop (cafe, retail store, clinic front desk). You give it
who works there, how many people each role needs per half hour, and your rules. It builds a
weekly schedule with its own solver, checks it with an independent checker, explains why a
person is or is not on shift, and writes CSV, one calendar per person and a self-contained HTML
report.

The core is plain Python (stdlib only). OR-Tools CP-SAT is an optional extra used only as a
baseline to compare against.

![Week grid from the HTML report: coverage heat and shifts by person](docs/report-week.png)

| | |
|---|---|
| ![Overview tiles and objective breakdown](docs/report-overview.png) | ![Violations panel and "why not scheduled" explorer](docs/report-why.png) |

## Install

```bash
pip install -e .              # core, no dependencies
pip install -e ".[dev]"       # + pytest and ruff
pip install -e ".[cpsat]"     # + OR-Tools for the CP-SAT baseline (optional)
```

Python 3.11 or newer.

## Usage

```bash
# Solve the example cafe: writes schedule.csv, shifts.csv, report.html and ics/
sched-solve solve -i examples/cafe -o out/cafe

# Check any schedule (long shifts.csv or the wide schedule.csv) against every rule
sched-solve check -i examples/cafe out/cafe/shifts.csv

# Why is Orrin (B03) not on Monday? Lists the binding constraints
sched-solve explain -i examples/cafe out/cafe/shifts.csv B03 mon

# One .ics calendar per staff member
sched-solve ics -i examples/cafe out/cafe/shifts.csv -o out/cal

# A synthetic shop (cafe, retail or clinic), then the benchmark
sched-solve generate -o shops/retail12 --staff 12 --weeks 2 --shop retail
sched-solve bench --out eval/results.md
```

Exit codes: `0` ok, `1` the checked schedule breaks a hard rule, `2` bad input (the message
names the file and line), `3` solved but demand cannot be fully covered (outputs are still
written, with a diagnosis).

Instead of `-i DIR` you can pass `--staff`, `--demand` and `--rules` separately.

## Inputs

**staff.csv**

| column | meaning |
|---|---|
| `id`, `name` | unique id, display name |
| `roles` | `barista\|cashier`; the roles this person is qualified for |
| `min_hours`, `max_hours` | per week; max is hard, min is a soft target |
| `hourly_cost` | used for the cost term |
| `mon` ... `sun` | availability: `all`, `-` (not available) or windows like `07:00-12:00\|16:00-21:00`. A missing column means `all` |
| `time_off` | dates or ranges: `2026-01-07\|2026-01-09..2026-01-11` |
| `prefers` | `morning`, `midday`, `evening` or empty |
| `avoid_closing` | `yes`/`no` |
| `minor` | `yes`/`no`; minors get the example hour caps from `[minors]` |

**demand.csv**: `day,start,end,role,required`. `day` is a weekday (`mon`) that repeats every
week, or an ISO date that replaces the weekday rows for that date and role. Times are on the
30-minute grid; `24:00` is allowed. Lines starting with `#` are comments.

**rules.toml**: see [examples/cafe/rules.toml](examples/cafe/rules.toml). Sections:
`[horizon]` (start date, days), `[shifts]` (min/max length, length step), `[rest]` (minimum rest,
so no "clopening", and max consecutive days), `[breaks]` (a break of N minutes on shifts longer
than H hours), `[hours]` (weekly cap, overtime threshold and multiplier), `[minors]` (daily and
weekly caps), `[coverage]` (`hard` or `soft`), `[weights]` and `[solver]`. Unknown keys are
errors, so a typo cannot silently fall back to a default.

The overtime threshold of 40 hours and every other number are **configurable examples, not
legal advice**. Labor rules differ by place and by contract; set them for your own case.

## The model

Time is split into 30-minute slots. A **shift** is one start and one length on that grid, for
one role, on one day, inside the span of the day where the shop has demand. Shifts longer than
the break threshold get an unpaid break placed in the middle.

**Candidate shifts** are generated from demand: every start between the first and last
demanded slot of the day, and every length from the minimum to the maximum in steps of
`length_step_minutes`. The solver only places shifts that pass the single-day rules for that
person (role, availability, time off, minors' daily cap).

**Hard constraints** (never broken by the solver; checked by the independent checker):

- coverage: staffed headcount per role per slot meets demand (in `hard` mode)
- availability windows and time-off dates
- role qualification
- minimum rest between consecutive shifts, maximum consecutive days
- minimum and maximum shift length, breaks over N hours
- weekly hours: the lower of the person's max, the shop max and (for minors) the minors cap
- at most one shift per person per day, inside the open span

**Soft objective** (lower is better), one shared definition in `objective.py`:

```
total = cost x (wages + overtime premium)
      + preference x shifts outside the preferred period
      + avoid_closing x closing shifts for people who asked to avoid them
      + min_hours x hours short of the weekly minimum
      + fairness_weekend x variance(weekend days per person)
      + fairness_closing x variance(closing shifts per person)
      + under_coverage x missing staff-slots + over_coverage x extra staff-slots
```

Coverage is also inside the objective with a large weight, so the search can pass through
under-covered states and still be pushed back to full coverage. If full coverage is impossible
the result is reported as infeasible with a diagnosis instead of crashing.

## The solver

All in `src/sched_solve/solver/`, no external solver.

1. **Diagnosis first.** Before solving, every demanded slot is compared with the number of
   qualified, available people. Any slot where demand is above that upper bound is reported as
   "needs 3, only 2 qualified staff are available".
2. **Greedy construction, most-constrained block first.** Under-covered runs of slots are
   ranked by how few people could still take them. For the tightest run, candidate shifts are
   scored by covered gap minus cost, and the best one that passes the hard checks is placed.
3. **Complete check and repair.** Every person is re-checked; any shift that breaks a hard rule
   is removed (this matters for warm starts from an edited schedule with `--warm`).
4. **Late-acceptance hill climbing** with moves: reassign a staff-day, swap two people's shifts
   on a day, move a shift in time or to another day, resize, split a shift between two people,
   merge two overlapping shifts, reassign a block (cover an open slot), and an ejection chain
   (relocate a shift, then patch the hole it left). Every move is applied, checked against the
   hard rules for the people it touched, and reverted at once if it breaks one. Objective deltas
   are incremental. After long stalls the search restarts from the best schedule with a
   ruin-and-recreate kick (clear one person's week or one day, refill greedily).
5. **Polish**: first-improvement descent over every (person, day, option).
6. **Independent check** of the final schedule. The solver raises if the checker disagrees.

Everything is driven by one `random.Random(seed)`, so the same seed and iteration count give the
same schedule.

**Exact baseline** (`solver/exact.py`): for tiny instances (a few staff, two or three days) it
enumerates every per-person plan, keeps the ones the independent checker accepts, and brute
forces the combination with pruning. The tests require the heuristic to hit that optimum.

**CP-SAT baseline** (`solver/cpsat.py`, optional): the same candidates, hard rules and
objective as a CP-SAT model (the fairness variance via product constraints). Its schedule is
re-scored with the shared objective so both solvers are measured the same way.

## How it is verified

- `checker.py` is the test oracle. It works on dates and minutes with `datetime` arithmetic and
  shares no code with the solver's slot-based checks. A property test generates random schedules
  and requires the solver's own checks and the checker to agree on every person.
- One hand-built checker test per rule (role, availability, time off, open hours, length, break,
  rest, consecutive days, weekly cap, shop cap, minors day and week, coverage hard and soft).
- Every move type is run hundreds of times: kept moves must leave a schedule the checker
  accepts and an incremental objective equal to a full re-evaluation; rejected moves must leave
  the state untouched.
- The heuristic must equal the exact optimum on six tiny instances; CP-SAT must equal it too
  (skipped when OR-Tools is missing).
- Determinism, ICS validity (75-octet folding with UTF-8, CRLF only, DTSTART/DTEND, unique UIDs),
  CSV and TOML edge cases, infeasible inputs and every CLI command end to end.

```bash
python -m pytest -q
python -m ruff check .
```

## Benchmark

From `sched-solve bench` (full table and settings in [eval/results.md](eval/results.md)).
**All instances are synthetic**: generated cafes with invented staff, not real shop data.

### Tiny instances: gap to the exact optimum

| instance | exact objective | own objective | gap | own time |
|---|---:|---:|---:|---:|
| 3 staff x 2 days (seed 1) | 892.28 | 892.28 | +0.0% | 1.12 s |
| 3 staff x 3 days (seed 2) | 605.78 | 605.78 | +0.0% | 1.45 s |
| 4 staff x 3 days (seed 3) | 841.00 | 841.00 | +0.0% | 1.12 s |
| 4 staff x 3 days (seed 4) | 761.50 | 761.50 | +0.0% | 1.17 s |

### Generated shops

| staff x weeks | status | coverage | cost | fairness (wkd/close var) | own objective | own time | CP-SAT objective | CP-SAT status | CP-SAT time | gap to CP-SAT |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---:|
| 5 x 1 | feasible | 100.0% | 1,695 | 0.16 / 0.24 | 2,050 | 5.3 s | 2,014 | FEASIBLE | 20.2 s | +1.8% |
| 5 x 2 | feasible | 100.0% | 3,446 | 0.24 / 0.16 | 4,095 | 6.6 s | 4,074 | FEASIBLE | 20.3 s | +0.5% |
| 12 x 1 | feasible | 100.0% | 2,826 | 0.69 / 1.64 | 3,364 | 5.0 s | 3,348 | FEASIBLE | 20.3 s | +0.5% |
| 12 x 2 | feasible | 100.0% | 5,809 | 1.74 / 2.39 | 7,640 | 7.4 s | 6,871 | FEASIBLE | 20.6 s | +11.2% |
| 25 x 1 | feasible | 100.0% | 8,386 | 0.67 / 1.42 | 10,066 | 7.3 s | 124,654 | FEASIBLE | 21.3 s | -91.9% |
| 25 x 2 | feasible | 100.0% | 16,470 | 1.47 / 3.11 | 19,253 | 15.5 s | 620,384 | FEASIBLE | 21.6 s | -96.9% |

A positive gap means the own solver's objective is higher (worse) than the reference.
CP-SAT FEASIBLE means it hit the time limit without proving optimality.
CP-SAT runs with 4 workers are not deterministic; its numbers move a little between runs.
At 25 staff the 20 s limit is too short for CP-SAT to close the coverage gaps, so its objective
is dominated by under-coverage penalties there; a longer limit would narrow that gap.

Short version: the own solver matches the exact optimum on every tiny instance, is within
2% of CP-SAT (20 s) on the small shops and 11% behind on 12 staff over two weeks, and finds
fully covered schedules at 25 staff where CP-SAT with a 20 s limit does not.

## Outputs

- `schedule.csv`: one row per person, one column per date, weekly hours at the end.
- `shifts.csv`: one row per shift (`staff_id,date,start,end,role,break_start,break_end`); the
  format `check`, `explain`, `ics` and `--warm` read.
- `ics/<id>.ics`: one RFC 5545 calendar per person, floating local times, CRLF line endings,
  lines folded at 75 octets.
- `report.html`: a single file with inline CSS, SVG and JS (no network). Views: overview, week
  grid with coverage heat and shifts per person, hours table, fairness charts, and violations
  with a "why is this person not scheduled" explorer for every person and day.

## Limits

- **Single location**, one shift per person per day, no overnight shifts.
- **No labor-law database.** The rules are user-configured examples, not legal advice.
- **No shift bidding**, swaps between employees or approval workflow.
- Heuristic, not a proof of optimality beyond the tiny instances the exact baseline can handle.
- The benchmark instances are synthetic and small (up to 25 staff, two weeks).

## Layout

```
src/sched_solve/
  model.py       staff, rules, shifts, instance
  fileio.py      CSV/TOML parsing and schedule files
  objective.py   the soft objective (shared definition)
  checker.py     independent constraint checker (test oracle)
  explain.py     "why is X not scheduled on day D"
  solver/        state + incremental checks, moves, greedy/LAHC, exact, CP-SAT
  ics.py         calendar export
  report.py      HTML report
  generate.py    synthetic shops
  bench.py       benchmark
  cli.py         command line
examples/cafe/   a hand-written example shop
eval/results.md  benchmark output
```

## Related projects

- [payroll-check](https://github.com/chasebuilds/payroll-check): checks the pay that the scheduled hours turn into: overtime, regular rate, rounding and breaks.
- [sla-calc](https://github.com/chasebuilds/sla-calc): business-hours SLA clocks for support tickets, same calendar ideas applied to response times.
- [erlang-staff](https://github.com/chasebuilds/erlang-staff): contact-center staffing with Erlang C and Erlang A
- [pto-ledger](https://github.com/chasebuilds/pto-ledger): PTO and leave accrual engine with explained ledger lines
- [oncall-rot](https://github.com/chasebuilds/oncall-rot): on-call rotation planner with fairness balancing and ICS export
- [route-opt](https://github.com/chasebuilds/route-opt): multi-vehicle routing with capacity and time windows
- [shift-swap](https://github.com/chasebuilds/shift-swap): shift swap and pickup rules engine
- [deliv-sched](https://github.com/chasebuilds/deliv-sched): dock door and delivery appointment scheduler

## License

MIT, see [LICENSE](LICENSE).
