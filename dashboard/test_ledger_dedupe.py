"""
Offline tests for RULE 55 — one ledger row per fixture, even when the feed changes its ids.
Runs against TEMPORARY ledgers built here; the real dashboard/ledger.csv is never written.

    ./.venv/bin/python dashboard/test_ledger_dedupe.py

The fixtures below are modelled on what actually happened on 2026-12-02, when FotMob died
and the fixture feed fell back to ESPN: every fixture had a FotMob-keyed row locked in July
and gained an ESPN-keyed one. They are built here rather than copied from the real ledger,
because the real one is cleaned on its first build, after which a copy would test nothing.
"""
import os, sys, csv, shutil, tempfile
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_dashboard as B
import forecast as FC

PASS = FAIL = 0
REAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ledger.csv")
def _fp(p):
    if not os.path.exists(p): return None
    st = os.stat(p)
    with open(p) as f: return (st.st_size, st.st_mtime, f.read())
BEFORE = _fp(REAL)

def check(name, fn):
    global PASS, FAIL
    try: fn()
    except Exception as e:
        print(f"  FAIL {name}: {type(e).__name__}: {e}"); FAIL += 1; return
    print(f"  ok   {name}"); PASS += 1
def _assert(c, msg="assertion failed"):
    if not c: raise AssertionError(msg)

S = "2026/27"
JULY, DEC2 = "2026-07-24T21:29+00:00", "2026-12-02T00:07+00:00"
def row(fid, home, away, **kw):
    r = {"key": f"{S}|#{fid}", "season": S, "fixture_id": fid, "gw": "10",
         "home": home, "away": away, "kickoff": "Sat", "late": ""}
    r.update(kw); return r

def fixtures():
    """Rows in file order, the duplicate pattern of the real ledger plus two controls."""
    return [
        # 1. played BEFORE the switch: the FotMob row has the real forecast and grade; the
        #    ESPN row was first seen after full time - a late retrodiction, graded anyway.
        row("5795001", "Arsenal", "Leeds", kickoff_utc="2026-11-21T15:00:00+00:00",
            pred_at=JULY, pred_h="60", pred_d="23", pred_a="17",
            close_at="2026-11-21T09:00+00:00", close_h="64", close_d="21", close_a="15",
            kal_at="2026-11-21T10:00+00:00", kal_h="66", kal_d="20", kal_a="14",
            line_h="65", line_d="20", line_a="15", result="2-0", outcome="H",
            graded="2026-11-21T19:00+00:00", brier_model="0.1962", brier_kalshi="0.1752",
            code_commit="aaa", data_version="2026-05-24:3010"),
        # 2. played AFTER the switch: the FotMob row stopped updating on Dec 2 (stale close,
        #    never graded); the ESPN row carried the closing numbers and the grade.
        row("5795002", "Chelsea", "Hull", kickoff_utc="2026-12-13T15:00:00+00:00",
            pred_at=JULY, pred_h="70", pred_d="18", pred_a="12",
            close_at="2026-11-29T19:36+00:00", close_h="69", close_d="19", close_a="12",
            line_h="72", line_d="17", line_a="11", code_commit="aaa"),
        # 3. kicked off between the FotMob row's last update and the switch: the forecast is
        #    on the FotMob row, the result only on the late ESPN row. Never graded.
        row("5795003", "Coventry", "Ipswich", kickoff_utc="2026-12-01T20:00:00+00:00",
            pred_at=JULY, pred_h="45", pred_d="28", pred_a="27",
            close_at="2026-11-29T19:36+00:00", close_h="44", close_d="28", close_a="28",
            kal_at="2026-11-30T17:15+00:00", kal_h="47", kal_d="27", kal_a="26",
            code_commit="aaa"),
        # 4. control: two rows that DISAGREE on the result must not be merged
        row("5795004", "Brentford", "Fulham", kickoff_utc="2026-11-08T15:00:00+00:00",
            pred_at=JULY, pred_h="40", pred_d="30", pred_a="30", result="1-1", outcome="D",
            graded="2026-11-08T19:00+00:00"),
        # 5. control: the same pairing in ANOTHER season is a different fixture
        dict(row("5795005", "Everton", "Spurs", kickoff_utc="2026-10-03T15:00:00+00:00",
                 pred_at=JULY, pred_h="35", pred_d="30", pred_a="35")),
        # --- the ESPN rows, appended on 2026-12-02 ---
        row("401000001", "Arsenal", "Leeds", kickoff_utc="2026-11-21T15:00:00+00:00",
            late="1", pred_at=DEC2, pred_h="61", pred_d="22", pred_a="17",
            result="2-0", outcome="H", graded=DEC2, brier_model="0.2210",
            code_commit="bbb", data_version="2026-12-01:3024"),
        row("401000002", "Chelsea", "Hull", kickoff_utc="2026-12-13T15:00:00+00:00",
            pred_at=DEC2, pred_h="66", pred_d="20", pred_a="14",
            close_at="2026-12-13T01:46+00:00", close_h="63", close_d="21", close_a="16",
            kal_at="2026-12-13T10:10+00:00", kal_h="67", kal_d="19", kal_a="14",
            line_h="68", line_d="19", line_a="13", result="0-2", outcome="A",
            graded="2026-12-13T19:00+00:00", brier_model="1.1786", brier_kalshi="1.2006",
            code_commit="bbb", data_version="2026-12-01:3024"),
        row("401000003", "Coventry", "Ipswich", kickoff_utc="2026-12-01T20:00:00+00:00",
            late="1", pred_at=DEC2, pred_h="50", pred_d="27", pred_a="23",
            result="2-0", outcome="H", graded=DEC2, code_commit="bbb"),
        row("401000004", "Brentford", "Fulham", kickoff_utc="2026-11-08T15:00:00+00:00",
            late="1", pred_at=DEC2, pred_h="41", pred_d="30", pred_a="29", result="2-1",
            outcome="H", graded=DEC2),
        dict(row("401000005", "Everton", "Spurs", kickoff_utc="2027-10-03T15:00:00+00:00",
                 pred_at="2027-07-20T10:00+00:00", pred_h="36", pred_d="30", pred_a="34"),
             season="2027/28", key="2027/28|#401000005"),
    ]

