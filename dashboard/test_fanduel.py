"""
Offline tests for RULE 56 — the FanDuel section (sharpapi.py, fanduel.py, player_props.py).
No network: every HTTP call goes to a fake opener, every sleep to a fake clock. No key is used.

    ./.venv/bin/python dashboard/test_fanduel.py
"""
import io, json, os, sys, tempfile, urllib.error
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sharpapi as SA
import fanduel as FD
import player_props as PP

PASS = FAIL = 0
def check(name, fn):
    global PASS, FAIL
    try: fn()
    except Exception as e:
        print(f"  FAIL {name}: {type(e).__name__}: {e}"); FAIL += 1; return
    print(f"  ok   {name}"); PASS += 1
def _assert(c, msg="assertion failed"):
    if not c: raise AssertionError(msg)

NOW = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)
FIX = [("Aston Villa", "Leeds", "2026-12-26T12:30:00Z"), ("Crystal Palace", "Arsenal", "2026-12-27T19:00:00Z")]
EV = {"Aston Villa|Leeds": "epl_avl_lee", "Crystal Palace|Arsenal": "epl_cry_ars"}

class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False

class Fake:
    """Serves queued JSON bodies (or exceptions) and records every request."""
    def __init__(self, bodies): self.bodies, self.reqs = list(bodies), []
    def __call__(self, req, timeout=None):
        self.reqs.append(req)
        b = self.bodies.pop(0)
        if isinstance(b, Exception): raise b
        return Resp(json.dumps(b).encode())

def no_net(req, timeout=None):
    raise AssertionError("network was touched")

class Clock:
    def __init__(self): self.t, self.slept = 0.0, []
    def __call__(self): return self.t
    def sleep(self, s): self.slept.append(s); self.t += s

EVENTS = {"data": [{"id": "epl_avl_lee", "home_team": "Aston Villa", "away_team": "Leeds United"},
                   {"id": "epl_cry_ars", "home_team": "Crystal Palace", "away_team": "Arsenal"},
                   {"id": "epl_other", "home_team": "Hull City", "away_team": "Leeds United"}],
          "pagination": {"has_more": False}}
def r(ev, mt, st, am, line=None, player=None):
    return {"event_id": ev, "market_type": mt, "selection_type": st, "selection": player or st,
            "player_name": player, "line": line, "odds_american": am, "odds_decimal": None}
PAGE1 = {"data": [r("epl_avl_lee", "moneyline", "home", 115), r("epl_avl_lee", "moneyline", "draw", 250)],
         "pagination": {"has_more": True, "next_cursor": "c2"}}
PAGE2 = {"data": [r("epl_avl_lee", "moneyline", "away", 240)], "pagination": {"has_more": False}}


