"""Self-contained frosted-glass HTML report: inline CSS, inline SVG, inline JS, no network."""

from __future__ import annotations

import html
import json
from pathlib import Path

from . import checker
from .explain import explain, explain_gap
from .model import SLOT_MIN, WEEKDAYS, Instance, Schedule, slot_time, to_rows
from .objective import Breakdown, coverage, evaluate, is_closing, period

SHORT = {"TIME_OFF": "time off", "AVAILABILITY": "unavailable", "REST": "rest", "WEEKLY_HOURS": "hour cap",
         "CONSECUTIVE": "days in a row", "MINOR_WEEK": "minor cap", "MINOR_DAY": "minor cap", "ROLE": "role"}
ROLE_COLORS = ["var(--r1)", "var(--r2)", "var(--r3)", "var(--r4)", "var(--r5)"]


def _heat_svg(inst: Instance, sched: Schedule, lo: int, hi: int) -> str:
    cov = coverage(inst, sched)
    cw, ch, left, top = 22, 26, 92, 26
    width = left + (hi - lo) * cw + 4
    height = top + inst.days * ch + 4
    parts = [f'<svg class="heat" viewBox="0 0 {width} {height}" role="img" '
             f'aria-label="Coverage by day and half hour">']
    for t in range(lo, hi + 1):
        if t % 2 == 0:
            x = left + (t - lo) * cw
            parts.append(f'<line x1="{x}" y1="{top - 4}" x2="{x}" y2="{height - 4}" class="gl"/>')
            if t < hi:
                parts.append(f'<text x="{x + 2}" y="{top - 9}" class="ax">{t // 2:02d}</text>')
    for d in range(inst.days):
        y = top + d * ch
        date = inst.dates[d]
        parts.append(f'<text x="0" y="{y + ch * .66:.1f}" class="dl">{WEEKDAYS[date.weekday()].title()} '
                     f'{date.strftime("%d %b")}</text>')
        for t in range(lo, hi):
            need = sum(inst.req(d, r)[t] for r in inst.roles)
            have = sum(cov[(d, r)][t] for r in inst.roles if (d, r) in cov)
            if need == 0 and have == 0:
                cls, op = "c-closed", 1
            elif have < need:
                cls, op = "c-under", min(1, .45 + .25 * (need - have))
            elif have == need:
                cls, op = "c-ok", .8
            else:
                cls, op = "c-over", min(1, .35 + .2 * (have - need))
            x = left + (t - lo) * cw
            parts.append(f'<rect x="{x + 1}" y="{y + 1}" width="{cw - 2}" height="{ch - 2}" rx="5" '
                         f'class="{cls}" style="opacity:{op:.2f}" data-h="{d}:{t}" tabindex="-1"/>')
    parts.append("</svg>")
    return "".join(parts)


def _gantt_svg(inst: Instance, sched: Schedule, lo: int, hi: int, roles: list[str]) -> str:
    colw, rowh, left, top = 96, 24, 150, 22
    span = max(1, hi - lo)
    width = left + inst.days * colw + 4
    height = top + len(inst.staff) * rowh + 4
    parts = [f'<svg class="gantt" viewBox="0 0 {width} {height}" role="img" aria-label="Shifts per staff member">']
    for d in range(inst.days):
        x = left + d * colw
        date = inst.dates[d]
        cls = "wkend" if inst.is_weekend(d) else "wkday"
        parts.append(f'<rect x="{x + 2}" y="{top - 2}" width="{colw - 4}" height="{height - top}" rx="6" class="{cls}"/>')
        parts.append(f'<text x="{x + colw / 2}" y="{top - 8}" class="ax" text-anchor="middle">'
                     f'{WEEKDAYS[date.weekday()].title()} {date.day}</text>')
    for i, st in enumerate(inst.staff):
        y = top + i * rowh
        parts.append(f'<text x="0" y="{y + rowh * .68:.1f}" class="dl">{html.escape(st.name)}</text>')
        for d in range(inst.days):
            sh = sched.get((st.id, d))
            if sh is None:
                continue
            x0 = left + d * colw + 4
            scale = (colw - 8) / span
            color = ROLE_COLORS[roles.index(sh.role) % len(ROLE_COLORS)] if sh.role in roles else "var(--ink-2)"
            bx = x0 + (sh.start - lo) * scale
            bw = max(3, (sh.end - sh.start) * scale)
            parts.append(f'<rect x="{bx:.1f}" y="{y + 5}" width="{bw:.1f}" height="{rowh - 10}" rx="4" '
                         f'style="fill:{color}" data-g="{i}:{d}"/>')
            if sh.brk_start is not None:
                parts.append(f'<rect x="{x0 + (sh.brk_start - lo) * scale:.1f}" y="{y + 5}" '
                             f'width="{(sh.brk_end - sh.brk_start) * scale:.1f}" height="{rowh - 10}" class="brk"/>')
    parts.append("</svg>")
    return "".join(parts)


