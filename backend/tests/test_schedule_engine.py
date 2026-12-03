"""Ugeprogram-beregning: perioder, over midnat, prioritet, undtagelser og sommertid."""

from datetime import date, datetime

import pytest

from app.services.schedule_engine import TZ, changes, desired, parse_hhmm, program_from, week_segments

HVERDAG = [1, 2, 3, 4, 5]


def at(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=TZ)


def prog(entries, default=17.0, exceptions=()):
    return program_from({"entries": entries, "exceptions": list(exceptions), "default_value": default})


def test_weekday_comfort_and_default():
    p = prog([{"days": HVERDAG, "start": "06:00", "end": "22:00", "value": 21}])
    assert desired(p, at(2026, 10, 5, 5, 59)) == 17  # mandag før start
    assert desired(p, at(2026, 10, 5, 6, 0)) == 21   # start er med
    assert desired(p, at(2026, 10, 5, 22, 0)) == 17  # slut er ikke med
    assert desired(p, at(2026, 10, 10, 12)) == 17    # lørdag


def test_overnight_belongs_to_start_day():
    p = prog([{"days": [5], "start": "22:00", "end": "06:00", "value": 1}], default=0)  # fredag nat
    assert desired(p, at(2026, 10, 9, 23)) == 1    # fredag 23
    assert desired(p, at(2026, 10, 10, 5, 59)) == 1  # lørdag morgen
    assert desired(p, at(2026, 10, 10, 6)) == 0
    assert desired(p, at(2026, 10, 9, 5)) == 0     # fredag morgen (torsdag er ikke valgt)


def test_later_entry_wins_and_24h():
    p = prog([{"days": [1, 2, 3, 4, 5, 6, 7], "start": "00:00", "end": "24:00", "value": 19},
              {"days": [1], "start": "08:00", "end": "09:00", "value": 23}])
    assert desired(p, at(2026, 10, 5, 8, 30)) == 23 and desired(p, at(2026, 10, 5, 23, 59)) == 19


def test_exception_overrides_week_plan():
    p = prog([{"days": HVERDAG, "start": "06:00", "end": "22:00", "value": 21}],
             exceptions=[{"date_from": "2026-10-12", "date_to": "2026-10-16", "value": 15},
                         {"date_from": "2026-10-19", "date_to": "2026-10-19", "value": None}])
    assert desired(p, at(2026, 10, 14, 12)) == 15   # ferie
    assert desired(p, at(2026, 10, 19, 12)) == 17   # undtagelse uden værdi = standard
    assert desired(p, at(2026, 10, 20, 12)) == 21


def test_no_default_means_no_wish():
    p = prog([{"days": HVERDAG, "start": "06:00", "end": "22:00", "value": 1}], default=None)
    assert desired(p, at(2026, 10, 5, 3)) is None


def test_changes_lists_transitions_in_local_time_across_dst():
    # Sommertid slutter søndag 25.10.2026 — 06:00 skal stadig være 06:00 lokal tid
    p = prog([{"days": [1, 2, 3, 4, 5, 6, 7], "start": "06:00", "end": "22:00", "value": 21}])
    ch = changes(p, at(2026, 10, 24, 12), days=2)
    assert [(t.astimezone(TZ).strftime("%d %H:%M"), v) for t, v in ch] == [
        ("24 12:00", 21), ("24 22:00", 17), ("25 06:00", 21), ("25 22:00", 17), ("26 06:00", 21)]
    assert ch[2][0].utcoffset().total_seconds() == 3600  # vintertid efter skiftet


def test_week_segments_for_display():
    p = prog([{"days": HVERDAG, "start": "06:00", "end": "22:00", "value": 21}])
    week = week_segments(p, date(2026, 10, 5))
    assert week[0] == [{"from": 0, "to": 360, "value": 17}, {"from": 360, "to": 1320, "value": 21},
                       {"from": 1320, "to": 1440, "value": 17}]
    assert week[5] == [{"from": 0, "to": 1440, "value": 17}]


def test_parse_hhmm():
    assert parse_hhmm("00:00") == 0 and parse_hhmm("24:00") == 1440 and parse_hhmm("23:59") == 1439
    for bad in ("24:01", "7:00", "12:60", ""):
        with pytest.raises(ValueError, match="klokkeslæt"):
            parse_hhmm(bad)


# --- TID-2: sommertid (Europe/Copenhagen) — forår 2026-03-29 02:00→03:00, efterår 2026-10-25 03:00→02:00 -------------

from datetime import timezone  # noqa: E402


def utc(y, m, d, hh, mm=0, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=timezone.utc)


def _timeline(p, start_utc, end_utc, step_s=60):
    """Værdiskift minut for minut i [start, slut): [(lokal tid, værdi)], hver gang værdien ændres."""
    seen = []
    t = start_utc.timestamp()
    while t < end_utc.timestamp():
        v = desired(p, datetime.fromtimestamp(t, timezone.utc))
        if not seen or seen[-1][1] != v:
            seen.append((datetime.fromtimestamp(t, TZ).strftime("%H:%M %z"), v))
        t += step_s
    return seen