def write(path, rs):
    cols = []
    for r in rs:
        cols += [c for c in r if c not in cols]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols); w.writeheader()
        for r in rs: w.writerow(r)

def main():
    tmp = tempfile.mkdtemp(prefix="ledger_dedupe_")
    path = os.path.join(tmp, "ledger.csv")
    write(path, fixtures())
    orig = {r["key"]: r for r in B.read_csv(path)}
    once = B._collapse_duplicates({k: dict(v) for k, v in orig.items()}, path)
    twice = B._collapse_duplicates({k: dict(v) for k, v in once.items()}, path)
    by = {(r["season"], r["home"], r["away"]): r for r in once.values()}
    get = lambda h, a, s=S: by[(s, h, a)]

    print("=== one row per fixture ===")
    check("10 rows in, 7 out (3 duplicate pairs folded, 1 conflict pair kept, 1 control)",
          lambda: _assert(len(orig) == 10 and len(once) == 7, f"{len(orig)} -> {len(once)}"))
    check("running it again changes nothing", lambda: _assert(twice == once))
    check("the same pairing in another season is NOT merged",
          lambda: _assert(("2027/28", "Everton", "Spurs") in by and (S, "Everton", "Spurs") in by))
    check("rows that disagree on the result are both kept, untouched",
          lambda: _assert(sum(1 for r in once.values() if r["home"] == "Brentford") == 2
                          and all(once[k] == orig[k] for k in once if once[k]["home"] == "Brentford")))
    check("a merged row takes the slot of the fixture's first row (file order kept)",
          lambda: _assert([r["home"] for r in once.values()][:3] == ["Arsenal", "Chelsea", "Coventry"]))
    check("a merged row carries the current feed's key and id",
          lambda: _assert(get("Chelsea", "Hull")["key"] == f"{S}|#401000002"
                          and get("Chelsea", "Hull")["fixture_id"] == "401000002"))

    print("\n=== each field comes from the row that holds the honest value ===")
    a, c, v = get("Arsenal", "Leeds"), get("Chelsea", "Hull"), get("Coventry", "Ipswich")
    check("opening lock is the EARLIEST on-time one, not the Dec 2 relock",
          lambda: _assert(all(r["pred_at"] == JULY for r in (a, c, v))
                          and c["pred_h"] == "70" and c["code_commit"] == "aaa"))
    check("a late retrodiction never wins: merged rows are on time",
          lambda: _assert(not a["late"] and not c["late"] and not v["late"]))
    check("played before the switch: the original grade is kept exactly",
          lambda: _assert(float(a["brier_model"]) == 0.1962 and float(a["brier_kalshi"]) == 0.1752
                          and a["graded"] == "2026-11-21T19:00+00:00"))
    check("played after the switch: closing, Kalshi and grade come from the live row",
          lambda: _assert(c["close_h"] == "63" and c["kal_h"] == "67" and c["line_h"] == "68"
                          and c["result"] == "0-2"))
    check("...and its grade is what the writer itself would give",
          lambda: _assert(float(c["brier_model"]) == B._brier([.63, .21, .16], "A")
                          and float(c["brier_kalshi"]) == B._brier([.67, .19, .14], "A")))
    check("the game that fell between feeds is graded on its pre-kickoff numbers",
          lambda: _assert(v["result"] == "2-0" and v["graded"] == DEC2
                          and float(v["brier_model"]) == B._brier([.44, .28, .28], "H")
                          and float(v["brier_kalshi"]) == B._brier([.47, .27, .26], "H")))
    check("nothing recorded after kickoff fed a grade (Coventry: close + Kalshi pre-KO)",
          lambda: _assert(v["close_at"] < v["kickoff_utc"][:16] + "+00:00"
                          and v["kal_at"] < v["kickoff_utc"][:16] + "+00:00"))

    print("\n=== safe ===")
    bak = path + ".pre-rule55.bak"
    check("a backup of the pre-merge file exists", lambda: _assert(os.path.exists(bak)))
    before = open(bak).read()
    B._collapse_duplicates({k: dict(v) for k, v in orig.items()}, path)
    check("a later run never overwrites that backup", lambda: _assert(open(bak).read() == before))
    check("the backup holds both rows of each pair",
          lambda: _assert("5795002" in before and "401000002" in before))

    print("\n=== the writer: a feed that changes ids keeps ONE row ===")
    ko = datetime.now(timezone.utc) + timedelta(days=3)
    def match(fid, **kw):
        m = {"home": "Arsenal", "away": "Leeds", "time": "Sat", "utc": ko.isoformat(),
             "ph": 60, "pd": 23, "pa": 17, "fixture_id": fid, "finished": False,
             "live": False, "result": None, "kalshi": None, "mkt": None}
        m.update(kw); return m
    model = {"cutoff": "2026-10-07", "date_max": "2026-10-06", "n_matches": 3040,
             "window_years": 8, "decay_base": 8.0, "decay_span": 3.0, "ridge": 8.0}
    wdir = tempfile.mkdtemp(prefix="ledger_writer_")
    def run(m, at):
        saved = B.HERE; B.HERE = wdir
        try: return B.record_ledger([{"gw": 6, "matches": [m]}], at, model=model)
        finally: B.HERE = saved
    def rows_now():
        with open(os.path.join(wdir, "ledger.csv")) as f: return list(csv.DictReader(f))
    t0 = (ko - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M+00:00")
    t1 = (ko - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M+00:00")
    t2 = (ko + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M+00:00")
    run(match("5795999"), t0)
    run(match("401999999", ph=55, pd=25, pa=20), t1)
    after_switch = rows_now()
    check("after the id changes there is still exactly one row",
          lambda: _assert(len(after_switch) == 1, f"{len(after_switch)} rows"))
    check("it carries the new id and key",
          lambda: _assert(after_switch[0]["fixture_id"] == "401999999"
                          and after_switch[0]["key"] == FC.fixture_key(FC.season_of(ko.isoformat()),
                                                                       "Arsenal", "Leeds", "401999999")))
    check("its opening lock is the one made under the OLD id",
          lambda: _assert(after_switch[0]["pred_at"] == t0 and after_switch[0]["pred_h"] == "60"))
    check("its closing number kept updating under the new id",
          lambda: _assert(after_switch[0]["close_h"] == "55" and after_switch[0]["close_at"] == t1))
    run(match("401999999", finished=True, result="1-0"), t2)
    graded = rows_now()
    check("graded once, on time, still one row",
          lambda: _assert(len(graded) == 1 and graded[0]["result"] == "1-0"
                          and not graded[0]["late"] and graded[0]["graded"] == t2))
    check("graded on the closing number",
          lambda: _assert(float(graded[0]["brier_model"]) == B._brier([.55, .25, .20], "H")))

    shutil.rmtree(tmp, ignore_errors=True); shutil.rmtree(wdir, ignore_errors=True)
    print("\n=== the real ledger was never written ===")
    check("dashboard/ledger.csv byte-identical", lambda: _assert(_fp(REAL) == BEFORE))
    print(f"\n{PASS} passed, {FAIL} failed")
    return FAIL

if __name__ == "__main__":
    sys.exit(1 if main() else 0)