def build(inst: Instance, sched: Schedule, *, title: str = "Shift schedule", status: str = "",
          diagnosis: list[str] | None = None, stats: dict | None = None,
          breakdown: Breakdown | None = None, explain_limit: int = 400) -> str:
    bd = breakdown or evaluate(inst, sched)
    rows = to_rows(inst, sched)
    violations = checker.check(inst, rows)
    status = status or ("infeasible" if checker.hard_violations(violations) else "feasible")
    lo = min(o for o in inst.open) if any(c for c in inst.close) else 16
    hi = max(inst.close) if any(inst.close) else 40
    roles = inst.roles
    cov = coverage(inst, sched)
    need_total = sum(sum(v) for v in inst.demand.values())
    met = sum(min(cov[k][t], v[t]) for k, v in inst.demand.items() for t in range(len(v)))
    staff_rows = []
    for st in inst.staff:
        hours = [0.0] * inst.weeks
        wk = cl = n = 0
        cost = 0.0
        for d in range(inst.days):
            sh = sched.get((st.id, d))
            if sh is None:
                continue
            n += 1
            hours[d // 7] += sh.paid * SLOT_MIN / 60
            wk += inst.is_weekend(d)
            cl += is_closing(inst, d, sh)
        for h in hours:
            r = inst.rules
            cost += h * st.hourly_cost + max(0, h - r.overtime_threshold_hours) * st.hourly_cost * (r.overtime_multiplier - 1)
        pref_ok = sum(1 for d in range(inst.days) if (sh := sched.get((st.id, d))) and st.prefers
                      and period(sh) == st.prefers)
        staff_rows.append({
            "id": st.id, "name": st.name, "roles": sorted(st.roles), "hours": hours, "shifts": n,
            "min": st.min_hours, "cap": inst.weekly_cap_hours(st), "cost": round(cost, 2),
            "wk": wk, "cl": cl, "prefers": st.prefers, "pref_ok": pref_ok, "avoid": st.avoid_closing,
            "minor": st.minor,
        })
    gantt = {}
    for i, st in enumerate(inst.staff):
        for d in range(inst.days):
            sh = sched.get((st.id, d))
            if sh:
                gantt[f"{i}:{d}"] = {"n": st.name, "date": inst.dates[d].strftime("%a %d %b"),
                                     "t": f"{slot_time(sh.start)}-{slot_time(sh.end)}", "role": sh.role,
                                     "brk": f"{slot_time(sh.brk_start)}-{slot_time(sh.brk_end)}" if sh.brk_start is not None else "",
                                     "paid": sh.paid / 2}
    heat = {}
    for d in range(inst.days):
        for t in range(lo, hi):
            heat[f"{d}:{t}"] = {
                "date": inst.dates[d].strftime("%a %d %b"), "t": f"{slot_time(t)}-{slot_time(t + 1)}",
                "roles": [[r, inst.req(d, r)[t], cov[(d, r)][t]] for r in roles
                          if inst.req(d, r)[t] or cov[(d, r)][t]],
            }
    why, short = {}, {}
    budget = explain_limit
    for d in range(inst.days):
        for st in inst.staff:
            key = f"{st.id}|{d}"
            if (st.id, d) in sched:
                sh = sched[(st.id, d)]
                why[key] = explain(inst, sched, st.id, d, with_cost=False).lines
                short[key] = ["on", f"{slot_time(sh.start)}-{slot_time(sh.end)}"]
            elif budget > 0:
                ex = explain(inst, sched, st.id, d, with_cost=False)
                why[key] = ex.lines
                if ex.feasible:
                    short[key] = ["free", "free"]
                elif ex.binding:
                    short[key] = ["off", SHORT.get(ex.binding[0][0], ex.binding[0][0].lower())]
                else:
                    short[key] = ["off", "no demand"]
                budget -= 1
            else:
                why[key] = ["Not explained in this report (limit reached); run `sched-solve explain`."]
                short[key] = ["off", "?"]
    gaps = [explain_gap(inst, sched, g) for g in checker.coverage_gaps(inst, rows)[:12]]
    data = {
        "title": title, "status": status, "dates": [d.isoformat() for d in inst.dates],
        "days": [inst.dates[d].strftime("%a %d %b") for d in range(inst.days)],
        "weeks": inst.weeks, "roles": roles, "bd": bd.as_dict(), "stats": _jsonable(stats or {}),
        "coverage_pct": round(100 * met / need_total, 1) if need_total else 100.0,
        "need_hours": need_total / 2, "staff": staff_rows, "heat": heat, "gantt": gantt,
        "violations": [{"code": v.code, "staff": v.staff, "date": v.date.isoformat() if v.date else "",
                        "msg": v.message, "hard": v.hard} for v in violations],
        "diagnosis": diagnosis or [], "why": why, "short": short, "gaps": gaps,
        "rules": {"rest": inst.rules.min_rest_hours, "consec": inst.rules.max_consecutive_days,
                  "ot": inst.rules.overtime_threshold_hours, "maxw": inst.rules.max_weekly_hours,
                  "min": inst.rules.min_shift_hours, "max": inst.rules.max_shift_hours,
                  "brk_over": inst.rules.break_over_hours, "brk": inst.rules.break_minutes,
                  "minor_w": inst.rules.minor_max_hours_week, "mode": inst.rules.coverage_mode},
    }
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    page = TEMPLATE
    page = page.replace("__TITLE__", html.escape(title))
    page = page.replace("__HEAT__", _heat_svg(inst, sched, lo, hi))
    page = page.replace("__GANTT__", _gantt_svg(inst, sched, lo, hi, roles))
    page = page.replace("__LEGEND__", "".join(
        f'<span><i class="sw" style="--c:{ROLE_COLORS[i % len(ROLE_COLORS)]}"></i>{html.escape(r)}</span>'
        for i, r in enumerate(roles)))
    page = page.replace("__DATA__", blob)
    return page


def _jsonable(x):
    try:
        json.dumps(x)
        return x
    except TypeError:
        return {k: str(v) for k, v in x.items()}


def write(path: Path | str, page: str) -> None:
    Path(path).write_text(page, encoding="utf-8")


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root {
  --wall: #cdb9a3; --wall-2: #e9ddcf; --wood: #6b4a33; --wood-2: #8a6447; --floor: #b89a80; --glow: #fff6e6; --leaf: #6f7f52;
  --board: #2f3b33; --chalk: rgba(255,255,255,.55);
  --ink: #2a2019; --ink-2: rgba(42, 32, 25, .66); --ink-3: rgba(42, 32, 25, .40);
  --glass: rgba(255, 250, 244, .20); --glass-edge: rgba(255, 255, 255, .55); --card: rgba(255, 252, 248, .52); --card-hi: rgba(255, 255, 255, .78); --solidcard: rgba(255, 252, 248, .86);
  --shadow: rgba(70, 40, 20, .22);
  --me: #e2583a; --good: #1f9a72; --good-bg: rgba(31, 154, 114, .14); --bad: #c8452c; --bad-bg: rgba(226, 88, 58, .14); --warn: #a8670f; --warn-bg: rgba(200, 130, 20, .15);
  --solid: #2a2019; --solid-fg: #fbf5ee;
  --r1: #e2583a; --r2: #2f7f8f; --r3: #b08a1e; --r4: #6d5fb0; --r5: #3f8a4a;
  --f-ui: "Segoe UI", system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif;
  --f-num: ui-monospace, "Cascadia Mono", "SF Mono", Consolas, monospace;
  --r-lg: 28px; --r-md: 18px; --r-pill: 999px;
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {
  --wall: #2a1f19; --wall-2: #3b2c22; --wood: #1d140e; --wood-2: #33241a; --floor: #241a14; --glow: #ffb867; --leaf: #2f3a24; --board: #18201b;
  --ink: #f6ece2; --ink-2: rgba(246, 236, 226, .68); --ink-3: rgba(246, 236, 226, .40);
  --glass: rgba(34, 24, 18, .32); --glass-edge: rgba(255, 255, 255, .14); --card: rgba(48, 36, 28, .55); --card-hi: rgba(70, 54, 42, .75); --solidcard: rgba(40, 30, 23, .9);
  --shadow: rgba(0, 0, 0, .45); --me: #ff7a55; --good: #4fd1a1; --good-bg: rgba(79, 209, 161, .14); --bad: #ff8a6a; --bad-bg: rgba(255, 122, 85, .16); --warn: #f0b45a; --warn-bg: rgba(240, 180, 90, .15);
  --solid: #f6ece2; --solid-fg: #2a2019; --r2: #5cb8c8; --r3: #e0b84a; --r4: #a597f0; --r5: #6fc27b; color-scheme: dark } }
:root[data-theme="dark"] {
  --wall: #2a1f19; --wall-2: #3b2c22; --wood: #1d140e; --wood-2: #33241a; --floor: #241a14; --glow: #ffb867; --leaf: #2f3a24; --board: #18201b;
  --ink: #f6ece2; --ink-2: rgba(246, 236, 226, .68); --ink-3: rgba(246, 236, 226, .40);
  --glass: rgba(34, 24, 18, .32); --glass-edge: rgba(255, 255, 255, .14); --card: rgba(48, 36, 28, .55); --card-hi: rgba(70, 54, 42, .75); --solidcard: rgba(40, 30, 23, .9);
  --shadow: rgba(0, 0, 0, .45); --me: #ff7a55; --good: #4fd1a1; --good-bg: rgba(79, 209, 161, .14); --bad: #ff8a6a; --bad-bg: rgba(255, 122, 85, .16); --warn: #f0b45a; --warn-bg: rgba(240, 180, 90, .15);
  --solid: #f6ece2; --solid-fg: #2a2019; --r2: #5cb8c8; --r3: #e0b84a; --r4: #a597f0; --r5: #6fc27b; color-scheme: dark }

* { box-sizing: border-box }
html, body { min-height: 100%; margin: 0 }
body { background: var(--wall); color: var(--ink); font-family: var(--f-ui); font-size: 14px; line-height: 1.5; -webkit-font-smoothing: antialiased }
.num { font-family: var(--f-num); font-variant-numeric: tabular-nums; letter-spacing: -.02em }

/* Painted shop backdrop: wood panel, chalk menu board, wall clock, lamp glow, counter, plant. */
.room { position: fixed; inset: 0; z-index: 0; overflow: hidden;
  background: radial-gradient(60% 50% at 78% 18%, var(--glow), transparent 70%), linear-gradient(180deg, var(--wall-2) 0%, var(--wall) 62%, var(--floor) 62.2%, var(--floor) 100%) }
.room i { position: absolute; display: block }
.room .panel { left: 0; top: 0; width: 13%; height: 70%; background: repeating-linear-gradient(90deg, var(--wood) 0 18px, var(--wood-2) 18px 22px) }
.room .board { right: 7%; top: 9%; width: 28%; height: 34%; border-radius: 8px; border: 10px solid var(--wood);
  background: repeating-linear-gradient(180deg, transparent 0 26px, var(--chalk) 26px 28px, transparent 28px 34px) 24px 30px / 60% 80% no-repeat, var(--board) }
.room .clock { left: 30%; top: 8%; width: 110px; height: 110px; border-radius: 50%; border: 6px solid var(--wood);
  background: conic-gradient(from 0deg, transparent 0 88deg, var(--ink) 88deg 92deg, transparent 92deg 208deg, var(--ink) 208deg 211deg, transparent 211deg), var(--wall-2) }
.room .lamp { left: 22%; top: 20%; width: 180px; height: 180px; border-radius: 50%; background: radial-gradient(circle, var(--glow) 0%, transparent 65%) }
.room .counter { left: -2%; bottom: 6%; width: 46%; height: 24%; border-radius: 16px 16px 6px 6px; background: linear-gradient(180deg, var(--wood-2), var(--wood)) }
.room .plant { right: 2%; bottom: 14%; width: 120px; height: 240px; border-radius: 60px 60px 20px 20px; background: radial-gradient(ellipse at 50% 30%, var(--leaf), transparent 70%) }

.glass { background: var(--glass); -webkit-backdrop-filter: blur(26px) saturate(150%); backdrop-filter: blur(26px) saturate(150%);
  border: 1px solid var(--glass-edge); box-shadow: inset 0 1px 0 var(--glass-edge), 0 24px 60px -20px var(--shadow) }
.card { background: var(--card); border: 1px solid var(--glass-edge); border-radius: var(--r-md); box-shadow: inset 0 1px 0 var(--glass-edge);
  transition: transform .25s cubic-bezier(.2,.8,.2,1), background .25s }
.card.lift:hover { transform: translateY(-4px); background: var(--card-hi) }
.card.solid-read { background: var(--solidcard) }
.app { position: relative; z-index: 1; max-width: 1240px; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; padding: 18px 16px 110px }
.bar { display: flex; align-items: center; gap: 12px; padding: 7px 8px; border-radius: var(--r-pill) }
.who { display: flex; align-items: center; gap: 10px; font-weight: 600; font-size: 13px; white-space: nowrap }
.who b { width: 30px; height: 30px; border-radius: 50%; display: grid; place-items: center; background: var(--solid); color: var(--solid-fg); font-size: 11px }
.mid { flex: 1; min-width: 0; max-width: 460px; margin: 0 auto; padding: 7px 14px; border-radius: var(--r-pill); background: var(--card); font-size: 13px; color: var(--ink-2); overflow: hidden; white-space: nowrap; text-overflow: ellipsis }
.chip { font-size: 12px; padding: 6px 12px; border-radius: var(--r-pill); background: var(--card); white-space: nowrap; color: var(--ink-2) }
.stage { border-radius: var(--r-lg); padding: clamp(16px, 3vw, 30px); min-height: 60vh }
.head { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 12px; margin-bottom: 18px }
h1 { margin: 0; font-size: clamp(22px, 3.2vw, 30px); font-weight: 600; letter-spacing: -.02em }
.sub { margin: 4px 0 0; color: var(--ink-2); max-width: 70ch }
.tag { font-family: var(--f-num); font-size: 11px; padding: 7px 12px; border-radius: var(--r-pill); background: var(--solid); color: var(--solid-fg); white-space: nowrap }
.tag.bad { background: var(--bad); color: #fff }
.view { animation: unfrost .45s cubic-bezier(.2,.8,.2,1) both; display: flex; flex-direction: column; gap: 14px }
@keyframes unfrost { from { filter: blur(14px); opacity: .25; transform: scale(.985) } to { filter: none; opacity: 1; transform: none } }
.tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px }
.tile { padding: 16px 18px; display: flex; flex-direction: column; gap: 6px; min-width: 0 }
.tile .lbl { font-size: 12px; color: var(--ink-2); display: flex; align-items: center; gap: 6px }
.tile .big { font-size: 28px; font-weight: 500 }
.tile .big small { font-size: 15px; opacity: .55 }
.tile.solid { background: var(--solid); color: var(--solid-fg); border-color: transparent }
.tile.solid .lbl, .tile.solid .note { color: inherit; opacity: .75 }
.note { font-size: 12px; color: var(--ink-2) }
.pill { display: inline-flex; align-items: center; gap: 4px; font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: var(--r-pill); width: fit-content; white-space: nowrap }
.pill.good { background: var(--good-bg); color: var(--good) } .pill.bad { background: var(--bad-bg); color: var(--bad) }
.pill.warn { background: var(--warn-bg); color: var(--warn) } .pill.flat { background: var(--card); color: var(--ink-2) }
.grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 340px), 1fr)); gap: 14px }
.panel-card { padding: 18px 20px; min-width: 0 }
.panel-card h2 { margin: 0 0 8px; font-size: 15px; font-weight: 600; display: flex; align-items: center; gap: 6px; flex-wrap: wrap }
.panel-card p { margin: 0 0 10px; max-width: 72ch }
.row-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 12px }
.row-head h2 { margin: 0 }
.legend { display: flex; gap: 14px; font-size: 12px; color: var(--ink-2); flex-wrap: wrap }
.legend span { display: inline-flex; align-items: center; gap: 6px }
.legend .sw { width: 14px; height: 9px; border-radius: 3px; background: var(--c) }
.legend .tk { width: 2px; height: 12px; border-radius: 1px; background: var(--ink) }
svg { display: block; width: 100%; height: auto; font-family: var(--f-ui) }
.svgwrap { overflow-x: auto } .svgwrap svg { min-width: 640px }
svg .ax { font-size: 10px; fill: var(--ink-3); font-family: var(--f-num) }
svg .dl { font-size: 11px; fill: var(--ink-2) }
svg .gl { stroke: var(--ink-3); stroke-opacity: .25 }
svg .c-closed { fill: var(--ink-3); opacity: .08 !important }
svg .c-under { fill: var(--bad) } svg .c-ok { fill: var(--good) } svg .c-over { fill: var(--warn) }
svg rect[data-h], svg rect[data-g] { cursor: help } svg rect[data-h]:hover, svg rect[data-g]:hover { stroke: var(--ink); stroke-width: 1.5 }
svg .wkday { fill: var(--card) } svg .wkend { fill: var(--warn-bg) }
svg .brk { fill: var(--solidcard) }
.fc { display: grid; grid-template-columns: minmax(120px, 200px) minmax(0, 1fr) auto; column-gap: 14px; row-gap: 3px; align-items: center }
.fc .row { display: contents }
.fc .name { font-size: 13px; padding: 3px 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.fc .row:hover .name { color: var(--me) }
.ftrack { position: relative; height: 24px; border-radius: 6px }
.fc .row:hover .ftrack { background: var(--card) }
.ftrack::before { content: ""; position: absolute; inset: 10px 0 auto; height: 4px; background: var(--ink-3); opacity: .25; border-radius: 4px }
.ftrack .fill { position: absolute; left: 0; top: 6px; height: 12px; border-radius: 0 4px 4px 0; background: var(--c) }
.ftrack .base { position: absolute; top: 1px; width: 3px; height: 22px; margin-left: -1.5px; border-radius: 2px; background: var(--ink); box-shadow: 0 0 0 2px var(--card-hi) }
.fc .val { font-size: 12px; white-space: nowrap; text-align: right }
table { width: 100%; border-collapse: collapse; font-size: 13px }
th { text-align: left; font-weight: 500; color: var(--ink-2); font-size: 12px; padding: 0 10px 10px; white-space: nowrap }
td { padding: 9px 10px; border-top: 1px solid var(--glass-edge); vertical-align: top }
tbody tr:hover td { background: var(--card) }
td.n, th.n { text-align: right; white-space: nowrap }
.kv td.n { white-space: normal }
.scroll { overflow-x: auto } .scroll table { min-width: 560px }
.vlist { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 6px }
.vlist li { padding: 8px 12px; border-radius: 12px; background: var(--card); font-size: 13px }
.vlist code, pre { font-family: var(--f-num); font-size: 12px }
pre { margin: 0; white-space: pre-wrap; line-height: 1.55 }
.mx td { padding: 4px 3px } .mx th { padding: 0 3px 8px }
.cell { font: inherit; font-size: 11px; width: 100%; min-width: 72px; padding: 4px 6px; border-radius: 8px; border: 0; cursor: pointer; color: var(--ink); white-space: nowrap }
.cell.on { background: var(--good-bg); color: var(--good); font-family: var(--f-num) } .cell.free { background: var(--warn-bg); color: var(--warn) }
.cell.off { background: var(--card); color: var(--ink-2) } .cell:hover { outline: 1px solid var(--ink-3) }
.picker { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px }
select { font: inherit; font-size: 13px; color: var(--ink); background: var(--card-hi); border: 1px solid var(--glass-edge); border-radius: var(--r-pill); padding: 7px 12px }
.hint { font-size: 11.5px; color: var(--ink-3); margin-top: 10px }
.tip { position: fixed; z-index: 30; left: 0; top: 0; max-width: min(300px, calc(100vw - 24px)); padding: 11px 13px; border-radius: 14px;
  background: var(--solid); color: var(--solid-fg); font-size: 12.5px; line-height: 1.5; box-shadow: 0 14px 34px -10px var(--shadow);
  pointer-events: none; opacity: 0; transform: translateY(4px); transition: opacity .15s, transform .15s }
.tip.on { opacity: 1; transform: none }
.tip .t { display: block; font-weight: 600; margin-bottom: 3px }
.tip .r { display: flex; justify-content: space-between; gap: 14px }
.tip .v { font-family: var(--f-num) }
.i { display: inline-grid; place-items: center; width: 15px; height: 15px; border-radius: 50%; font-size: 10px; font-weight: 700; border: 1px solid currentColor; opacity: .7; cursor: help }
.dock { position: fixed; z-index: 5; left: 50%; transform: translateX(-50%); bottom: 16px; display: flex; gap: 4px; padding: 6px; border-radius: var(--r-pill); max-width: calc(100vw - 24px); overflow-x: auto }
.dock button { font: inherit; font-size: 13px; font-weight: 500; color: var(--ink-2); background: transparent; border: 0; padding: 9px 15px; border-radius: var(--r-pill); cursor: pointer; white-space: nowrap }
.dock button:hover { color: var(--ink) }
.dock button[aria-current="page"] { background: var(--card-hi); color: var(--ink); box-shadow: 0 4px 14px -6px var(--shadow) }
button:focus-visible, [tabindex]:focus-visible, select:focus-visible { outline: 2px solid var(--me); outline-offset: 2px }
@media (prefers-reduced-motion: reduce) { .view { animation: none } .card, .tip { transition: none } }
@media (max-width: 860px) { .tiles { grid-template-columns: repeat(2, minmax(0, 1fr)) } .bar .chip { display: none } }
@media (max-width: 520px) { .who span { display: none } .fc { grid-template-columns: minmax(0, 1fr) auto } .fc .name { grid-column: 1 / -1 } .dock button { padding: 9px 10px; font-size: 12px } }
</style>
</head>
<body>
<div class="room" aria-hidden="true"><i class="panel"></i><i class="board"></i><i class="clock"></i><i class="lamp"></i><i class="counter"></i><i class="plant"></i></div>
<div class="app">
  <header class="bar glass">
    <div class="who"><b>SS</b><span>sched-solve</span></div>
    <div class="mid" id="mid"></div>
    <span class="chip" id="chip"></span>
  </header>
  <main class="stage glass" id="stage"></main>
</div>
<nav class="dock glass" aria-label="Views">
  <button type="button" data-view="overview">Overview</button>
  <button type="button" data-view="week">Week grid</button>
  <button type="button" data-view="staff">Hours</button>
  <button type="button" data-view="fairness">Fairness</button>
  <button type="button" data-view="why">Violations and why</button>
</nav>
<div class="tip" id="tip" role="tooltip"></div>
<template id="heat-svg">__HEAT__</template>
<template id="gantt-svg">__GANTT__</template>
<template id="role-legend">__LEGEND__</template>
<script>
const D = __DATA__;
const stage = document.getElementById("stage"), tip = document.getElementById("tip");
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const fmt = (x, k = 0) => Number(x).toLocaleString("en-US", {minimumFractionDigits: k, maximumFractionDigits: k});
const TIPS = {
  cov: `<span class="t">Coverage</span>Share of required staff-half-hours that have someone on shift with the right role.`,
  obj: `<span class="t">Objective</span>Weighted sum of wages, overtime, preference misses, fairness variance and coverage penalties. Lower is better.`,
  var: `<span class="t">Variance</span>How unevenly the shifts are spread. 0 means everyone has the same count.`,
  base: `<span class="t">Team mean</span>The tick marks the team average; long bars far from it are the uneven ones.`,
  hard: `<span class="t">Hard rules</span>Coverage, availability, rest, weekly hours, role, shift length, breaks and the minors cap. Rules are user-set examples, not legal advice.`
};
const info = k => `<span class="i" data-tip="${k}" tabindex="0" aria-label="What does this mean?">?</span>`;
document.getElementById("mid").textContent = `${D.title}: ${D.dates[0]} to ${D.dates[D.dates.length - 1]}`;
document.getElementById("chip").textContent = `${D.staff.length} staff, ${D.roles.length} roles`;
const tpl = id => document.getElementById(id).innerHTML;
const hard = D.violations.filter(v => v.hard), soft = D.violations.filter(v => !v.hard);

function overview() {
  const b = D.bd, st = D.stats || {};
  return `<div class="head"><div><h1>${esc(D.title)}</h1>
    <p class="sub">${D.days.length} days, ${D.staff.length} staff. Built by greedy construction, repaired, then improved with late-acceptance hill climbing${st.seed !== undefined ? ` (seed ${st.seed}, ${fmt(st.iterations)} iterations)` : ""}. Every number below is re-checked by an independent constraint checker.</p></div>
    <span class="tag ${D.status === "feasible" ? "" : "bad"}">${esc(D.status)}</span></div>
  <div class="tiles">
    <div class="card lift tile"><span class="lbl">Coverage ${info("cov")}</span><span class="big num">${fmt(D.coverage_pct, 1)}<small>%</small></span><span class="pill ${D.coverage_pct >= 100 ? "good" : "bad"}">${fmt(b.under_slots / 2, 1)} h short, ${fmt(b.over_slots / 2, 1)} h extra</span></div>
    <div class="card lift tile solid"><span class="lbl">Labour cost</span><span class="big num">${fmt(b.wages + b.overtime)}</span><span class="note">${fmt(b.hours, 1)} paid hours, overtime ${fmt(b.overtime)}</span></div>
    <div class="card lift tile"><span class="lbl">Fairness ${info("var")}</span><span class="big num">${fmt(b.weekend_var, 2)}<small> / ${fmt(b.closing_var, 2)}</small></span><span class="pill flat">weekend / closing variance</span></div>
    <div class="card lift tile"><span class="lbl">Hard violations ${info("hard")}</span><span class="big num">${hard.length}</span><span class="pill ${hard.length ? "bad" : "good"}">${hard.length ? "see Violations" : "all rules hold"}</span></div>
  </div>
  <div class="grid2">
    <section class="card panel-card"><h2>Objective breakdown ${info("obj")}</h2>
      <table class="kv"><tbody>
      <tr><td>Wages + overtime</td><td class="n num">${fmt(b.wages + b.overtime, 2)}</td></tr>
      <tr><td>Shifts outside preferred period</td><td class="n num">${b.preference}</td></tr>
      <tr><td>Closing shifts for people avoiding them</td><td class="n num">${b.avoid_closing}</td></tr>
      <tr><td>Hours below weekly minimum</td><td class="n num">${fmt(b.min_hours_short, 1)}</td></tr>
      <tr><td>Under / over coverage (half-hours)</td><td class="n num">${b.under_slots} / ${b.over_slots}</td></tr>
      <tr><td><b>Total objective</b></td><td class="n num"><b>${fmt(b.total, 2)}</b></td></tr></tbody></table></section>
    ${st.kept ? `<section class="card panel-card"><h2>Solver run</h2>
      <table class="kv"><tbody>
      <tr><td>Greedy start objective</td><td class="n num">${fmt(st.greedy_objective, 2)}</td></tr>
      <tr><td>After LAHC + polish</td><td class="n num">${fmt(b.total, 2)}</td></tr>
      <tr><td>Accepted moves</td><td class="n num">${Object.entries(st.kept).sort((x, y) => y[1] - x[1]).map(([k, v]) => `${k} ${fmt(v)}`).join(", ")}</td></tr>
      ${st.seconds !== undefined ? `<tr><td>Run time</td><td class="n num">${fmt(st.seconds, 2)} s</td></tr>` : ""}
      </tbody></table></section>` : ""}
    <section class="card panel-card solid-read"><h2>Rules in force</h2>
      <p>Rest at least ${D.rules.rest} h between shifts; at most ${D.rules.consec} days in a row; shifts ${D.rules.min} to ${D.rules.max} h; a ${D.rules.brk}-minute break on shifts over ${D.rules.brk_over} h; weekly cap ${D.rules.maxw} h with overtime counted past ${D.rules.ot} h; minors capped at ${D.rules.minor_w} h a week. Coverage mode: ${esc(D.rules.mode)}.</p>
      <p class="note">These are example settings from rules.toml, not a labour-law database and not legal advice.</p></section>
  </div>`;
}
function week() {
  return `<div class="head"><div><h1>Week grid</h1><p class="sub">Each cell is half an hour. Colour shows staffed against required headcount, summed over roles.</p></div></div>
  <section class="card panel-card"><div class="row-head"><h2>Coverage heat</h2>
    <div class="legend"><span><i class="sw" style="--c:var(--bad)"></i>Short</span><span><i class="sw" style="--c:var(--good)"></i>Exact</span><span><i class="sw" style="--c:var(--warn)"></i>Extra</span><span><i class="sw" style="--c:var(--ink-3)"></i>Closed</span></div></div>
    <div class="svgwrap">${tpl("heat-svg")}</div><p class="hint">Hover or tap a cell for the per-role numbers.</p></section>
  <section class="card panel-card"><div class="row-head"><h2>Shifts by person</h2><div class="legend">${tpl("role-legend")}<span><i class="sw" style="--c:var(--solidcard)"></i>Break</span></div></div>
    <div class="svgwrap">${tpl("gantt-svg")}</div></section>`;
}
function staff() {
  const wk = Array.from({length: D.weeks}, (_, i) => `<th class="n">Week ${i + 1} h</th>`).join("");
  return `<div class="head"><div><h1>Hours per person</h1><p class="sub">Paid hours exclude unpaid breaks. Cap = the lower of the person's max, the shop max and the minors cap.</p></div></div>
  <section class="card panel-card solid-read"><div class="scroll"><table><thead><tr><th>Name</th><th>Roles</th>${wk}<th class="n">Min / cap</th><th class="n">Shifts</th><th class="n">Cost</th><th>Preference</th></tr></thead><tbody>
  ${D.staff.map(s => `<tr><td>${esc(s.name)}${s.minor ? ' <span class="pill warn">minor</span>' : ""}</td><td>${s.roles.map(esc).join(", ")}</td>
    ${s.hours.map(h => `<td class="n num">${fmt(h, 1)}${h > s.cap + 1e-9 ? ' <span class="pill bad">over</span>' : h + 1e-9 < s.min ? ' <span class="pill warn">under min</span>' : ""}</td>`).join("")}
    <td class="n num">${fmt(s.min)} / ${fmt(s.cap)}</td><td class="n num">${s.shifts}</td><td class="n num">${fmt(s.cost)}</td>
    <td>${s.prefers ? `${esc(s.prefers)}: ${s.pref_ok}/${s.shifts}` : "none"}${s.avoid ? ", avoids closing" : ""}</td></tr>`).join("")}
  </tbody></table></div></section>`;
}
function bars(key, label) {
  const vals = D.staff.map(s => s[key]), mean = vals.reduce((a, b) => a + b, 0) / Math.max(1, vals.length);
  const top = Math.max(1, ...vals);
  return `<div class="fc">${D.staff.map((s, i) => { const v = s[key], dev = Math.abs(v - mean);
    const c = dev <= .75 ? "var(--good)" : dev <= 1.5 ? "var(--warn)" : "var(--me)";
    return `<div class="row" data-f="${key}:${i}" tabindex="0" aria-label="${esc(s.name)}: ${v} ${label}"><div class="name">${esc(s.name)}</div>
      <div class="ftrack"><i class="fill" style="width:${v / top * 100}%;--c:${c}"></i><i class="base" style="left:${mean / top * 100}%"></i></div>
      <div class="val num">${v}</div></div>`}).join("")}</div><p class="hint">Mean ${fmt(mean, 2)} ${label}; tick = team mean.</p>`;
}
function fairness() {
  return `<div class="head"><div><h1>Fairness</h1><p class="sub">The objective penalises the variance of weekend days and closing shifts per person, so the unpopular shifts get spread around.</p></div></div>
  <div class="grid2">
    <section class="card panel-card"><div class="row-head"><h2>Weekend days ${info("base")}</h2><span class="pill flat">variance ${fmt(D.bd.weekend_var, 2)}</span></div>${bars("wk", "weekend days")}</section>
    <section class="card panel-card"><div class="row-head"><h2>Closing shifts ${info("base")}</h2><span class="pill flat">variance ${fmt(D.bd.closing_var, 2)}</span></div>${bars("cl", "closing shifts")}</section>
  </div>`;
}
function why() {
  const list = vs => vs.length ? `<ul class="vlist">${vs.map(v => `<li><code>${esc(v.code)}</code> ${esc(v.staff)} ${esc(v.date)}: ${esc(v.msg)}</li>`).join("")}</ul>` : `<p class="note">None.</p>`;
  return `<div class="head"><div><h1>Violations and explanations</h1><p class="sub">The independent checker's findings, the pre-solve diagnosis, and a "why not?" for any person on any day.</p></div></div>
  <div class="grid2">
    <section class="card panel-card solid-read"><h2>Hard violations (${hard.length})</h2>${list(hard)}
      ${soft.length ? `<h2 style="margin-top:14px">Soft findings (${soft.length})</h2>${list(soft)}` : ""}
      ${D.diagnosis.length ? `<h2 style="margin-top:14px">Diagnosis</h2><pre>${esc(D.diagnosis.join("\n"))}</pre>` : ""}</section>
    <section class="card panel-card solid-read"><h2>Why is this person not scheduled?</h2>
      <div class="picker"><select id="pick-s" aria-label="Staff member">${D.staff.map(s => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join("")}</select>
      <select id="pick-d" aria-label="Day">${D.days.map((d, i) => `<option value="${i}">${esc(d)}</option>`).join("")}</select></div>
      <pre id="why-out"></pre><p class="hint">Every candidate shift on the grid is tested against the checker; the binding rules are listed with how many candidates each one blocks.</p></section>
  </div>
  <section class="card panel-card solid-read"><div class="row-head"><h2>Who works when, and what blocks the rest</h2>
    <div class="legend"><span><i class="sw" style="--c:var(--good)"></i>Scheduled</span><span><i class="sw" style="--c:var(--warn)"></i>Free, not needed</span><span><i class="sw" style="--c:var(--ink-3)"></i>Blocked (binding rule)</span></div></div>
    <div class="scroll"><table class="mx"><thead><tr><th>Name</th>${D.days.map(d => `<th>${esc(d.slice(0, 6))}</th>`).join("")}</tr></thead><tbody>
    ${D.staff.map(s => `<tr><td>${esc(s.name)}</td>${D.days.map((_, i) => { const [k, txt] = D.short[`${s.id}|${i}`] || ["off", ""];
      return `<td><button type="button" class="cell ${k}" data-pick="${esc(s.id)}|${i}">${esc(txt)}</button></td>`}).join("")}</tr>`).join("")}
    </tbody></table></div><p class="hint">Click a cell to load its full explanation above.</p></section>
  ${D.gaps.length ? `<section class="card panel-card solid-read"><h2>Open blocks and who could not take them</h2><pre>${esc(D.gaps.map(g => g.join("\n")).join("\n\n"))}</pre></section>` : ""}`;
}
function wireWhy() {
  const s = document.getElementById("pick-s"), d = document.getElementById("pick-d"), out = document.getElementById("why-out");
  if (!s) return;
  const keys = Object.keys(D.why);
  const rich = keys.find(k => D.short[k] && D.short[k][0] === "off" && D.why[k].length > 2) || keys.find(k => D.short[k] && D.short[k][0] !== "on");
  if (rich) { const [a, b] = rich.split("|"); s.value = a; d.value = b }
  const upd = () => { out.textContent = (D.why[`${s.value}|${d.value}`] || ["No data."]).join("\n") };
  s.addEventListener("change", upd); d.addEventListener("change", upd); upd();
  document.querySelectorAll("[data-pick]").forEach(btn => btn.addEventListener("click", () => {
    const [a, b] = btn.dataset.pick.split("|"); s.value = a; d.value = b; upd(); out.scrollIntoView({block: "nearest", behavior: "smooth"}) }));
}
function tipHTML(el) {
  if (el.dataset.tip) return TIPS[el.dataset.tip] || "";
  if (el.dataset.h) { const h = D.heat[el.dataset.h]; if (!h) return "";
    return `<span class="t">${esc(h.date)} ${esc(h.t)}</span>` + (h.roles.length ? h.roles.map(([r, n, c]) => `<div class="r"><span>${esc(r)}</span><span class="v">${c} of ${n}</span></div>`).join("") : "Closed, nobody needed.") }
  if (el.dataset.g) { const g = D.gantt[el.dataset.g]; if (!g) return "";
    return `<span class="t">${esc(g.n)}</span>${esc(g.date)} ${esc(g.t)} as ${esc(g.role)}<br>${g.paid} paid hours${g.brk ? `, break ${esc(g.brk)}` : ""}` }
  if (el.dataset.f) { const [k, i] = el.dataset.f.split(":"), s = D.staff[+i];
    return `<span class="t">${esc(s.name)}</span><div class="r"><span>Weekend days</span><span class="v">${s.wk}</span></div><div class="r"><span>Closing shifts</span><span class="v">${s.cl}</span></div><div class="r"><span>Shifts</span><span class="v">${s.shifts}</span></div>` }
  return "";
}
const SEL = "[data-tip],[data-h],[data-g],[data-f]";
let tipFor = null;
function showTip(el) {
  const h = tipHTML(el); if (!h) return hideTip();
  tipFor = el; tip.innerHTML = h; tip.classList.add("on");
  const r = el.getBoundingClientRect(), t = tip.getBoundingClientRect(), pad = 12;
  const left = Math.max(pad, Math.min(r.left + r.width / 2 - t.width / 2, innerWidth - t.width - pad));
  let top = r.top - t.height - 10; if (top < pad) top = Math.min(r.bottom + 10, innerHeight - t.height - pad);
  tip.style.left = left + "px"; tip.style.top = Math.max(pad, top) + "px";
}
function hideTip() { tipFor = null; tip.classList.remove("on") }
document.addEventListener("pointerover", e => { if (e.pointerType !== "mouse") return; const el = e.target.closest(SEL); if (el && el !== tipFor) showTip(el); else if (!el && tipFor) hideTip() });
document.addEventListener("click", e => { const el = e.target.closest(SEL); if (el) { el === tipFor && e.pointerType !== "mouse" ? hideTip() : showTip(el) } else hideTip() });
document.addEventListener("focusin", e => { const el = e.target.closest(SEL); if (el && e.target === el) showTip(el) });
document.addEventListener("focusout", hideTip);
document.addEventListener("keydown", e => { if (e.key === "Escape") hideTip() });
addEventListener("scroll", hideTip, {passive: true});
const VIEWS = {overview, week, staff, fairness, why};
function show(name, keepHash) {
  hideTip();
  const cur = VIEWS[name] ? name : "overview";
  stage.innerHTML = `<div class="view">${VIEWS[cur]()}</div>`;
  if (cur === "why") wireWhy();
  document.querySelectorAll(".dock button").forEach(b => b.dataset.view === cur ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"));
  if (!keepHash) { try { history.replaceState(null, "", "#" + cur) } catch (_) {} scrollTo({top: 0}) }
}
document.querySelectorAll(".dock button").forEach(b => b.addEventListener("click", () => show(b.dataset.view)));
addEventListener("hashchange", () => show(location.hash.slice(1), true));
show(location.hash.slice(1), true);
</script>
</body>
</html>
"""