def test_spring_forward_nonexistent_start_moves_forward_by_the_gap():
    """RFC 5545 §3.3.5: 02:30 findes ikke 29.3.2026 — det gælder 03:30 (hullets længde frem), ikke 03:00."""
    p = prog([{"days": [7], "start": "02:30", "end": "05:00", "value": 21}], default=17)
    assert _timeline(p, utc(2026, 3, 29, 0, 0), utc(2026, 3, 29, 4, 0)) == [("01:00 +0100", 17), ("03:30 +0200", 21), ("05:00 +0200", 17)]
    assert desired(p, utc(2026, 3, 29, 1, 29)) == 17      # 03:29 lokal: endnu ikke
    assert desired(p, utc(2026, 3, 29, 1, 30)) == 21      # 03:30 lokal


def test_spring_forward_nonexistent_end_moves_forward_by_the_gap():
    p = prog([{"days": [7], "start": "01:00", "end": "02:30", "value": 21}], default=17)
    assert _timeline(p, utc(2026, 3, 28, 23, 0), utc(2026, 3, 29, 4, 0)) == [("00:00 +0100", 17), ("01:00 +0100", 21), ("03:30 +0200", 17)]


def test_spring_forward_period_inside_the_gap_runs_an_hour_later_with_the_same_length():
    """02:15-02:45 findes ikke; start og slut flyttes ens og perioden udføres 03:15-03:45 (hverken sprunget over eller nulstillet)."""
    p = prog([{"days": [7], "start": "02:15", "end": "02:45", "value": 21}], default=17)
    assert _timeline(p, utc(2026, 3, 29, 0, 0), utc(2026, 3, 29, 4, 0)) == [("01:00 +0100", 17), ("03:15 +0200", 21), ("03:45 +0200", 17)]
    # dagen efter, hvor 02:15 findes: uændret
    p2 = prog([{"days": [1], "start": "02:15", "end": "02:45", "value": 21}], default=17)
    assert _timeline(p2, utc(2026, 3, 30, 0, 0), utc(2026, 3, 30, 2, 0)) == [("02:00 +0200", 17), ("02:15 +0200", 21), ("02:45 +0200", 17)]


def test_spring_forward_existing_times_are_unaffected_and_each_value_is_written_once():
    p = prog([{"days": [7], "start": "00:00", "end": "02:30", "value": 21},
              {"days": [7], "start": "03:00", "end": "04:00", "value": 25}], default=17)
    seen = _timeline(p, utc(2026, 3, 28, 23, 30), utc(2026, 3, 29, 3, 0))
    # 21 til 02:30→03:30 (flyttet), 25 fra 03:00 vinder i listen (senere), så 21→25 kl. 03:00, 17 først efter 04:00
    assert [v for _, v in seen] == [21, 25, 17] and seen[-1][0].startswith("04:00")


def test_spring_forward_changes_list_the_shifted_times():
    p = prog([{"days": [7], "start": "02:30", "end": "05:00", "value": 21}], default=17)
    ch = changes(p, at(2026, 3, 29, 0, 0), days=1)
    assert [(t.astimezone(TZ).strftime("%H:%M"), v) for t, v in ch] == [("00:00", 17), ("03:30", 21), ("05:00", 17)]
    p2 = prog([{"days": [7], "start": "02:15", "end": "02:45", "value": 21}], default=17)
    assert [(t.astimezone(TZ).strftime("%H:%M"), v) for t, v in changes(p2, at(2026, 3, 29, 0, 0), days=1)] == [
        ("00:00", 17), ("03:15", 21), ("03:45", 17)]


def test_spring_forward_overnight_period_ending_in_the_gap():
    p = prog([{"days": [6], "start": "22:00", "end": "02:30", "value": 21}], default=17)    # lørdag nat → søndag 29.3.
    seen = _timeline(p, utc(2026, 3, 28, 20, 0), utc(2026, 3, 29, 3, 0))
    assert seen == [("21:00 +0100", 17), ("22:00 +0100", 21), ("03:30 +0200", 17)]


def test_spring_forward_period_that_ends_before_its_shifted_start_is_not_run():
    """02:30-03:10: start flyttes til 03:30, slut 03:10 findes — perioden bliver negativ og udføres ikke (ingen halv periode)."""
    p = prog([{"days": [7], "start": "02:30", "end": "03:10", "value": 21}], default=17)
    assert _timeline(p, utc(2026, 3, 29, 0, 0), utc(2026, 3, 29, 3, 0)) == [("01:00 +0100", 17)]


