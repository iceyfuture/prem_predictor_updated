"""
Offline tests for RULE 57 — real free transfers, and the XI/captain shown for your own squad.
No network.

    ./.venv/bin/python dashboard/test_fpl_lineup.py
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fpl_transfers as T

PASS = FAIL = 0
def check(name, fn):
    global PASS, FAIL
    try: fn()
    except Exception as e:
        print(f"  FAIL {name}: {type(e).__name__}: {e}"); FAIL += 1; return
    print(f"  ok   {name}"); PASS += 1
def _assert(c, msg="assertion failed"):
    if not c: raise AssertionError(msg)

# the user's real GW1-16 transfer counts (FPL history, 2026/27)
REAL = [0, 1, 2, 0, 1, 3, 0, 0, 0, 0, 5, 1, 0, 0, 4, 0]
hist = [{"event": g + 1, "event_transfers": n} for g, n in enumerate(REAL)]

def main():
    print("=== free transfers, replayed from history ===")
    check("the user's real history gives 2 for GW17 (none made in GW16)",
          lambda: _assert(T.free_transfers(hist, [], 17) == 2))
    check("they banked up to the cap of 5 before GW11's five moves",
          lambda: _assert(T.free_transfers(hist, [], 11) == 5))
    check("five idle weeks never exceed 5",
          lambda: _assert(T.free_transfers([{"event": g, "event_transfers": 0} for g in range(1, 12)], [], 12) == 5))
    check("a hit week leaves 1 next week, never a negative bank",
          lambda: _assert(T.free_transfers(hist, [], 4) == 1))
    check("a wildcard week spends none",
          lambda: _assert(T.free_transfers([{"event": 1, "event_transfers": 0}, {"event": 2, "event_transfers": 9}],
                                           [{"name": "wildcard", "event": 2}], 3) == 2))
    check("transfers already made for the target week are subtracted",
          lambda: _assert(T.free_transfers(hist, [], 17, pending=1) == 1))
    check("no history -> 1, the old behaviour",
          lambda: _assert(T.free_transfers([], [], 17) == 1))

    print("\n=== the lineup ===")
    def P(name, pos, proj, ps=0.0, out=False):
        d = {"name": name, "pos": pos, "team": "X", "proj": proj, "projs": [proj, proj, proj],
             "p_score_shown": ps}
        if out: d["unavailable"] = True
        return d
    sq = [P("GK1", "GK", 3.0), P("GK2", "GK", 2.0),
          P("D1", "DEF", 3.6, ps=0.12), P("D2", "DEF", 3.3), P("D3", "DEF", 3.2), P("D4", "DEF", 2.5),
          P("D5", "DEF", 1.0),
          P("M1", "MID", 4.3, ps=0.26), P("M2", "MID", 3.9), P("M3", "MID", 3.8), P("M4", "MID", 3.7),
          P("M5", "MID", 3.5), P("F1", "FWD", 3.9, ps=0.45), P("F2", "FWD", 3.5), P("F3", "FWD", 0, out=True)]
    L = T.lineup(sq, {"DEF": 0.33, "MID": 0.62, "FWD": 0.89})
    pos = [p["pos"] for p in L["xi"]]
    check("eleven players: one keeper, a legal shape",
          lambda: _assert(len(L["xi"]) == 11 and pos.count("GK") == 1 and 3 <= pos.count("DEF") <= 5
                          and 2 <= pos.count("MID") <= 5 and 1 <= pos.count("FWD") <= 3))
    check("the better keeper starts, the other is first on the bench",
          lambda: _assert("GK1" in [p["name"] for p in L["xi"]] and L["bench"][0]["name"] == "GK2"))
    check("an injured player never starts and goes to the end of the bench",
          lambda: _assert(L["bench"][-1]["name"] == "F3" and "F3" not in [p["name"] for p in L["xi"]]))
    # M1 4.3 raw loses (1-0.62) x 0.26 x 5 = 0.49 -> 3.81, so M2's clean 3.9 takes the armband
    check("captain = highest CORRECTED projection (M2 3.9 beats M1 4.3 raw -> 3.81)",
          lambda: _assert(L["captain"] == "M2" and L["vice"] == "M1"))
    raw = T.lineup(sq, None)
    check("without the correction the defender's inflated goal chance is left in (D1 3.6)",
          lambda: _assert(next(p for p in raw["xi"] if p["name"] == "D1")["v"] == 3.6))
    check("with it, D1 loses (1-0.33) x 0.12 x 6 = 0.48",
          lambda: _assert(abs(next(p for p in L["xi"] + L["bench"] if p["name"] == "D1")["v"] - 3.12) < 0.01))
    check("points include the captain twice",
          lambda: _assert(abs(L["points"] - (sum(p["v"] for p in L["xi"]) + max(p["v"] for p in L["xi"]))) < 0.1))
    check("an empty squad returns None, not a crash", lambda: _assert(T.lineup([], {}) is None))

    print("\n=== the page ===")
    html = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")).read()
    check("the transfers panel renders the lineup block",
          lambda: _assert("const lineupHtml=" in html and "${lineupHtml}" in html))
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "build_dashboard.py")).read()
    check("the planner no longer hard-codes one free transfer",
          lambda: _assert("free_transfers=n_free" in src and "free_transfers=1," not in src))
    print(f"\n{PASS} passed, {FAIL} failed")
    return FAIL

if __name__ == "__main__":
    sys.exit(1 if main() else 0)
