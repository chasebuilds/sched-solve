"""Mutable solver state with incremental objective deltas and slot-based hard checks.

These checks are the solver's own fast versions. The tests compare them against
the independent checker in sched_solve.checker.
"""

from __future__ import annotations

from ..model import SLOT_MIN, SLOTS_PER_DAY, Instance, Schedule, Shift
from ..objective import fairness, slot_penalty, staff_part


class State:
    def __init__(self, inst: Instance, sched: Schedule | None = None):
        self.inst = inst
        self.n = len(inst.staff)
        self.D = inst.days
        self.idx = {s.id: i for i, s in enumerate(inst.staff)}
        self.assign: list[list[Shift | None]] = [[None] * self.D for _ in range(self.n)]
        r = inst.rules
        self.req = {(d, role): inst.req(d, role) for d in range(self.D) for role in inst.roles}
        self.cov = {k: [0] * SLOTS_PER_DAY for k in self.req}
        # Per-staff precomputation for the hard checks.
        self.avail: list[list[list[tuple[int, int]]]] = []
        self.off: list[list[bool]] = []
        self.cap_slots: list[int] = []
        for st in inst.staff:
            self.avail.append([
                [(-(-a // SLOT_MIN), b // SLOT_MIN) for a, b in st.availability.get(inst.weekday(d), ())]
                for d in range(self.D)
            ])
            self.off.append([inst.dates[d] in st.time_off for d in range(self.D)])
            self.cap_slots.append(int(inst.weekly_cap_hours(st) * 60 // SLOT_MIN))
        self.minor_day = int(r.minor_max_hours_day * 60 // SLOT_MIN)
        self.local = [[self._local_candidates(s, d) for d in range(self.D)] for s in range(self.n)]
        if sched:
            for (sid, d), sh in sched.items():
                self.assign[self.idx[sid]][d] = sh
        self.recompute()

    # ----- candidates -----

    def _local_candidates(self, s: int, d: int) -> list[Shift]:
        """Shifts that pass every single-day rule for staff s on day d."""
        st = self.inst.staff[s]
        if self.off[s][d]:
            return []
        out = []
        roles = [r for r in sorted(st.roles) if self.inst.role_demanded(d, r)]
        for a, b in self.inst.windows(d):
            if not any(lo <= a and b <= hi for lo, hi in self.avail[s][d]):
                continue
            for role in roles:
                sh = self.inst.shift(a, b, role)
                if st.minor and sh.paid > self.minor_day:
                    continue
                out.append(sh)
        return out

    # ----- full recompute -----

    def recompute(self) -> None:
        for arr in self.cov.values():
            arr[:] = [0] * SLOTS_PER_DAY
        for s in range(self.n):
            for d, sh in enumerate(self.assign[s]):
                if sh is not None:
                    self._cov_add(d, sh, 1)
        self.sterm = [0.0] * self.n
        self.wk = [0] * self.n
        self.cl = [0] * self.n
        for s in range(self.n):
            self._staff_update(s)
        self.fair = fairness(self.inst, self.wk, self.cl)
        cov_total = 0.0
        for k, arr in self.cov.items():
            need = self.req[k]
            cov_total += sum(slot_penalty(self.inst, arr[t], need[t]) for t in range(SLOTS_PER_DAY))
        self.total = sum(self.sterm) + self.fair + cov_total

    def _staff_update(self, s: int) -> None:
        value, wk, cl, _ = staff_part(self.inst, self.inst.staff[s], self.assign[s])
        self.sterm[s], self.wk[s], self.cl[s] = value, wk, cl

    def _cov_add(self, d: int, sh: Shift, sign: int) -> float:
        key = (d, sh.role)
        arr = self.cov.get(key)
        if arr is None:
            arr = self.cov[key] = [0] * SLOTS_PER_DAY
            self.req[key] = [0] * SLOTS_PER_DAY
        need = self.req[key]
        delta = 0.0
        for t in sh.working_slots():
            before = slot_penalty(self.inst, arr[t], need[t])
            arr[t] += sign
            delta += slot_penalty(self.inst, arr[t], need[t]) - before
        return delta

    # ----- moves -----

    def apply(self, changes: list[tuple[int, int, Shift | None]]):
        """Apply changes, return (delta, undo). Feasibility is checked by the caller."""
        touched = sorted({s for s, _, _ in changes})
        undo = {
            "assign": [(s, d, self.assign[s][d]) for s, d, _ in changes],
            "staff": [(s, self.sterm[s], self.wk[s], self.cl[s]) for s in touched],
            "fair": self.fair,
            "total": self.total,
            "touched": touched,
        }
        delta = 0.0
        for s, d, new in changes:
            old = self.assign[s][d]
            if old == new:
                continue
            if old is not None:
                delta += self._cov_add(d, old, -1)
            if new is not None:
                delta += self._cov_add(d, new, 1)
            self.assign[s][d] = new
        for s in touched:
            before = self.sterm[s]
            self._staff_update(s)
            delta += self.sterm[s] - before
        fair = fairness(self.inst, self.wk, self.cl)
        delta += fair - self.fair
        self.fair = fair
        self.total += delta
        return delta, undo

    def revert(self, undo) -> None:
        for s, d, old in reversed(undo["assign"]):
            cur = self.assign[s][d]
            if cur == old:
                continue
            if cur is not None:
                self._cov_add(d, cur, -1)
            if old is not None:
                self._cov_add(d, old, 1)
            self.assign[s][d] = old
        for s, term, wk, cl in undo["staff"]:
            self.sterm[s], self.wk[s], self.cl[s] = term, wk, cl
        self.fair = undo["fair"]
        self.total = undo["total"]

    # ----- hard checks (solver-side, slot arithmetic) -----

    def staff_ok(self, s: int) -> bool:
        return not self.staff_problems(s, first_only=True)

    def staff_problems(self, s: int, first_only: bool = False) -> list[tuple[str, int]]:
        st = self.inst.staff[s]
        r = self.inst.rules
        probs: list[tuple[str, int]] = []
        row = self.assign[s]
        week = [0] * self.inst.weeks
        run = 0
        for d, sh in enumerate(row):
            if sh is None:
                run = 0
                continue
            run += 1
            checks = (
                ("ROLE", sh.role in st.roles),
                ("TIME_OFF", not self.off[s][d]),
                ("AVAILABILITY", any(a <= sh.start and sh.end <= b for a, b in self.avail[s][d])),
                ("MIN_LENGTH", sh.length >= r.min_len),
                ("MAX_LENGTH", sh.length <= r.max_len),
                ("OPEN_HOURS", self.inst.open[d] <= sh.start < sh.end <= self.inst.close[d]),
                ("BREAK", sh.length <= r.break_over_slots or r.break_slots == 0
                 or (sh.brk_start is not None and sh.brk_end - sh.brk_start >= r.break_slots)),
                ("MINOR_DAY", not st.minor or sh.paid <= self.minor_day),
                ("CONSECUTIVE", run <= r.max_consecutive_days),
            )
            for code, ok in checks:
                if not ok:
                    probs.append((code, d))
                    if first_only:
                        return probs
            nxt = row[d + 1] if d + 1 < self.D else None
            if nxt is not None and (SLOTS_PER_DAY - sh.end) + nxt.start < r.rest_slots:
                probs.append(("REST", d + 1))
                if first_only:
                    return probs
            week[d // 7] += sh.paid
        for w, slots in enumerate(week):
            if slots > self.cap_slots[s]:
                probs.append(("WEEKLY_HOURS", 7 * w))
                if first_only:
                    return probs
        return probs

    def all_ok(self) -> bool:
        return all(self.staff_ok(s) for s in range(self.n))

    # ----- helpers -----

    def schedule(self) -> Schedule:
        return {
            (self.inst.staff[s].id, d): sh
            for s in range(self.n)
            for d, sh in enumerate(self.assign[s])
            if sh is not None
        }

    def snapshot(self) -> list[list[Shift | None]]:
        return [row[:] for row in self.assign]

    def deficits(self) -> list[tuple[int, str, int]]:
        out = []
        for (d, role), need in self.req.items():
            arr = self.cov[(d, role)]
            for t in range(SLOTS_PER_DAY):
                if arr[t] < need[t]:
                    out.append((d, role, t))
        return out