def test_fall_back_period_inside_the_repeated_hour_does_not_toggle_or_repeat():
    """02:30-04:00 var 'til, fra, til' (værdien skrevet tre gange), fordi vægurtiden 02:00-03:00 gennemløbes to gange."""
    p = prog([{"days": [7], "start": "02:30", "end": "04:00", "value": 21}], default=17)   # søndag 25.10.
    seen = []
    t = utc(2026, 10, 24, 23, 30)    # 01:30 lokal (sommertid)
    while t < utc(2026, 10, 25, 4, 0):
        v = desired(p, t)
        if not seen or seen[-1][1] != v:
            seen.append((t.astimezone(TZ).strftime("%H:%M %z"), v))
        t = datetime.fromtimestamp(t.timestamp() + 60, timezone.utc)
    assert seen == [("01:30 +0200", 17), ("02:30 +0200", 21), ("04:00 +0100", 17)]


def test_fall_back_repeated_hour_holds_the_state_from_the_end_of_the_first_pass():
    p = prog([{"days": [7], "start": "00:00", "end": "02:30", "value": 21}], default=17)
    assert desired(p, utc(2026, 10, 24, 23, 59)) == 21          # 01:59 CEST
    assert desired(p, utc(2026, 10, 25, 0, 29)) == 21           # 02:29 CEST (første gennemløb)
    assert desired(p, utc(2026, 10, 25, 0, 30)) == 17           # 02:30 CEST: periodens slutning
    assert desired(p, utc(2026, 10, 25, 1, 0)) == 17            # 02:00 CET (gentagelsen): ikke "til" igen
    assert desired(p, utc(2026, 10, 25, 1, 29)) == 17           # 02:29 CET
    assert desired(p, utc(2026, 10, 25, 2, 0)) == 17            # 03:00 CET


def test_fall_back_changes_list_a_repeated_wall_time_once():
    p = prog([{"days": [7], "start": "02:30", "end": "04:00", "value": 21}], default=17)
    ch = changes(p, at(2026, 10, 25, 0, 0), days=1)
    assert [(t.astimezone(TZ).strftime("%H:%M %z"), v) for t, v in ch] == [
        ("00:00 +0200", 17), ("02:30 +0200", 21), ("04:00 +0100", 17)]


def test_day_before_and_after_the_shift_are_unaffected():
    p = prog([{"days": [1, 2, 3, 4, 5, 6, 7], "start": "02:30", "end": "03:30", "value": 21}], default=17)
    assert desired(p, at(2026, 3, 28, 2, 45)) == 21 and desired(p, at(2026, 3, 30, 2, 45)) == 21
    assert desired(p, at(2026, 10, 24, 2, 45)) == 21 and desired(p, at(2026, 10, 26, 2, 45)) == 21


def test_changes_starting_in_the_repeated_hour_does_not_list_the_past():
    """Reviewer 5: sorteret/afgrænset efter tidsstempel. Fra 02:10 (vintertid, anden gennemløb) ligger 02:30 (sommertid) i fortiden."""
    p = prog([{"days": [7], "start": "02:30", "end": "04:00", "value": 21}], default=17)
    start = utc(2026, 10, 25, 1, 10).astimezone(TZ)          # 02:10 CET, fold=1
    assert start.fold == 1
    ch = changes(p, start, days=1)
    assert [(t.astimezone(TZ).strftime("%H:%M %z"), v) for t, v in ch] == [("02:10 +0100", 21), ("04:00 +0100", 17)]
    assert all(a[0].timestamp() < b[0].timestamp() for a, b in zip(ch, ch[1:]))


def test_changes_are_strictly_increasing_in_time_across_both_shifts():
    p = prog([{"days": [1, 2, 3, 4, 5, 6, 7], "start": "01:30", "end": "03:30", "value": 21},
              {"days": [1, 2, 3, 4, 5, 6, 7], "start": "02:00", "end": "02:45", "value": 25}], default=17)
    for day in (at(2026, 3, 28, 12), at(2026, 10, 24, 12)):
        ts = [t.timestamp() for t, _ in changes(p, day, days=3)]
        assert ts == sorted(ts) and len(ts) == len(set(ts))


def test_changes_agree_with_desired_minute_by_minute_across_both_shifts():
    """Ingen skrivning gentages eller springes over: de skift, changes() lover, er præcis dem desired() viser, døgnet rundt."""
    p = prog([{"days": [1, 2, 3, 4, 5, 6, 7], "start": "01:30", "end": "03:30", "value": 21},
              {"days": [1, 2, 3, 4, 5, 6, 7], "start": "02:15", "end": "02:45", "value": 25},
              {"days": [1, 2, 3, 4, 5, 6, 7], "start": "22:00", "end": "02:10", "value": 30}], default=17)
    for day in (at(2026, 3, 28, 12), at(2026, 10, 24, 12)):
        start = day.timestamp()
        listed = [(t.timestamp(), v) for t, v in changes(p, day, days=3)]
        seen = []
        for k in range(0, 3 * 24 * 60):
            t = start + k * 60
            v = desired(p, datetime.fromtimestamp(t, timezone.utc))
            if not seen or seen[-1][1] != v:
                seen.append((t, v))
        assert [v for _, v in seen] == [v for _, v in listed]
        assert all(abs(a - b) <= 60 for (a, _), (b, _) in zip(seen[1:], listed[1:]))
