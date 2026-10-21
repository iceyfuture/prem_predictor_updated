"""
Offline tests for RULE 53 -- translating fixture ids to ESPN ids before asking ESPN for a box
score. No network: _espn_events_raw is replaced with a fake for every test.

When fixtures moved to FotMob, three callers kept handing FotMob's match ids to ESPN's summary
endpoint, which returned nothing. The corners model folded in "+0 from this season", 56
team-corners props were locked and never graded, and team_match_2026_27.csv carried 19 empty
columns -- all while source health reported 100%.

    ./.venv/bin/python dashboard/test_espn_ids.py
"""
import os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import feeds

PASS = FAIL = 0


def check(name, fn):
    global PASS, FAIL
    try:
        fn()
        print(f"  ok   {name}"); PASS += 1
    except Exception as e:
        print(f"  FAIL {name}: {type(e).__name__}: {e}"); FAIL += 1


def _assert(c):
    if not c:
        raise AssertionError("assertion failed")


def fx(fid, home, away, utc, finished=True):
    return {"id": fid, "home": home, "away": away, "utc": utc, "finished": finished}


def with_espn(days_to_events, fn):
    """Run fn with _espn_events_raw answering from a fixed {YYYYMMDD: [events]} table."""
    calls = []
    real = feeds._espn_events_raw

    def fake(*a, days=None, **kw):
        calls.append(sorted(days or []))
        out = []
        for d in days or []:
            out += days_to_events.get(d, [])
        return out
    feeds._espn_events_raw = fake
    try:
        return fn(), calls
    finally:
        feeds._espn_events_raw = real


def main():
    ESPN = {"20260821": [{"id": "401879301", "home": "Arsenal", "away": "Coventry"}],
            "20260822": [{"id": "401879302", "home": "Hull", "away": "Man United"}]}

    print("=== FotMob ids are translated to ESPN ids ===")
    ev = [fx("5795363", "Arsenal", "Coventry", "2026-08-21T19:00:00Z"),
          fx("5795364", "Hull", "Man United", "2026-08-22T11:30:00Z")]
    ids, calls = with_espn(ESPN, lambda: feeds.espn_ids_for(ev))
    check("each finished fixture maps to its ESPN id",
          lambda: _assert(ids == {"5795363": "401879301", "5795364": "401879302"}))
    check("only the fixtures' own days are requested when they all match",
          lambda: _assert(calls == [["20260821", "20260822"]]))

    print("\n=== matching is on the ORDERED pair ===")
    rev = [fx("9", "Coventry", "Arsenal", "2026-08-21T19:00:00Z")]
    ids2, _ = with_espn(ESPN, lambda: feeds.espn_ids_for(rev))
    check("the reverse fixture does not pick up the home fixture's id",
          lambda: _assert(ids2 == {}))

    print("\n=== a rescheduled game is still found ===")
    moved = [fx("7", "Arsenal", "Coventry", "2026-08-20T19:00:00Z")]   # feed says a day early
    ids3, calls3 = with_espn(ESPN, lambda: feeds.espn_ids_for(moved))
    check("an unmatched fixture is retried a day either side",
          lambda: _assert(ids3 == {"7": "401879301"}))
    check("the retry asks for the neighbouring days",
          lambda: _assert(["20260819", "20260821"] in calls3))

    print("\n=== only finished fixtures are translated ===")
    mix = [fx("1", "Arsenal", "Coventry", "2026-08-21T19:00:00Z", finished=False)]
    ids4, calls4 = with_espn(ESPN, lambda: feeds.espn_ids_for(mix))
    check("an unfinished fixture is skipped", lambda: _assert(ids4 == {}))
    check("and costs no request", lambda: _assert(calls4 == []))

    print("\n=== the ESPN fallback still works ===")
    espn_mode = [fx("401879301", "Arsenal", "Coventry", "2026-08-21T19:00:00Z")]
    ids5, _ = with_espn(ESPN, lambda: feeds.espn_ids_for(espn_mode))
    check("an ESPN id maps to itself", lambda: _assert(ids5 == {"401879301": "401879301"}))

    print("\n=== a failed ESPN request degrades, never crashes ===")
    real = feeds._espn_events_raw
    feeds._espn_events_raw = lambda *a, **k: (_ for _ in ()).throw(OSError("network down"))
    try:
        check("an outage returns an empty map", lambda: _assert(feeds.espn_ids_for(ev) == {}))
    finally:
        feeds._espn_events_raw = real

    print("\n=== espn_match_stats refuses a missing id ===")
    check("None returns None without a request",
          lambda: _assert(feeds.espn_match_stats(None) is None))
    check("an empty string returns None",
          lambda: _assert(feeds.espn_match_stats("") is None))

    print("\n=== no caller hands ESPN a raw fixture id again ===")
    root = os.path.dirname(HERE)
    offenders = []
    for dirpath, _, files in os.walk(root):
        if ".venv" in dirpath:
            continue
        for fn in files:
            if fn.endswith(".py") and not fn.startswith("test_"):
                src = open(os.path.join(dirpath, fn), encoding="utf-8", errors="ignore").read()
                if re.search(r"espn_match_stats\(\s*e\[", src):
                    offenders.append(fn)
    check(f"no espn_match_stats(e[...]) call anywhere ({offenders or 'none'})",
          lambda: _assert(not offenders))

    print(f"\n  {PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