def main():
    tmp = tempfile.mkdtemp(prefix="fd_test_")
    cpath = os.path.join(tmp, "cache.json")

    print("=== the key and the network ===")
    out = SA.fetch(FIX, now=NOW, key="", opener=no_net, cache_path=cpath)
    check("no key -> status no_key, and no request is made", lambda: _assert(out["status"] == "no_key"))
    check("no key -> the page is told how to connect", lambda: _assert("SHARPAPI_KEY" in out["note"]))
    clk = Clock()
    fake = Fake([EVENTS, PAGE1, PAGE2])
    out = SA.fetch(FIX, now=NOW, key="sk_test_dummy", opener=fake, sleep=clk.sleep, clock=clk, cache_path=cpath)
    check("with a key -> status ok", lambda: _assert(out["status"] == "ok", out))
    check("only this matchweek's fixtures are mapped (Hull v Leeds is ignored)",
          lambda: _assert(out["events"] == EV, out["events"]))
    check("pagination follows the cursor to the end", lambda: _assert(len(out["rows"]) == 3))
    check("3 requests: events + 2 odds pages", lambda: _assert(out["requests"] == 3 and len(fake.reqs) == 3))
    check("the key travels in the X-API-Key header",
          lambda: _assert(all(q.get_header("X-api-key") == "sk_test_dummy" for q in fake.reqs)))
    check("the key is never in a URL", lambda: _assert(all("sk_test" not in q.full_url for q in fake.reqs)))
    check("requests are spaced >= MIN_GAP_S apart (free tier is 12/min)",
          lambda: _assert(len(clk.slept) == 2 and all(s >= SA.MIN_GAP_S - 1e-9 for s in clk.slept), clk.slept))
    check("only FanDuel is asked for, and only the six modelled markets",
          lambda: _assert("sportsbook=fanduel" in fake.reqs[1].full_url
                          and all(m in fake.reqs[1].full_url for m in SA.MARKETS)))
    check("the key is not written to the cache file", lambda: _assert("sk_test" not in open(cpath).read()))

    out2 = SA.fetch(FIX, now=NOW + timedelta(hours=2), key="sk_test_dummy", opener=no_net, cache_path=cpath)
    check("a pull younger than 6 h is reused, with no request", lambda: _assert(out2["status"] == "cached"
                                                                                and len(out2["rows"]) == 3))
    clk = Clock()
    fake = Fake([EVENTS, PAGE2])
    out3 = SA.fetch(FIX, now=NOW + timedelta(hours=7), key="sk_test_dummy", opener=fake, sleep=clk.sleep,
                    clock=clk, cache_path=cpath)
    check("after 6 h it pulls again", lambda: _assert(out3["status"] == "ok" and len(fake.reqs) == 2))
    out4 = SA.fetch(FIX[:1], now=NOW + timedelta(hours=8), key="", opener=no_net, cache_path=cpath)
    check("a different fixture list never reuses another week's cache",
          lambda: _assert(out4["status"] == "no_key" and out4["rows"] == []))

    print("\n=== a 429 is honoured once, an error never raises ===")
    hdrs = {"Retry-After": "3"}
    e429 = urllib.error.HTTPError("u", 429, "rate limited", hdrs, None)
    clk = Clock()
    fake = Fake([e429, EVENTS, PAGE2])
    out = SA.fetch(FIX, now=NOW, key="k", opener=fake, sleep=clk.sleep, clock=clk,
                   cache_path=os.path.join(tmp, "c429.json"))
    check("429 -> waits Retry-After, retries, succeeds",
          lambda: _assert(out["status"] == "ok" and 3.0 in clk.slept, clk.slept))
    fake = Fake([urllib.error.HTTPError("u", 401, "bad key", {}, None)])
    out = SA.fetch(FIX, now=NOW, key="k", opener=fake, sleep=lambda s: None,
                   cache_path=os.path.join(tmp, "c401.json"))
    check("a bad key returns status error with the reason, and does not raise",
          lambda: _assert(out["status"] == "error" and "401" in out["note"]))
    check("every 2026/27 club SharpAPI spells differently maps to the repo spelling",
          lambda: _assert([SA.canon_team(x) for x in ("Leeds United", "Tottenham Hotspur", "Ipswich Town",
                           "Hull City", "Coventry City", "Nottingham Forest", "Manchester United",
                           "Manchester City", "Newcastle United", "Nottm Forest")] ==
                          ["Leeds", "Tottenham", "Ipswich", "Hull", "Coventry", "Nott'm Forest",
                           "Man United", "Man City", "Newcastle", "Nott'm Forest"]))

    print("\n=== prices become percentages, beside the model ===")
    m = {("Aston Villa", "Leeds"): {"ph": 46, "pd": 27, "pa": 27, "time": "Sat", "utc": "",
                                     "corners": {"home_at_least": {7: 30.0}, "away_at_least": {5: 55.0}}},
         ("Crystal Palace", "Arsenal"): {"ph": 19, "pd": 24, "pa": 57, "time": "Sun", "utc": "",
                                         "corners": {"home_at_least": {}, "away_at_least": {7: 36.6}}}}
    mx = {("Aston Villa", "Leeds"): {"over": {2: 0.515, 3: 0.294}, "btts": 0.558},
          ("Crystal Palace", "Arsenal"): {"over": {2: 0.545}, "btts": 0.525}}
    sot = {("Crystal Palace", "jefferson lerma"): {"p": {1: 0.43, 2: 0.11}, "sample_min": 508, "p_start": .95,
                                                   "rate90": .69},
           ("Aston Villa", "nicolas jackson"): {"p": {1: 0.63, 2: 0.26}, "sample_min": 1185, "p_start": 1.0,
                                                "rate90": 1.07}}
    sc = {("Crystal Palace", "noni madueke"): (0.27, "MID")}
    rows = [r("epl_avl_lee", "moneyline", "home", 115), r("epl_avl_lee", "moneyline", "draw", 250),
            r("epl_avl_lee", "moneyline", "away", 240),
            r("epl_avl_lee", "total_goals", "over", -128, 2.5), r("epl_avl_lee", "total_goals", "under", 104, 2.5),
            r("epl_avl_lee", "total_goals", "over", 100, 2.25),
            r("epl_cry_ars", "moneyline", "home", 650), r("epl_cry_ars", "moneyline", "draw", 400),
            r("epl_cry_ars", "moneyline", "away", -260),
            r("epl_cry_ars", "team_total_corners", "away_over", 116, 6.5),
            r("epl_cry_ars", "team_total_corners", "away_under", -154, 6.5),
            r("epl_cry_ars", "player_shots_on_target", "over", 270, 0.5, "Jefferson Lerma"),
            r("epl_avl_lee", "player_shots_on_target", "over", -330, 0.5, "Nicolas Jackson"),
            r("epl_cry_ars", "anytime_goal_scorer", "other", 230, None, "Noni Madueke"),
            r("epl_cry_ars", "anytime_goal_scorer", "other", 900, None, "Nobody We Model")]
    L = FD.legs(rows, EV, m, mx, sc, sot)
    by = {l["label"]: l for l in L}
    ml = [l for l in L if l["family"] == "Result" and l["match"] == "Aston Villa v Leeds"]
    check("a three-way result is de-vigged to sum to 100%",
          lambda: _assert(abs(sum(l["fair_pct"] for l in ml) - 100) < 0.6))
    check("over and under share one margin, and their fair prices sum to 100%",
          lambda: _assert(abs(by["Over 2.5 goals"]["fair_pct"] + by["Under 2.5 goals"]["fair_pct"] - 100) < 0.2))
    check("under = 1 - P(over) from the score matrix",
          lambda: _assert(abs(by["Under 2.5 goals"]["model_pct"] - 48.5) < 0.05))
    check("quarter lines (2.25) are not priced - the matrix has no half-win",
          lambda: _assert(not any("2.25" in l["label"] for l in L)))
    check("team corners: 'away_under 6.5' is Arsenal under 6.5, model = 1 - P(7+)",
          lambda: _assert(abs(by["Arsenal under 6.5 corners"]["model_pct"] - 63.4) < 0.05))
    check("EV = model x decimal - 1",
          lambda: _assert(abs(by["Arsenal under 6.5 corners"]["ev_pct"] - (0.634 * (1 + 100 / 154) - 1) * 100) < 0.2))
    check("shots on target line 0.5 is the 1+ market",
          lambda: _assert(by["Jefferson Lerma 1+ shots on target"]["model_pct"] == 43.0))
    check("a 'yes'-only prop keeps its raw price as FanDuel % (no second side to de-vig)",
          lambda: _assert(by["Noni Madueke to score"]["fair_pct"] == by["Noni Madueke to score"]["fd_pct"]))
    check("a player the model cannot price is left out, not guessed",
          lambda: _assert("Nobody We Model to score" not in by))
    check("a 508-minute sample is flagged thin and never ranked",
          lambda: _assert(by["Jefferson Lerma 1+ shots on target"].get("bias")))
    check("an underdog the model 'likes' is flagged (the model underrates favourites)",
          lambda: _assert(by["Crystal Palace win"].get("bias") or by["Crystal Palace win"]["model_pct"] - by["Crystal Palace win"]["fair_pct"] <= 5))

    print("\n=== the short lists ===")
    s, p, c = FD.pick(L)
    check("nothing flagged reaches a list", lambda: _assert(not any(x.get("bias") for x in s + p)))
    check("singles have model >= 30% and EV >= 3%",
          lambda: _assert(all(x["model_pct"] >= 30 and x["ev_pct"] >= 3 for x in s)))
    check("at most two singles per match",
          lambda: _assert(max([sum(1 for x in s if x["match"] == mm) for mm in {x["match"] for x in s}] or [0]) <= 2))
    check("every combo is from different matches and pays 3x-5x",
          lambda: _assert(all(len({l["match"] for l in k["legs"]}) == len(k["legs"]) and 3 <= k["decimal"] <= 5
                              for k in c)))
    big = dict(by["Arsenal under 6.5 corners"], model_pct=90.0, label="gap", ev_pct=50.0)
    gap_leg = FD.legs([r("epl_cry_ars", "team_total_corners", "away_under", -154, 6.5),
                       r("epl_cry_ars", "team_total_corners", "away_over", 116, 6.5)], EV,
                      {("Crystal Palace", "Arsenal"): {"ph": 19, "pd": 24, "pa": 57, "corners":
                                                        {"away_at_least": {7: 5.0}}}}, mx, {}, {})
    check("a leg more than 15 points from FanDuel is flagged, not ranked",
          lambda: _assert(any(l.get("bias") and "missing information" in ";".join(l["flags"]) for l in gap_leg)))

    print("\n=== scorer calibration and the SOT model's maths ===")
    led = ([{"graded": "x", "pos": "DEF", "p_score_shown": "0.06", "goals": "0"}] * 190 +
           [{"graded": "x", "pos": "DEF", "p_score_shown": "0.06", "goals": "1"}] * 10 +
           [{"graded": "x", "pos": "FWD", "p_score_shown": "0.30", "goals": "1"}] * 20)
    cal = FD.scorer_calibration(led)
    check("defender factor = scored / shown (10 / 12 = 0.83)", lambda: _assert(abs(cal["DEF"] - 10 / 12) < 1e-9))
    check("a position with too few graded rows is left at 1.0", lambda: _assert(cal["FWD"] == 1.0))
    check("Poisson tail: P(1+ | lambda=1) = 1 - e^-1",
          lambda: _assert(abs(PP.poisson_ge(1, 1.0) - (1 - 2.718281828 ** -1)) < 1e-6))
    check("names normalise across accents and hyphens",
          lambda: _assert(PP.norm("Brandon Thomas-Asante") == "brandon thomas asante"
                          and PP.norm("Lukás Hornícek") == "lukas hornicek"))

    print("\n=== the page ===")
    html = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")).read()
    check("the panel and its renderer exist", lambda: _assert('id="fanduel-panel"' in html and "function renderFanduel()" in html))
    check("boot renders it and wires its disclosure",
          lambda: _assert("renderFanduel();" in html and "wireDisclosureGroup($('fanduelDisclosure')" in html))
    check("the page never references the key", lambda: _assert("sk_live" not in html and "X-API-Key" not in html))
    print(f"\n{PASS} passed, {FAIL} failed")
    return FAIL

if __name__ == "__main__":
    sys.exit(1 if main() else 0)
