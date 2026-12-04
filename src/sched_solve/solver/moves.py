"""Neighbourhood moves. Each returns a list of (staff_index, day, new_shift_or_None)
or None when it cannot build a move. try_move applies, checks and reverts if needed."""

from __future__ import annotations

import random

from ..model import SLOTS_PER_DAY
from .state import State


def _pick_shift(st: State, rng: random.Random, tries: int = 12):
    for _ in range(tries):
        s, d = rng.randrange(st.n), rng.randrange(st.D)
        if st.assign[s][d] is not None:
            return s, d
    return None


def reassign(st: State, rng: random.Random):
    """Put a random locally valid shift (or a day off) on one staff-day."""
    s, d = rng.randrange(st.n), rng.randrange(st.D)
    opts = st.local[s][d]
    cur = st.assign[s][d]
    if cur is not None and (not opts or rng.random() < 0.25):
        return [(s, d, None)]
    if not opts:
        return None
    return [(s, d, rng.choice(opts))]


def block(st: State, rng: random.Random):
    """Reassign a block: cover one under-staffed slot with a new or stretched shift."""
    gaps = st.deficits()
    if not gaps:
        return None
    d, role, t = rng.choice(gaps)
    order = list(range(st.n))
    rng.shuffle(order)
    for s in order:
        if role not in st.inst.staff[s].roles:
            continue
        cur = st.assign[s][d]
        if cur is None:
            opts = [sh for sh in st.local[s][d] if sh.role == role and t in sh.working_slots()]
            if opts:
                return [(s, d, rng.choice(opts))]
        elif cur.role == role and not (cur.start <= t < cur.end):
            a, b = min(cur.start, t), max(cur.end, t + 1)
            return [(s, d, st.inst.shift(a, b, role))]
    return None


def swap(st: State, rng: random.Random):
    """Swap two staff members' shifts on the same day (one side may be a day off)."""
    d = rng.randrange(st.D)
    a, b = rng.sample(range(st.n), 2) if st.n > 1 else (0, 0)
    if a == b:
        return None
    sa, sb = st.assign[a][d], st.assign[b][d]
    if sa is None and sb is None:
        return None
    return [(a, d, sb), (b, d, sa)]


def move(st: State, rng: random.Random):
    """Move a shift earlier/later on its day, or to another day for the same person."""
    got = _pick_shift(st, rng)
    if not got:
        return None
    s, d = got
    sh = st.assign[s][d]
    if rng.random() < 0.6:
        k = rng.choice((-4, -3, -2, -1, 1, 2, 3, 4))
        a, b = sh.start + k, sh.end + k
        if a < 0 or b > SLOTS_PER_DAY:
            return None
        return [(s, d, st.inst.shift(a, b, sh.role))]
    d2 = rng.randrange(st.D)
    if d2 == d or st.assign[s][d2] is not None:
        return None
    return [(s, d, None), (s, d2, sh)]


def relocate(st: State, rng: random.Random):
    """Move one person's shift to a different day with a fresh locally valid shift."""
    got = _pick_shift(st, rng)
    if not got:
        return None
    s, d = got
    d2 = rng.randrange(st.D)
    if d2 == d or st.assign[s][d2] is not None or not st.local[s][d2]:
        return None
    return [(s, d, None), (s, d2, rng.choice(st.local[s][d2]))]


def resize(st: State, rng: random.Random):
    got = _pick_shift(st, rng)
    if not got:
        return None
    s, d = got
    sh = st.assign[s][d]
    k = rng.choice((-2, -1, 1, 2))
    a, b = (sh.start + k, sh.end) if rng.random() < 0.5 else (sh.start, sh.end + k)
    if a < 0 or b > SLOTS_PER_DAY or b <= a:
        return None
    return [(s, d, st.inst.shift(a, b, sh.role))]


def split(st: State, rng: random.Random):
    """Split one shift in two and hand the second part to someone off that day."""
    got = _pick_shift(st, rng)
    if not got:
        return None
    s, d = got
    sh = st.assign[s][d]
    m = st.inst.rules.min_len
    if sh.length < 2 * m:
        return None
    cut = rng.randint(sh.start + m, sh.end - m)
    others = [o for o in range(st.n) if o != s and st.assign[o][d] is None
              and sh.role in st.inst.staff[o].roles]
    if not others:
        return None
    o = rng.choice(others)
    return [(s, d, st.inst.shift(sh.start, cut, sh.role)), (o, d, st.inst.shift(cut, sh.end, sh.role))]


def merge(st: State, rng: random.Random):
    """Merge two touching or overlapping same-role shifts into one person's shift."""
    d = rng.randrange(st.D)
    working = [s for s in range(st.n) if st.assign[s][d] is not None]
    pairs = []
    for i, a in enumerate(working):
        for b in working[i + 1:]:
            x, y = st.assign[a][d], st.assign[b][d]
            if x.role == y.role and x.start <= y.end and y.start <= x.end:
                pairs.append((a, b))
    if not pairs:
        return None
    a, b = rng.choice(pairs)
    if rng.random() < 0.5:
        a, b = b, a
    x, y = st.assign[a][d], st.assign[b][d]
    lo, hi = min(x.start, y.start), max(x.end, y.end)
    if hi - lo > st.inst.rules.max_len:
        return None
    return [(a, d, st.inst.shift(lo, hi, x.role)), (b, d, None)]


MOVES = {
    "reassign": (reassign, 30),
    "block": (block, 10),
    "swap": (swap, 20),
    "move": (move, 15),
    "relocate": (relocate, 8),
    "resize": (resize, 15),
    "split": (split, 5),
    "merge": (merge, 5),
}


def chain(st: State, rng: random.Random, sample: int = 40):
    """Ejection chain: relocate one shift to another day, then make the best single change
    that patches the hole it left. Returns (kept, delta, undos) like try_move."""
    first = relocate(st, rng) or move(st, rng)
    if not first:
        return False, 0.0, None
    kept, d1, u1 = try_move(st, first)
    if not kept:
        return False, 0.0, None
    day, role = first[0][1], None
    old = u1["assign"][0][2]
    role = old.role if old is not None else None
    opts = []
    for s in range(st.n):
        if role and role not in st.inst.staff[s].roles:
            continue
        opts += [(s, sh) for sh in st.local[s][day] if sh.role == role and sh != st.assign[s][day]]
    if len(opts) > sample:
        opts = rng.sample(opts, sample)
    best = None
    for s, sh in opts:
        ok, d2, u2 = try_move(st, [(s, day, sh)])
        if ok:
            st.revert(u2)
            if best is None or d2 < best[0]:
                best = (d2, s, sh)
    if best is None:
        return True, d1, [u1]
    _, d2, u2 = try_move(st, [(best[1], day, best[2])])
    return True, d1 + d2, [u1, u2]


def try_move(st: State, changes) -> tuple[bool, float, dict | None]:
    """Apply a move; revert at once if it breaks a hard rule. Returns (kept, delta, undo)."""
    delta, undo = st.apply(changes)
    if all(st.staff_ok(s) for s in undo["touched"]):
        return True, delta, undo
    st.revert(undo)
    return False, 0.0, None
