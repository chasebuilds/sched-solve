import re

from conftest import make, staff

from sched_solve import generate, ics
from sched_solve.model import to_rows
from sched_solve.solver import solve


def test_fold_respects_octets_and_utf8():
    line = "DESCRIPTION:" + "Caf\u00e9 cr\u00e8me br\u00fbl\u00e9e \u2615 " * 12
    folded = ics.fold(line)
    parts = folded.split("\r\n")
    assert all(len(p.encode("utf-8")) <= 75 for p in parts)
    assert all(p.startswith(" ") for p in parts[1:])
    assert "".join([parts[0]] + [p[1:] for p in parts[1:]]) == line


def test_escape_text():
    assert ics.escape_text("a,b;c\\d\ne") == r"a\,b\;c\\d\ne"


def test_calendars_are_valid(tmp_path):
    inst = generate.instance(6, 1, seed=1)
    rows = to_rows(inst, solve(inst, iterations=3000).schedule)
    paths = ics.write_all(inst, rows, tmp_path)
    assert len(paths) == len(inst.staff)
    uids = []
    for p in paths:
        raw = p.read_bytes()
        assert raw.startswith(b"BEGIN:VCALENDAR\r\n") and raw.endswith(b"END:VCALENDAR\r\n")
        assert b"\n" not in raw.replace(b"\r\n", b"")  # no bare LF
        assert b"\r" not in raw.replace(b"\r\n", b"")  # no bare CR
        lines = raw.split(b"\r\n")[:-1]
        assert all(len(x) <= 75 for x in lines)
        text = raw.decode("utf-8").replace("\r\n ", "").replace("\r\n", "\n")  # unfold
        events = re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S)
        assert len(events) == sum(1 for r in rows if r.staff_id == p.stem)
        for ev in events:
            assert re.search(r"^DTSTART:\d{8}T\d{6}$", ev, re.M)
            assert re.search(r"^DTEND:\d{8}T\d{6}$", ev, re.M)
            assert re.search(r"^DTSTAMP:\d{8}T\d{6}Z$", ev, re.M)
            start = re.search(r"^DTSTART:(\S+)$", ev, re.M).group(1)
            end = re.search(r"^DTEND:(\S+)$", ev, re.M).group(1)
            assert end > start
            uids.append(re.search(r"^UID:(\S+)$", ev, re.M).group(1))
        assert "VERSION:2.0" in text and "PRODID:" in text
    assert len(uids) == len(set(uids)) == len(rows)


def test_long_names_fold(tmp_path):
    inst = make([staff("A")])
    rows = to_rows(inst, {("A", 0): inst.shift(20, 34, "front")})
    text = ics.staff_calendar(inst, "A", rows)
    assert all(len(x.encode()) <= 75 for x in text.split("\r\n"))
    assert "\r\n " in text  # the long DESCRIPTION was folded
