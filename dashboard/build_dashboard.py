"""
build_dashboard.py  —  LIVE edition
===================================
Merges three sources into dashboard.json for the Floodlit terminal:

  1. ESPN  (public, key-less)  -> real 2026/27 fixtures, kickoff, venue, status, live/final
                                  scores, club colours, and DraftKings moneyline odds.
  2. FPL   (public, key-less)  -> team news, injuries, chance-of-playing, prices, xP.
  3. YOUR MODEL (local state)  -> win/draw/win probabilities, xG, scorelines, scorers.

Every ESPN/FPL field used here was verified against a live response (see feeds.verify_feeds).
Team names are mapped explicitly in feeds.py; anything unmapped is PRINTED, never guessed.

EDGES: where a book has priced a game, edge = model EV against the vig-free line,
       EV% = (model_prob * decimal_odds - 1) * 100. Flagged at >= EDGE_MIN.

RUN:  ~/prem_predictor/.venv/bin/python dashboard/build_dashboard.py
"""
import csv, json, math, os, re, shutil, sys
from datetime import datetime, timezone, timedelta

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT); sys.path.insert(0, HERE)

import forecast as F                 # noqa: E402
import prem_dixon_coles as dc          # noqa: E402
import supremacy_odds as so            # noqa: E402
import prem_scorer as ps               # noqa: E402
import feeds                            # noqa: E402
import kalshi                           # noqa: E402
import prem_corners as pcorn           # noqa: E402
import fpl_chips
import fpl_form
import fpl_transfers                        # noqa: E402

OUT = os.path.join(HERE, "dashboard.json")
EDGE_MIN = 3.0          # flag an edge at >= +3% expected value


# ---------------------------------------------------------------------------------------
# RULE 38: the AI Council is DISPLAY-ONLY here.
#
# This reads two append-only stores the Council writes elsewhere and attaches them to the
# fixture for rendering. It does NOT call Claude, does not run the Council, and does not feed
# anything back into ph/pd/pa, the edge calculation, the confidence tier or the betting logic.
# The Council has one locked forecast graded zero times; letting an ungraded experimental
# layer touch the priced model would be exactly the mistake this project's evidence log exists
# to prevent.
#
# Everything is optional. A fixture with no Council row renders as it always did, and a
# malformed reasoning file warns and is skipped rather than taking the build down - RULE 11's
# empty-feed lesson applied to a new source.
# ---------------------------------------------------------------------------------------
COUNCIL_LEDGER = os.path.join(HERE, "council_ledger.csv")
COUNCIL_REASONING = os.path.join(HERE, "council_reasoning.jsonl")


def _council_ledger():
    """{fixture_key: {...}} of locked Council forecasts, or {} when there are none."""
    if not os.path.exists(COUNCIL_LEDGER):
        return {}
    try:
        rows = read_csv(COUNCIL_LEDGER)
    except (OSError, csv.Error) as e:
        print(f"  ! council ledger unreadable ({e}) - fixtures will render without a Council")
        return {}
    out = {}
    for r in rows:
        key = r.get("fixture_key")
        if not key:
            continue
        def num(col):
            v = r.get(col, "")
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        out[key] = {
            "home": num("council_home"), "draw": num("council_draw"),
            "away": num("council_away"),
            "consensus_score": num("consensus_score"),
            "locked_at": r.get("locked_at", ""),
            "late": bool(r.get("late")),
            "model": [num("model_home"), num("model_draw"), num("model_away")],
        }
    return out


def _council_reasoning():
    """{fixture_key: record}. A malformed line is skipped with a warning, never fatal."""
    if not os.path.exists(COUNCIL_REASONING):
        return {}
    out, bad = {}, 0
    try:
        with open(COUNCIL_REASONING) as f:
            lines = f.readlines()
    except OSError as e:
        print(f"  ! council reasoning unreadable ({e}) - panels will show summary only")
        return {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(obj, dict) and obj.get("fixture_key"):
            out[obj["fixture_key"]] = obj
        else:
            bad += 1
    if bad:
        print(f"  ! council reasoning: skipped {bad} malformed line(s); "
              f"{len(out)} record(s) usable")
    return out


def _seat(d):
    """One specialist, defensively - a partial record renders rather than raising."""
    if not isinstance(d, dict):
        return None
    return {"home": d.get("home"), "draw": d.get("draw"), "away": d.get("away"),
            "predicted_outcome": d.get("predicted_outcome"),
            "confidence": d.get("confidence"),
            "evidence": [str(x) for x in (d.get("evidence") or [])],
            "uncertainties": [str(x) for x in (d.get("uncertainties") or [])]}


def attach_council(weeks):
    """Hang `council` and, when present, `council_reasoning` on each fixture. Returns counts."""
    led, reas = _council_ledger(), _council_reasoning()
    if not led:
        return {"forecasts": 0, "with_reasoning": 0}
    n = nr = 0
    for wk in weeks:
        for m in wk.get("matches", []):
            row = led.get(f"{m['home']}|{m['away']}")
            if not row:
                continue
            ch = None
            rec = reas.get(f"{m['home']}|{m['away']}")
            if rec:
                ch = rec.get("chairman") or {}
            m["council"] = {
                "home": row["home"], "draw": row["draw"], "away": row["away"],
                "predicted_outcome": (ch or {}).get("predicted_outcome"),
                "confidence": (ch or {}).get("confidence"),
                "consensus_score": row["consensus_score"],
                "disagreement_note": (ch or {}).get("disagreement_note", ""),
                "locked_at": row["locked_at"], "late": row["late"],
            }
            n += 1
            if rec:
                m["council_reasoning"] = {
                    "quant": _seat(rec.get("quant")),
                    "context": _seat(rec.get("context")),
                    "market": _seat(rec.get("market")),
                    "chairman": ch,
                }
                nr += 1
    return {"forecasts": n, "with_reasoning": nr}


# ---------------------------------------------------------------------------------------
# RULE 44: every source declares what it expected, what it got, and how old it is.
#
# The audit found the main current-season store holding 50 fixtures while the richer
# team-stat store held 38 - and the desk published a table that looked complete from both.
# Nothing anywhere compared a source's row count to what the season should contain, so a feed
# that quietly stopped updating looked identical to one that was current.
#
# A source that is short is reported as short. A source the desk cannot function without
# fails the build instead of publishing a plausible-looking blend of different ages.
# ---------------------------------------------------------------------------------------
SOURCE_CHECKS = []


def check_source(key, name, got, expected, as_of="", critical=False, note=""):
    """Record one source's completeness. Returns the record; appends to SOURCE_CHECKS."""
    expected = int(expected or 0)
    got = int(got or 0)
    missing = max(expected - got, 0)
    pct = (got / expected * 100) if expected else 100.0
    status = ("ok" if missing == 0 else
              ("thin" if pct >= 75 else "incomplete"))
    rec = {"key": key, "name": name, "rows": got, "expected": expected,
           "missing": missing, "complete_pct": round(pct, 1), "status": status,
           "as_of": as_of, "note": note, "critical": bool(critical)}
    SOURCE_CHECKS.append(rec)
    if missing:
        print(f"  ! {name}: {got}/{expected} ({pct:.0f}%) - {missing} missing"
              + (f" [{note}]" if note else ""))
        if critical:
            raise SystemExit(
                f"ABORT: {name} is a critical source and is {missing} rows short "
                f"({got}/{expected}). Refusing to publish a table that would look complete. "
                f"Fix the feed or mark the source non-critical.")
    return rec


def source_report():
    """The completeness block the dashboard renders, newest problem first."""
    order = {"incomplete": 0, "thin": 1, "ok": 2}
    rows = sorted(SOURCE_CHECKS, key=lambda r: (order.get(r["status"], 3), r["name"]))
    return {"sources": rows,
            "worst": rows[0]["status"] if rows else "ok",
            "any_incomplete": any(r["status"] != "ok" for r in rows)}


def read_csv(p):
    with open(p) as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------------------
# RULE 30: the analyst has to remember what happened, not just what is coming.
# Everything below is already on disk - fotmob.py writes the per-match team stats
# every refresh, and the FPL puller writes per-player gameweek scores - but none of
# it ever reached dashboard.json, so the chat context was built from upcoming
# fixtures only and the assistant could not answer "how did Arsenal play?" at all.
# This folds the played record in, aggregated hard enough to stay a small payload.
# ---------------------------------------------------------------------------
def _num(v, d=None):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return d
    return round(f, 2)


def _int(v, d=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return d


def match_log():
    """Pair the two team-rows of each played match into one record, aggregate the
    season to date per club, and pull the standout player gameweeks. Returns {} when
    the FotMob store is missing so a fresh clone still builds."""
    path = os.path.join(ROOT, "outputs", "team_fotmob_2026_27.csv")
    if not os.path.exists(path):
        return {}
    rows = read_csv(path)
    if not rows:
        return {}

    # fotmob writes one row per team per match; the home row carries the fixture identity
    by_match = {}
    for r in rows:
        key = (r.get("date", ""), tuple(sorted([r.get("team", ""), r.get("opponent", "")])))
        by_match.setdefault(key, []).append(r)

    matches = []
    for key, pair in sorted(by_match.items()):
        home = next((r for r in pair if r.get("venue") == "H"), None)
        away = next((r for r in pair if r.get("venue") == "A"), None)
        if not home or not away:
            continue  # a half-written match; skip rather than invent the other side
        matches.append({
            "gw": _int(home.get("gw")), "date": home.get("date", ""),
            "home": home.get("team", ""), "away": away.get("team", ""),
            "hg": _int(home.get("gf")), "ag": _int(away.get("gf")),
            "hxg": _num(home.get("xg")), "axg": _num(away.get("xg")),
            "hxgot": _num(home.get("xgot")), "axgot": _num(away.get("xgot")),
            "hsot": _int(home.get("shots_on_target")), "asot": _int(away.get("shots_on_target")),
            "hsh": _int(home.get("shots")), "ash": _int(away.get("shots")),
            "hbc": _int(home.get("big_chances")), "abc": _int(away.get("big_chances")),
            "hposs": _num(home.get("possession")),
            "hbox": _int(home.get("touches_opp_box")), "abox": _int(away.get("touches_opp_box")),
        })
    matches.sort(key=lambda m: (m["gw"], m["date"]))

    # season to date per club, from the same rows - this is the table the strength
    # index is fit on, so the analyst can see WHY a club is rated where it is
    agg = {}
    for r in rows:
        t = agg.setdefault(r.get("team", ""), {
            "team": r.get("team", ""), "p": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0,
            "xg": 0.0, "xga": 0.0, "sot": 0, "sh": 0, "bc": 0, "poss": 0.0})
        t["p"] += 1
        res = (r.get("result") or "").upper()
        t["w" if res == "W" else "l" if res == "L" else "d"] += 1
        t["gf"] += _int(r.get("gf")); t["ga"] += _int(r.get("ga"))
        t["xg"] += _num(r.get("xg"), 0.0) or 0.0
        t["sot"] += _int(r.get("shots_on_target")); t["sh"] += _int(r.get("shots"))
        t["bc"] += _int(r.get("big_chances")); t["poss"] += _num(r.get("possession"), 0.0) or 0.0
    # xG conceded is the opponent's xG, so it has to come from the paired row
    for m in matches:
        if m["home"] in agg and m["axg"] is not None:
            agg[m["home"]]["xga"] += m["axg"]
        if m["away"] in agg and m["hxg"] is not None:
            agg[m["away"]]["xga"] += m["hxg"]
    table = []
    for t in agg.values():
        p = max(t["p"], 1)
        t["pts"] = t["w"] * 3 + t["d"]
        t["xgd"] = round(t["xg"] - t["xga"], 2)
        for k in ("xg", "xga", "poss"):
            t[k] = round(t[k] / p, 2) if k == "poss" else round(t[k], 2)
        table.append(t)
    table.sort(key=lambda t: (-t["pts"], -(t["gf"] - t["ga"]), -t["gf"]))

    # standout player gameweeks - top scorers by FPL points, which is the metric the
    # user actually cares about. Capped per gameweek to keep the payload small.
    players = []
    gwp = os.path.join(ROOT, "outputs", "fpl_player_gameweek_2026_27.csv")
    namep = os.path.join(ROOT, "outputs", "fpl_player_stats_2026_27.csv")
    if os.path.exists(gwp) and os.path.exists(namep):
        meta = {r["id"]: r for r in read_csv(namep)}
        buckets = {}
        for r in read_csv(gwp):
            if _int(r.get("minutes")) <= 0:
                continue
            buckets.setdefault(_int(r.get("gw")), []).append(r)
        for gw in sorted(buckets):
            top = sorted(buckets[gw], key=lambda r: -_int(r.get("total_points")))[:12]
            for r in top:
                m = meta.get(r.get("id"), {})
                players.append({
                    "gw": gw, "name": m.get("name", "?"), "team": m.get("team", "?"),
                    "pos": m.get("pos", "?"), "pts": _int(r.get("total_points")),
                    "min": _int(r.get("minutes")), "g": _int(r.get("goals_scored")),
                    "a": _int(r.get("assists")), "bonus": _int(r.get("bonus")),
                    "xgi": _num(r.get("expected_goal_involvements")),
                })

    return {"matches": matches, "table": table, "players": players,
            "through_gw": max((m["gw"] for m in matches), default=0)}


# Cold-start prior for newly-promoted clubs, calibrated on 95 promoted sides (1994-2026):
# their first 5 games average GF 1.01 / GA 1.56 per game and they lose 49% of them. The old
# "bottom-3 of last season" prior was far too generous (bottom-3 are relegation-quality but
# PL-experienced) and let promoted teams look like value plays vs strong sides. These attack/
# defense values reproduce that GF/GA against average opposition given home_adv~0.24.
# RULE 49 (audit §1): the promoted-club prior, the evidence shrinkage and the cold-start
# application now live in forecast.py, the single pipeline production and every backtest
# share. They are re-exported here because this module's public names are part of the
# interface (the dashboard tests import B.cold_start_weight, B.apply_cold_start and the
# COLD_* constants). One implementation, several names for it -- never two implementations.
# RULE 51 fallback only: used when a fixture carries no absolute kickoff to derive from.
CURRENT_SEASON = F.season_of(datetime.now(timezone.utc))
COLD_ATTACK = F.COLD_ATTACK
COLD_DEFENSE = F.COLD_DEFENSE
COLD_K = F.COLD_K
PROVISIONAL_N = F.PROVISIONAL_N
cold_start_weight = F.cold_start_weight
apply_cold_start = F.apply_cold_start


def top_scores(model, h, a, k=3):
    M, _, _ = dc.score_matrix(model, h, a)
    flat = np.dstack(np.unravel_index(np.argsort(-M, axis=None), M.shape))[0]
    return [{"s": f"{int(i)}-{int(j)}", "p": round(float(M[i, j]) * 100, 1)} for i, j in flat[:k]]


def fold_finished(events):
    """RULE 1's training addition, as a function: this season's finished results, ready to pass
    to dc.fit(extra=...). Extracted so the ranking exports refit exactly the way the dashboard
    does instead of keeping a second copy of the rule that can drift from it."""
    # A DEAD FEED MUST NOT LOOK LIKE NEWS. GitHub Actions run #1: ESPN answered 403 to every
    # request, the build carried on with 0 fixtures, and refresh_clubs - seeing no clubs -
    # concluded that 164 players had changed club. weeks_raw was empty and the build then died
    # on weeks_raw[-1]. Had it survived to the commit step it would have written 164 false
    # transfers into the repo. Fail loudly here instead.
    if not events:
        raise SystemExit(
            "ABORT: the fixture feed returned 0 events. Refusing to build on an empty feed - "
            "it would rewrite squads, ratings and ledgers from nothing. Check ESPN reachability.")

    finished = [e for e in events if e["finished"] and e["hs"] is not None]
    if not finished:
        return None
    import pandas as pd
    return pd.DataFrame([{"date": e["utc"][:10], "home_team": e["home"], "away_team": e["away"],
                          "home_score": e["hs"], "away_score": e["as"]} for e in finished])


def live_model(events):
    """The model the desk actually runs on: refit with this season's results folded in
    (RULE 1), then shrunk toward the promoted-club prior (RULE 4). Returns (model, clubs, cold)."""
    extra = fold_finished(events)
    model = dc.fit(extra=extra, verbose=False)
    clubs = sorted({e["home"] for e in events} | {e["away"] for e in events})
    model, cold = apply_cold_start(model, clubs)
    return model, clubs, cold


def build_strength_2627(model, clubs, cold):
    """Strength index for THIS season's 20 clubs (not last season's): simulate a full
    double round-robin among them with the cold-started model and score 3*P(win)+1*P(draw).
    Promoted clubs run on their cold-start prior and are marked provisional — their number
    will move once they actually play and the model retrains on real results."""
    idx = {t: i for i, t in enumerate(model["teams"])}
    a = np.array(model["attack"]); d = np.array(model["defense"])
    rows = []
    for t in clubs:
        pts = 0.0
        for o in clubs:
            if o == t:
                continue
            ph = dc.predict(model, t, o)      # t home
            pa = dc.predict(model, o, t)      # t away
            pts += 3 * ph["win_h"] + ph["draw"] + 3 * pa["win_a"] + pa["draw"]
        i = idx[t]
        rows.append({"team": t, "attack": round(float(a[i]), 3), "defense": round(float(d[i]), 3),
                     "net": round(float(a[i] + d[i]), 3), "proj_points": round(pts, 1),
                     "provisional": t in cold})
    rows.sort(key=lambda r: -r["proj_points"])
    top = rows[0]["proj_points"]
    for k, r in enumerate(rows, 1):
        r["rank"] = k
        r["idx"] = round(100 * r["proj_points"] / top, 1)
    return rows


def forward_test(active_gw, team, weeks, events, built_at):
    """Snapshot the active gameweek's recommended squad (projected points, locked pre-deadline),
    and grade any past snapshotted week against the ACTUAL FPL points players scored. This is the
    always-on forward test: how well did the model's picks really do, matchweek by matchweek."""
    path = os.path.join(HERE, "fpl_forward.csv")
    rows = {}
    if os.path.exists(path):
        for r in read_csv(path):
            rows[(int(r["gw"]), int(r["element"]))] = r
    # LOCK ONCE PER GAMEWEEK. The squad is regenerated every build (by design - the model
    # re-learns), so without this guard each rebuild ADDS its new picks to the same gameweek
    # and the "XI" silently grows past 11. Once a gameweek has any snapshot, it is sealed.
    # Snapshot at REVEAL, not during the locked period: before reveal the squad is only a
    # preview built on stale prices/availability, and grading that is not the product promise.
    # HARD GUARD against leakage: never snapshot a gameweek whose first ball has been kicked.
    # (Clearing a bad snapshot once let GW1 re-lock after 9 of its 10 games had finished, by
    # which point the model had already refit on those results - a squad picked with hindsight.)
    ko = team.get("first_kickoff")
    before_ko = True
    if ko:
        try:
            before_ko = datetime.now(timezone.utc) < datetime.fromisoformat(ko.replace("Z", "+00:00"))
        except ValueError:
            before_ko = True
    already = {k[0] for k in rows}
    if active_gw not in already and not team.get("locked") and before_ko:
        for s in team.get("squad", []):
            if s.get("id") is None:
                continue
            rows[(active_gw, int(s["id"]))] = {
                "gw": active_gw, "element": s["id"], "player": s["nm"], "pos": s["pos"],
                "start": str(bool(s.get("start"))), "cap": str(bool(s.get("cap"))),
                "proj": s.get("proj", 0),
                "snapshot_at": built_at, "actual": "", "graded": ""}
    finished_gws = {wk["gw"] for wk in weeks
                    if all(fx["id"] in {e["id"] for e in events if e["finished"]} for fx in wk["fixtures"])}
    for gw in sorted({k[0] for k in rows}):
        if gw in finished_gws and any(not rows[k].get("graded") for k in rows if k[0] == gw):
            live = feeds.fpl_event_live(gw)
            for k in rows:
                if k[0] == gw and not rows[k].get("graded"):
                    rows[k]["actual"] = live.get(k[1], 0); rows[k]["graded"] = built_at
    cols = ["gw", "element", "player", "pos", "start", "cap", "proj", "snapshot_at", "actual", "graded"]
    import csv as _csv
    with open(path, "w", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=cols, extrasaction="ignore"); w.writeheader()
        for r in rows.values():
            w.writerow(r)
    summary = []
    for gw in sorted({k[0] for k in rows}):
        xi = [rows[k] for k in rows if k[0] == gw and str(rows[k]["start"]) == "True"]
        graded = bool(xi) and all(rows[(gw, int(r["element"]))].get("graded") for r in xi)
        # FPL doubles the captain's score - count it on both the projection and the actual
        def tot(field):
            return sum(float(r.get(field) or 0) * (2 if str(r.get("cap")) == "True" else 1) for r in xi)
        snap = min((r.get("snapshot_at") or "") for r in xi) if xi else ""
        ko_gw = next((min(fx["utc"] for fx in wk["fixtures"]) for wk in weeks if wk["gw"] == gw), "")
        tainted = bool(snap and ko_gw and snap > ko_gw)   # snapshot taken after kickoff
        summary.append({"gw": gw, "proj": round(tot("proj"), 1),
                        "actual": round(tot("actual"), 1) if graded else None,
                        "captain": next((r["player"] for r in xi if str(r.get("cap")) == "True"), None),
                        "graded": graded, "tainted": tainted})
    ng = sum(1 for s in summary if s["graded"])
    print(f"  forward-test: {len(rows)} snapshotted picks, {ng} graded gameweeks")
    return {"current_gw": active_gw, "weeks": summary}


def _brier(p, outcome):
    """Multiclass Brier for a 3-way (H,D,A) forecast. Lower = better."""
    y = {"H": (1, 0, 0), "D": (0, 1, 0), "A": (0, 0, 1)}[outcome]
    return round(sum((pi - yi) ** 2 for pi, yi in zip(p, y)), 4)


def _rps(p, outcome):
    """Ranked probability score for ordered H>D>A. Lower = better."""
    y = {"H": (1, 0, 0), "D": (0, 1, 0), "A": (0, 0, 1)}[outcome]
    cp = [p[0], p[0] + p[1]]
    cy = [y[0], y[0] + y[1]]
    return round(sum((a - b) ** 2 for a, b in zip(cp, cy)) / 2.0, 4)


def refresh_clubs(fpl_bootstrap):
    """Transfers keep happening after the squad list was scraped. The FPL API is live and
    authoritative for who plays where TODAY, so re-derive current club from it on every build
    and rewrite it into the derived CSVs. Without this, a transferred player keeps contributing
    his goal share to his OLD club in the scorer model (e.g. Morgan Rogers still counting for
    Aston Villa after moving to Chelsea)."""
    import re, unicodedata
    def norm(x):
        x = unicodedata.normalize("NFKD", x or "").encode("ascii", "ignore").decode()
        return re.sub(r"[.\-' ]", "", x).lower()
    teams = {t["id"]: feeds.FPL_TEAMS.get(t["name"], t["name"]) for t in fpl_bootstrap.get("teams", [])}
    truth = {}
    for pl in fpl_bootstrap.get("elements", []):
        club = teams.get(pl.get("team"))
        if not club:
            continue
        truth[norm(pl["first_name"] + pl["second_name"])] = club
        truth.setdefault(norm(pl["web_name"]), club)
    changed = []
    for path, namecol, teamcol in (
            (os.path.join(ROOT, "outputs", "squad_2026_27_linked.csv"), "player", "team_2026_27"),
            (os.path.join(ROOT, "outputs", "player_rankings_2026_27.csv"), "player", "latest_team"),
            (os.path.join(ROOT, "outputs", "top50_players.csv"), "player", "latest_team")):
        if not os.path.exists(path):
            continue
        rows = read_csv(path)
        if not rows or teamcol not in rows[0]:
            continue
        for r in rows:
            cur = truth.get(norm(r.get(namecol, "")))
            if cur and cur != r.get(teamcol):
                changed.append((r.get(namecol), r.get(teamcol), cur))
                r[teamcol] = cur
        import csv as _csv
        with open(path, "w", newline="") as f:
            w = _csv.DictWriter(f, fieldnames=list(rows[0].keys()), extrasaction="ignore")
            w.writeheader(); w.writerows(rows)
    if changed:
        uniq = sorted({c[0] for c in changed})
        print(f"  transfers applied from FPL: {len(uniq)} players moved club "
              f"({', '.join(uniq[:6])}{'...' if len(uniq) > 6 else ''})")
    return changed


def record_props_ledger(weeks, built_at):
    """Prop forward test. One row per (fixture, market): the model's price and Kalshi's last
    pre-kickoff quote are locked, then settled from the final score. Binary Brier = (p-y)^2.
    Markets: BTTS, Over N.5 goals, win-by->N.5 spreads."""
    path = os.path.join(HERE, "props_ledger.csv")
    rows = {}
    if os.path.exists(path):
        for r in read_csv(path):
            rows[r["key"]] = r
    for w in weeks:
        for m in w["matches"]:
            pr = m.get("props")
            if not pr:
                continue
            # RULE 42: freeze on the CLOCK, not on feed status. A feed that is slow to flip
            # `live` would otherwise let the closing number keep moving after kick-off.
            # RULE 42 applies to props too: a market first priced at or after kick-off is
            # not a forecast. Same clock-based freeze as the 1X2 ledger.
            _ko = _ko_utc(m)
            _after_ko = bool(_ko and datetime.fromisoformat(built_at.replace("Z", "+00:00")) >= _ko)
            started = m["finished"] or m["live"] or _after_ko
            for p_ in pr["rows"]:
                key = f"{m['home']}|{m['away']}|{p_['kind']}|{p_['side'] or '-'}|{p_['line'] or '-'}"
                rec = rows.get(key, {})
                if not rec:
                    rec = {"key": key, "gw": w["gw"], "home": m["home"], "away": m["away"],
                           "kind": p_["kind"], "side": p_["side"] or "", "line": p_["line"] or "",
                           "label": p_["label"], "locked_at": built_at,
                           "result": "", "settled": "", "graded": ""}
                if not started:      # refresh both closing prices until kickoff, then freeze
                    # timestamp-on-change, see the note in record_ledger above
                    if not _same(rec, ("model",), (p_["model"],)):
                        rec["model"] = p_["model"]
                        rec["close_at"] = built_at
                    if p_["mid"] is not None and not p_["thin"]:
                        if not _same(rec, ("kal_mid", "kal_ask"), (p_["mid"], p_["ask"])):
                            rec["kal_mid"], rec["kal_ask"] = p_["mid"], p_["ask"]
                            rec["kal_at"] = built_at
                if m["finished"] and m["result"] and not rec.get("graded"):
                    hs, as_ = (int(x) for x in m["result"].split("-"))
                    # a correct-score line is the (home, away) pair, not a number
                    if rec["kind"] == "score":
                        try:
                            line = tuple(int(v) for v in str(rec["line"]).strip("()").split(","))
                        except ValueError:
                            line = (-1, -1)
                    else:
                        line = float(rec["line"]) if rec["line"] not in ("", None) else 0.0
                    cc = (m.get("corners") or {}).get("actual") or {}
                    y = kalshi.settle_prop(rec["kind"], rec["side"], line, hs, as_,
                                           hc=cc.get("h"), ac=cc.get("a"))
                    if y is None:      # corners not yet known - leave it ungraded, try next build
                        rows[key] = rec
                        continue
                    rec["result"] = m["result"]; rec["settled"] = "YES" if y else "NO"
                    rec["graded"] = built_at
                    try:
                        mp = float(rec["model"]) / 100.0
                        rec["brier_model"] = round((mp - y) ** 2, 4)
                    except (KeyError, TypeError, ValueError):
                        pass
                    if rec.get("kal_mid") not in (None, ""):
                        kpv = float(rec["kal_mid"]) / 100.0
                        rec["brier_kalshi"] = round((kpv - y) ** 2, 4)
                        if "brier_model" in rec:
                            rec["closer"] = ("model" if rec["brier_model"] < rec["brier_kalshi"]
                                             else "kalshi" if rec["brier_kalshi"] < rec["brier_model"] else "tie")
                rows[key] = rec
    # SETTLE FROM THE STORED ROWS, not only from the rows this build happened to regenerate.
    # btts/totals/spreads are emitted unconditionally every build, so they always came back
    # round to be graded. Team corners are only emitted while Kalshi still LISTS the market -
    # so once the event closed, the locked row was never revisited and sat unsettled forever
    # even though the result and the corner counts were sitting right there. Sweep everything.
    fx = {(m["home"], m["away"]): m for w in weeks for m in w["matches"]}
    for key, rec in rows.items():
        if rec.get("graded") or not rec.get("model"):
            continue
        m = fx.get((rec["home"], rec["away"]))
        if not m or not m.get("finished") or not m.get("result"):
            continue
        hs, as_ = (int(x) for x in m["result"].split("-"))
        if rec["kind"] == "score":
            try:
                line = tuple(int(v) for v in str(rec["line"]).strip("()").split(","))
            except ValueError:
                continue
        else:
            line = float(rec["line"]) if rec["line"] not in ("", None) else 0.0
        cc = (m.get("corners") or {}).get("actual") or {}
        y = kalshi.settle_prop(rec["kind"], rec["side"], line, hs, as_,
                               hc=cc.get("h"), ac=cc.get("a"))
        if y is None:
            continue                      # corners genuinely unknown - retry on a later build
        rec["result"] = m["result"]; rec["settled"] = "YES" if y else "NO"
        rec["graded"] = built_at
        try:
            mp = float(rec["model"]) / 100.0
            rec["brier_model"] = round((mp - y) ** 2, 4)
        except (TypeError, ValueError):
            pass
        if rec.get("kal_mid") not in (None, ""):
            kpv = float(rec["kal_mid"]) / 100.0
            rec["brier_kalshi"] = round((kpv - y) ** 2, 4)
            if "brier_model" in rec:
                rec["closer"] = ("model" if rec["brier_model"] < rec["brier_kalshi"]
                                 else "kalshi" if rec["brier_kalshi"] < rec["brier_model"] else "tie")

    cols = ["key", "gw", "home", "away", "kind", "side", "line", "label", "locked_at",
            "close_at", "model", "kal_at", "kal_mid", "kal_ask",
            "result", "settled", "graded", "brier_model", "brier_kalshi", "closer"]
    import csv as _csv
    with open(path, "w", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=cols, extrasaction="ignore"); w.writeheader()
        for r in rows.values():
            w.writerow(r)
    settled = [r for r in rows.values() if r.get("graded")]
    quoted = sum(1 for r in rows.values() if r.get("kal_mid") not in (None, ""))
    def avg(k, src):
        v = [float(x[k]) for x in src if x.get(k) not in (None, "")]
        return round(sum(v) / len(v), 4) if v else None

    # RULE 33: compare the two books on the SAME markets. avg() skips blanks, so averaging
    # brier_model over every settled row and brier_kalshi over only the quoted ones put the
    # model's score over 440 markets and Kalshi's over 387 - and the 53 extras are precisely
    # the long-shot scorelines Kalshi declines to quote, which the model prices near zero and
    # almost always gets right. Those free wins flattered the model by ~88% of the reported
    # gap (0.0099 -> 0.0012 once matched). Head-to-head numbers now use `matched` only.
    matched = [r for r in settled
               if r.get("brier_model") not in (None, "") and r.get("brier_kalshi") not in (None, "")]
    # Every kind that is actually in the ledger, not a hardcoded three. The old list omitted
    # `tcorners` and `score` - 128 of 440 settled props - so the breakdown hid the corners
    # model, which is the one class with a validated edge (+7.7% MAE over a naive baseline).
    by_kind = {}
    for kind in sorted({r["kind"] for r in matched}):
        sub = [r for r in matched if r["kind"] == kind]
        if sub:
            by_kind[kind] = {"n": len(sub), "brier_model": avg("brier_model", sub),
                             "brier_kalshi": avg("brier_kalshi", sub),
                             "model_wins": sum(1 for r in sub if r.get("closer") == "model"),
                             "kalshi_wins": sum(1 for r in sub if r.get("closer") == "kalshi")}

    # A Brier MEAN is dominated by a handful of large disagreements: on this ledger five
    # markets of 387 accounted for 224% of the model's total edge, and stripping them left it
    # behind on the other 382. The median says what the TYPICAL market did, and a t-test
    # clustered by fixture respects that props inside one match are not independent draws.
    edges = [float(r["brier_kalshi"]) - float(r["brier_model"]) for r in matched]  # +ve = model
    med = t_cl = None
    if edges:
        e = sorted(edges); n = len(e)
        med = round((e[n // 2] if n % 2 else (e[n // 2 - 1] + e[n // 2]) / 2), 5)
        byfx = {}
        for r, x in zip(matched, edges):
            byfx.setdefault((r["gw"], r["home"], r["away"]), []).append(x)
        cl = [sum(v) / len(v) for v in byfx.values()]
        if len(cl) > 2:
            m = sum(cl) / len(cl)
            var = sum((c - m) ** 2 for c in cl) / (len(cl) - 1)
            t_cl = round(m / math.sqrt(var / len(cl)), 2) if var > 0 else None

    print(f"  props ledger: {len(rows)} markets locked, {quoted} with a real Kalshi quote, "
          f"{len(settled)} settled ({len(matched)} head-to-head)")
    return {"tracked": len(rows), "quoted": quoted, "settled": len(settled),
            "matched": len(matched),
            "brier_model": avg("brier_model", matched), "brier_kalshi": avg("brier_kalshi", matched),
            "brier_model_all": avg("brier_model", settled),
            "median_edge": med, "t_clustered": t_cl, "clusters": len(set(
                (r["gw"], r["home"], r["away"]) for r in matched)),
            "model_wins": sum(1 for r in matched if r.get("closer") == "model"),
            "kalshi_wins": sum(1 for r in matched if r.get("closer") == "kalshi"),
            "by_kind": by_kind,
            "board": [{"gw": int(r["gw"]), "fixture": f"{r['home']} v {r['away']}",
                       "label": r["label"], "model": float(r["model"]) if r.get("model") else None,
                       "kalshi": float(r["kal_mid"]) if r.get("kal_mid") not in (None, "") else None,
                       "settled": r["settled"], "result": r["result"],
                       "brier_model": float(r["brier_model"]) if r.get("brier_model") else None,
                       "brier_kalshi": float(r["brier_kalshi"]) if r.get("brier_kalshi") else None,
                       "closer": r.get("closer", "")}
                      for r in sorted(settled, key=lambda x: (-int(x["gw"]), x["home"]))[:60]]}


def _same(rec, keys, vals):
    """Has a stored ledger field actually changed?

    Rows read back from CSV are all strings ('80'), while the model yields ints and floats (80).
    A naive != is therefore always true, which restamps every row on every build - the exact
    churn this comparison exists to prevent. Compare on the string form that will be written.
    """
    return all(str(rec.get(k, "")) == str("" if v is None else v) for k, v in zip(keys, vals))


def _ko_utc(m):
    """A fixture's kickoff as an absolute UTC datetime, or None if it cannot be resolved.

    RULE 42. The ledger stored kickoff as m["time"] - "Fri 21 Aug 19:00". No year, no
    timezone, so nothing downstream could compare it to anything. `utc` carries the real
    ISO timestamp and is kept alongside for exactly this.
    """
    for key in ("utc", "kickoff_utc"):
        v = m.get(key)
        if v:
            try:
                return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
            except ValueError:
                pass
    return None


def _migrate_keys(rows, path):
    """RULE 51: upgrade pre-season-aware ledger rows in place. Safe, idempotent, backed up.

    Old keys were `home|away`; new ones are `season|home|away`, or `season|#fixture_id` when
    the provider gave one. A row is migrated only if its key has no season prefix, so running
    this twice changes nothing. The season comes from the row's own `kickoff_utc`, which is
    an absolute instant, and a row without one is left exactly as it is rather than guessed
    at. `key` is derived data, not a forecast: no probability, timestamp or grade is touched.

    A backup is written next to the ledger before the first migration and never overwritten.
    """
    old = [k for k in rows if "|" in k and not re.match(r"^\d{4}/\d{2}\|", k)]
    if not old:
        return rows
    bak = path + ".pre-rule51.bak"
    if not os.path.exists(bak):
        shutil.copy2(path, bak)
        print(f"  RULE 51: backed up {os.path.basename(path)} -> {os.path.basename(bak)}")
    out, moved, skipped = {}, 0, 0
    for k, r in rows.items():
        if k not in old:
            out[k] = r
            continue
        ko = (r.get("kickoff_utc") or "").strip()
        if not ko:
            out[k] = r                      # no absolute instant: leave it alone
            skipped += 1
            continue
        season = F.season_of(ko)
        nk = F.fixture_key(season, r.get("home", ""), r.get("away", ""), r.get("fixture_id"))
        if nk in out:                       # a genuine collision: keep the earlier lock
            skipped += 1
            out[k] = r
            continue
        r["key"], r["season"] = nk, season
        out[nk] = r
        moved += 1
    print(f"  RULE 51: migrated {moved} ledger key(s) to season-aware form"
          + (f", left {skipped} unchanged" if skipped else ""))
    return out


def _grade_row(rec):
    """Score a ledger row whose `outcome` is set. One formula, shared by the writer and by the
    RULE 55 merge, so a merged row is graded exactly as the writer would have graded it.

    The model is scored on its CLOSING number (falling back to the opening one), Kalshi on its
    closing mid, the book on its last pre-kickoff line. Each is normalised to sum to 1 first.
    """
    out = rec["outcome"]

    def trio(pre):
        try:
            v = [float(rec[f"{pre}_h"]), float(rec[f"{pre}_d"]), float(rec[f"{pre}_a"])]
        except (KeyError, TypeError, ValueError):
            return None
        s = sum(v)
        return [x / s for x in v] if s > 0 else None
    mp, kp, dp = trio("close") or trio("pred"), trio("kal"), trio("line")
    if mp:
        rec["brier_model"] = _brier(mp, out); rec["rps_model"] = _rps(mp, out)
    if kp:
        rec["brier_kalshi"] = _brier(kp, out); rec["rps_kalshi"] = _rps(kp, out)
    if dp:
        rec["brier_book"] = _brier(dp, out)
    if mp and kp:
        rec["closer"] = ("model" if rec["brier_model"] < rec["brier_kalshi"]
                         else "kalshi" if rec["brier_kalshi"] < rec["brier_model"] else "tie")


# RULE 55: which fields of a duplicated fixture come from which of its rows.
_OPENING = ("pred_at", "pred_h", "pred_d", "pred_a", "late",
            "code_commit", "model_config", "training_cutoff", "data_version")
_CLOSING = ("close_at", "close_h", "close_d", "close_a")
_KALSHI = ("kal_at", "kal_h", "kal_d", "kal_a", "kal_vig", "kal_url")
_LINE = ("line_h", "line_d", "line_a")
_GRADES = ("brier_model", "brier_kalshi", "brier_book", "rps_model", "rps_kalshi", "closer")


def _fixture_of(r):
    """A league fixture's identity: one home/away pairing per season. Unlike a provider id,
    this does not change when the feed does."""
    return (r.get("season") or "", r.get("home") or "", r.get("away") or "")


def _merge_fixture_rows(rs):
    """RULE 55: fold several rows for ONE fixture into one, field group by field group.

    Each group comes from the row that holds the honest value for it:
      opening   the EARLIEST on-time lock (`late` rows were first seen after kickoff and are
                retrodictions, so they lose to any on-time row)
      closing   the latest close stamp among on-time rows; Kalshi the latest kal stamp. Both are
                only ever written before kickoff, so the latest is the true closing number
      line      the on-time row most recently maintained (lines carry no stamp of their own)
      identity  key, fixture_id, gw, kickoff from the NEWEST row - the current feed's naming
      result    from whichever row recorded it; `graded` is when it was first recorded
    Then the row is re-graded with `_grade_row`, the writer's own formula. Returns None if
    the rows disagree on the result, so a real conflict is left visible rather than resolved.
    """
    results = {(r.get("result") or "") for r in rs} - {""}
    if len(results) > 1:
        return None
    on_time = [r for r in rs if not r.get("late")] or rs
    t = lambda r, c: r.get(c) or ""
    opening = min(on_time, key=lambda r: t(r, "pred_at") or "~")
    newest = max(rs, key=lambda r: t(r, "pred_at"))
    closing = max(on_time, key=lambda r: t(r, "close_at"))
    kal = max(rs, key=lambda r: t(r, "kal_at"))
    lined = [r for r in on_time if r.get("line_h")] or on_time
    line = max(lined, key=lambda r: max(t(r, "close_at"), t(r, "kal_at"), t(r, "pred_at")))
    m = dict(newest)
    for cols, src in ((_OPENING, opening), (_CLOSING, closing), (_KALSHI, kal), (_LINE, line)):
        for c in cols:
            m[c] = src.get(c, "")
    for c in _GRADES:
        m[c] = ""
    m["result"] = m["outcome"] = m["graded"] = ""
    if results:
        withres = [r for r in rs if r.get("result")]
        m["result"] = withres[0]["result"]
        m["outcome"] = withres[0].get("outcome", "")
        stamps = sorted(t(r, "graded") for r in withres if r.get("graded"))
        m["graded"] = stamps[0] if stamps else ""
        if m["outcome"] and m["graded"]:
            _grade_row(m)
    return m


def _collapse_duplicates(rows, path):
    """RULE 55: one row per fixture. Safe, idempotent, backed up.

    Keys are `season|#provider_id` (RULE 51), and on 2026-12-02 the fixture feed moved from
    FotMob ids to ESPN ids. Every fixture got a second key, so the writer locked a second row
    for all 380 of them. Rows are grouped on (season, home, away) and merged by
    `_merge_fixture_rows`; the merged row takes the slot of the first one, so the file's order
    is kept. A group whose rows disagree on the result is left untouched and reported.
    """
    groups = {}
    for k, r in rows.items():
        if all(_fixture_of(r)):
            groups.setdefault(_fixture_of(r), []).append(k)
    dups = {g: ks for g, ks in groups.items() if len(ks) > 1}
    if not dups:
        return rows
    bak = path + ".pre-rule55.bak"
    if os.path.exists(path) and not os.path.exists(bak):
        shutil.copy2(path, bak)
        print(f"  RULE 55: backed up {os.path.basename(path)} -> {os.path.basename(bak)}")
    merged = {}
    for g, ks in dups.items():
        mr = _merge_fixture_rows([rows[k] for k in ks])
        if mr is not None:
            merged[g] = mr
    out, folded = {}, 0
    for k, r in rows.items():
        g = _fixture_of(r)
        if g not in merged:
            out[k] = r
        elif k == dups[g][0]:
            out[merged[g]["key"]] = merged[g]
        else:
            folded += 1
    conflicts = len(dups) - len(merged)
    print(f"  RULE 55: merged {folded} duplicate row(s) into {len(merged)} fixture(s)"
          + (f"; {conflicts} left as-is, their rows disagree on the result" if conflicts else ""))
    return out


def _adopt_by_fixture(rows, season, home, away, key):
    """RULE 55: an existing row for this fixture under a DIFFERENT provider id, rekeyed in
    place to `key`. Returns (rows, row) or (rows, None) when the fixture really is new."""
    old = next((k for k, r in rows.items()
                if k != key and _fixture_of(r) == (season, home, away)), None)
    if old is None:
        return rows, None
    rows = {(key if k == old else k): r for k, r in rows.items()}
    print(f"  RULE 55: {old} is the same fixture as {key} - adopted, not duplicated")
    return rows, rows[key]


def record_ledger(weeks, built_at, model=None):
    """RULE 5 + Kalshi forward test.

    Per fixture we log THREE forecasts and freeze them at kickoff:
      pred_*        the model's FIRST locked prediction (made far ahead - the strict test)
      close_*       the model's LAST pre-kickoff prediction (its closing number)
      kal_*         Kalshi's LAST pre-kickoff mid  (the exchange's closing price)
      line_*        the sportsbook's last pre-kickoff implied probs
    Kalshi lists EPL only ~a week ahead, so its price is refreshed each build until the game
    starts, then never touched again - that is the closing price, and it is always recorded
    BEFORE kickoff. Once the result lands we score every forecast with Brier + RPS and record
    which was closer. That answers: was the model or Kalshi right?"""
    path = os.path.join(HERE, "ledger.csv")
    rows = {}
    if os.path.exists(path):
        for r in read_csv(path):
            rows[r["key"]] = r
        rows = _migrate_keys(rows, path)
        rows = _collapse_duplicates(rows, path)
    prov = F.provenance(model)
    for w in weeks:
        for m in w["matches"]:
            # RULE 51: season + the provider's fixture id. "Arsenal|Chelsea" is not a key --
            # they play every season, so next year's row would collide with this year's and
            # be skipped as already locked. One season is in the ledger, so nothing has been
            # lost yet; this is fixed before it fires.
            season = F.season_of(m.get("utc") or "") or CURRENT_SEASON
            key = F.fixture_key(season, m["home"], m["away"], m.get("fixture_id"))
            rec = rows.get(key)
            if rec is None:
                # A row locked before the provider id was recorded is keyed by name. Adopt
                # and rekey it rather than treating this as a new fixture -- otherwise the
                # first build after RULE 51 would lock a SECOND row for all 380 games and
                # every one of them would be a retrodiction.
                legacy = rows.pop(F.fixture_key(season, m["home"], m["away"]), None)
                if legacy is not None:
                    legacy["key"] = key
                    legacy["fixture_id"] = m.get("fixture_id", "")
                    rows[key] = legacy
                    rec = legacy
            if rec is None:
                # RULE 55: the same fixture under ANOTHER provider's id. When FotMob died on
                # 2026-12-02 the feed fell back to ESPN, every id changed, and the lookup above
                # (names only) missed all 380 - each got a second row whose "opening" lock was
                # that day's number. Match on the fixture itself before calling it new.
                rows, rec = _adopt_by_fixture(rows, season, m["home"], m["away"], key)
                if rec is not None:
                    rec["key"] = key
                    rec["fixture_id"] = m.get("fixture_id", "")
            rec = rec if rec is not None else {}
            k = m.get("kalshi")
            ko = _ko_utc(m)
            now_dt = datetime.fromisoformat(built_at.replace("Z", "+00:00"))
            after_ko = bool(ko and now_dt >= ko)

            if not rec.get("pred_at"):        # first sighting -> lock the opening prediction
                # RULE 42: a fixture first seen at or after kickoff is NOT a forecast. The
                # audit reproduced this: a match discovered after full time was stamped
                # pred_at=now, graded in the same build and scored Brier 0.0002 - a near
                # perfect "prediction" of a result already known. No live row was affected
                # (all 50 settled rows were predicted before the season), but the path was
                # open. Such rows are still written, so the desk keeps a record of what it
                # showed, and marked late=1 so every score excludes them.
                rec = {"key": key, "season": season,
                       "fixture_id": m.get("fixture_id", ""),
                       "gw": w["gw"], "home": m["home"], "away": m["away"],
                       "kickoff": m["time"], "kickoff_utc": ko.isoformat() if ko else "",
                       "pred_at": built_at, "late": "1" if after_ko else "",
                       "pred_h": m["ph"], "pred_d": m["pd"], "pred_a": m["pa"],
                       "result": "", "outcome": "", "graded": "",
                       # RULE 51: what produced this number. Without it a row from before a
                       # settings change is silently comparable with one from after it.
                       **prov}
                if after_ko:
                    print(f"  ! LATE: {key} first seen at/after kickoff "
                          f"({ko:%Y-%m-%d %H:%M}) - recorded, excluded from scoring")
            rec.setdefault("late", "")
            rec.setdefault("season", season)
            rec.setdefault("fixture_id", m.get("fixture_id", ""))
            for _k, _v in prov.items():
                rec.setdefault(_k, _v)      # backfill only; a locked row keeps its own
            if ko:
                # Follows a reschedule as well as backfilling an old row. Writing it
                # unconditionally would be idempotent anyway (same value, same string), but a
                # TV pick that MOVES the kickoff must move this too - a stale kickoff_utc is
                # exactly what the late check would then get wrong.
                rec["kickoff_utc"] = ko.isoformat()
            rec["kickoff"] = m["time"]          # may move with TV picks; key stays stable
            # RULE 42: freeze on the CLOCK, not on feed status. A feed slow to flip `live`
            # would otherwise let the closing number keep moving after kick-off.
            started = m["finished"] or m["live"] or after_ko
            if not started:
                # Refresh the CLOSING numbers on every build until the game starts - but only
                # move the TIMESTAMP when a number actually moved. Stamping unconditionally
                # rewrote 343 of 381 rows on every single run with nothing but a new clock
                # reading, which is what made the CI push conflict every time: two writers
                # touching 343 identical-but-restamped lines cannot be auto-merged, and a CSV
                # has no sensible line merge. Timestamp-on-change makes a quiet build a no-op.
                if not _same(rec, ("close_h", "close_d", "close_a"), (m["ph"], m["pd"], m["pa"])):
                    rec["close_h"], rec["close_d"], rec["close_a"] = m["ph"], m["pd"], m["pa"]
                    rec["close_at"] = built_at
                if m["mkt"]:
                    rec["line_h"] = round(m["mkt"]["imp"]["h"] * 100, 1)
                    rec["line_d"] = round(m["mkt"]["imp"]["d"] * 100, 1)
                    rec["line_a"] = round(m["mkt"]["imp"]["a"] * 100, 1)
                if k and not k.get("thin") and k["mid"]["h"] is not None:
                    if not _same(rec, ("kal_h", "kal_d", "kal_a"),
                                 (k["mid"]["h"], k["mid"]["d"], k["mid"]["a"])):
                        rec["kal_h"], rec["kal_d"], rec["kal_a"] = k["mid"]["h"], k["mid"]["d"], k["mid"]["a"]
                        rec["kal_at"] = built_at
                    rec["kal_vig"] = k["vig"]; rec["kal_url"] = k["url"]
            if m["finished"] and m["result"] and not rec.get("graded"):
                hs, as_ = (int(x) for x in m["result"].split("-"))
                out = "H" if hs > as_ else ("D" if hs == as_ else "A")
                rec["result"] = m["result"]; rec["outcome"] = out; rec["graded"] = built_at
                _grade_row(rec)
            rows[key] = rec
    # NOTE the DictWriter below uses extrasaction="ignore": anything missing from this list
    # is computed, attached to the record in memory, and then silently dropped on write.
    # RULE 51's season/fixture_id/provenance were added to the records and left off here,
    # so they round-tripped to nothing and every row read back with no provenance at all.
    cols = ["key", "season", "fixture_id",
            "gw", "home", "away", "kickoff", "kickoff_utc", "late", "pred_at", "pred_h", "pred_d", "pred_a",
            "close_at", "close_h", "close_d", "close_a",
            "kal_at", "kal_h", "kal_d", "kal_a", "kal_vig", "kal_url",
            "line_h", "line_d", "line_a", "result", "outcome", "graded",
            "brier_model", "brier_kalshi", "brier_book", "rps_model", "rps_kalshi", "closer",
            # RULE 51 provenance, appended so rows written before it read back blank
            "code_commit", "model_config", "training_cutoff", "data_version"]
    import csv as _csv
    with open(path, "w", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=cols, extrasaction="ignore"); w.writeheader()
        for r in rows.values():
            w.writerow(r)

    # ---- settled-market scorecard for the Model Desk ----
    settled = [r for r in rows.values()
               if r.get("graded") and r.get("brier_kalshi") and not r.get("late")]
    tracked = sum(1 for r in rows.values() if r.get("kal_h"))
    def avg(key, src):
        v = [float(r[key]) for r in src if r.get(key) not in (None, "")]
        return round(sum(v) / len(v), 4) if v else None
    board = [{
        "gw": int(r["gw"]), "home": r["home"], "away": r["away"], "result": r["result"],
        "outcome": r["outcome"], "url": r.get("kal_url", ""),
        "model": [float(r.get("close_h") or r["pred_h"]), float(r.get("close_d") or r["pred_d"]),
                  float(r.get("close_a") or r["pred_a"])],
        "kalshi": [float(r["kal_h"]), float(r["kal_d"]), float(r["kal_a"])],
        "brier_model": float(r["brier_model"]), "brier_kalshi": float(r["brier_kalshi"]),
        "closer": r.get("closer", ""),
    } for r in settled]
    board.sort(key=lambda x: (-x["gw"], x["home"]))
    wins = sum(1 for r in settled if r.get("closer") == "model")
    losses = sum(1 for r in settled if r.get("closer") == "kalshi")
    scorecard = {
        "tracked": tracked, "settled": len(settled),
        "model_wins": wins, "kalshi_wins": losses,
        "ties": len(settled) - wins - losses,
        "brier_model": avg("brier_model", settled), "brier_kalshi": avg("brier_kalshi", settled),
        "brier_book": avg("brier_book", settled),
        "rps_model": avg("rps_model", settled), "rps_kalshi": avg("rps_kalshi", settled),
        "board": board[:40],
    }
    graded = sum(1 for r in rows.values() if r.get("graded"))
    print(f"  RULE 5: ledger {len(rows)} locked, {graded} graded | Kalshi tracked on {tracked}, "
          f"{len(settled)} settled (model {wins} - {losses} kalshi)")
    return scorecard


def fanduel_section(weeks, active_gw, model, shares, avail, scorer_minutes, active_rows, now_dt):
    """RULE 56: FanDuel's prices beside the model for the active matchweek's unplayed games.

    Pulled through SharpAPI at most every 6 hours (sharpapi.REFRESH_MIN), never live. The key
    comes from the SHARPAPI_KEY environment variable only. Any failure here returns a status
    the page can show; it never takes the build down."""
    empty = {"singles": [], "probable": [], "combos": [], "legs": 0}
    try:
        import sharpapi, fanduel, player_props
        wk = next((w for w in weeks if w["gw"] == active_gw), None)
        todo = []
        for m in (wk or {}).get("matches", []):
            try:
                ko = datetime.fromisoformat((m.get("utc") or "").replace("Z", "+00:00"))
            except ValueError:
                continue
            if not m["finished"] and not m["live"] and ko > now_dt:
                todo.append(m)
        fd = sharpapi.fetch([(m["home"], m["away"], m["utc"]) for m in todo], now=now_dt)
        if not fd.get("rows"):
            return dict(empty, **fanduel.board(fd, {}, {}, {}, {}))
        matches = {(m["home"], m["away"]): m for m in todo}
        matrices = {}
        for h, a in matches:
            Mx, _, _ = dc.score_matrix(model, h, a)
            matrices[(h, a)] = kalshi.price_props(Mx.tolist())
        plpath = os.path.join(HERE, "player_ledger.csv")
        cal = fanduel.scorer_calibration(read_csv(plpath) if os.path.exists(plpath) else [])
        posmap = ps.load_positions()
        scorers = {}
        for (h, a), m in matches.items():
            try:
                xh, xa = (float(x) for x in m["xg"].split(" - "))
            except (KeyError, ValueError):
                continue
            for team, lam in ((h, xh), (a, xa)):
                for name, p in ps.scorer_probs(team, lam, shares, avail, scorer_minutes).items():
                    pos = (ps.player_pos(team, name)
                           or posmap.get((ps.canon_team(team), ps._surname(name)), "")).upper()
                    pos = "GK" if pos == "GKP" else pos
                    scorers[(team, player_props.norm(name))] = (min(p * cal.get(pos, 1.0), 0.95), pos)
        sot = player_props.build(active_rows, list(matches))
        out = fanduel.board(fd, matches, matrices, scorers, sot)
        out["scorer_calibration"] = {k: round(v, 2) for k, v in cal.items()}
        return out
    except Exception as e:                    # the page shows the reason; the build carries on
        print(f"  ! FanDuel section skipped ({type(e).__name__}: {e})")
        return dict(empty, status="error", note=f"{type(e).__name__}: {e}"[:200])


def build():
    print("fetching fixtures (FotMob, ESPN fallback) ...")
    events = feeds.espn_events()
    weeks_raw = feeds.to_matchweeks(events)
    print(f"  {len(events)} fixtures over {len(weeks_raw)} matchweeks")

    print("fetching FPL team news ...")
    fpl = feeds.fpl_feed()
    print(f"  FPL serving {fpl['season']} ({fpl['current_gw']}), {len(fpl['news'])} news rows")

    refresh_clubs(feeds._get(feeds.FPL, "fpl_bootstrap.json", max_age_min=180))

    print("fetching Kalshi EPL markets ...")
    # DISPLAY/COMPARISON LAYER ONLY — Kalshi does not feed the model's probabilities or the
    # existing edge calc. It is a second, sharper market to cross-reference against.
    kmk = kalshi.fetch_markets()
    kprops = kalshi.fetch_props()
    print(f"  Kalshi: {len(kmk)} fixtures with a 3-way market, {len(kprops)} with props")

    # RULE 1: refit the ratings every build, folding in any 26/27 results that have finished
    # (from the live feed) so the model updates after each matchday. RULE 3: where a finished
    # game exposes shot data we blend goals with a shots-on-target xG proxy to damp luck.
    # RULE 3 WAS VALIDATED AND TURNED OFF. Blending a shots-on-target xG proxy into the
    # training data made out-of-sample RPS monotonically WORSE (goals-only 0.2092, 45% proxy
    # 0.2102, 100% proxy 0.2141) across 2018-26. SoT x conversion throws away shot quality
    # entirely, so it is a noisier target than the goals it replaces. Real per-shot xG (now
    # available per player from FPL each gameweek) is worth re-testing once enough of it has
    # accumulated; the crude proxy is not.
    finished = [e for e in events if e["finished"] and e["hs"] is not None]
    # RULE 53: fixtures carry FotMob ids; ESPN's box scores need ESPN's. Translated once here
    # for both the corners fold-in below and the per-card actual corners further down.
    espn_ids = feeds.espn_ids_for(events)
    extra = fold_finished(events)
    if extra is not None:
        print(f"  RULE 1: folding {len(extra)} finished 26/27 results into the refit")
    model = dc.fit(extra=extra, verbose=False)

    # ---- CORNERS: fold this season's real corner counts (ESPN) into the rolling rates ----
    crows = []
    for e in finished:
        st = feeds.espn_match_stats(espn_ids.get(e["id"]))
        if not st:
            continue
        try:
            ch = int(st[0]["stats"].get("wonCorners", 0)); ca = int(st[1]["stats"].get("wonCorners", 0))
        except (TypeError, ValueError):
            continue
        crows.append({"date": e["utc"][:10], "home_team": e["home"], "away_team": e["away"],
                      "home_corners": ch, "away_corners": ca})
    import pandas as _pd
    cmodel = pcorn.build(extra=_pd.DataFrame(crows) if crows else None)
    print(f"  corners model: {cmodel['matches']} matches through {cmodel['asof']} "
          f"(+{len(crows)} from this season)")
    mapping = so.get_mapping()
    # Fitted blend weights. These live in .state/ and ARE committed - they are model
    # parameters, not cache. Fall back to the documented production split rather than
    # killing the whole build: a fresh clone that has not run build_blend.py yet should
    # still produce a dashboard.
    _bp = os.path.join(ROOT, ".state", "blend.json")
    if os.path.exists(_bp):
        blend = json.load(open(_bp))
        wdc, wsup = blend["dc_weight"], blend["sup_weight"]
    else:
        wdc, wsup = 0.75, 0.25
        print("  NOTE: .state/blend.json missing - using the default 0.75/0.25 split. "
              "Run build_blend.py to refit it.")

    # club colour + abbreviation per team, for the FPL pitch
    team_meta = {}
    for e in events:
        team_meta.setdefault(e["home"], {"color": e["home_color"], "abbr": e["home_abbr"]})
        team_meta.setdefault(e["away"], {"color": e["away_color"], "abbr": e["away_abbr"]})

    clubs = sorted({e["home"] for e in events} | {e["away"] for e in events})
    model, cold = apply_cold_start(model, clubs)
    if cold:
        print(f"  cold-start prior -> {sorted(cold)}")

    # RULE 1 applies here too. current_form() is goal difference over the last 6 matches, and
    # it reads the historical results file - which ends at the close of LAST season. Without
    # folding in this season's finished games the "Recent form (last 6)" line on every card was
    # showing last season's form: Brentford read -1 after opening W/D (really +3), Sunderland
    # -3 (really +3), and Tottenham +2 after losing 0-3 and 0-2 (really -4). The number fed the
    # supremacy blend as well as the card, so it was not merely cosmetic.
    if extra is not None and len(extra):
        _hist = so.load_results()
        _cur = _pd.DataFrame({"date": _pd.to_datetime(extra["date"]),
                              "home_team": extra["home_team"], "away_team": extra["away_team"],
                              "home_score": extra["home_score"], "away_score": extra["away_score"]})
        _fc = so.current_form(_pd.concat([_hist, _cur], ignore_index=True).sort_values("date"),
                              with_counts=True)
    else:
        _fc = so.current_form(with_counts=True)
    # value for the model, count for the card - a promoted club with 2 recent games should not
    # look like a club with 6, and current_form now refuses to reach back a decade to find them.
    form = {t: v for t, (v, _n) in _fc.items()}
    form_n = {t: _n for t, (_v, _n) in _fc.items()}
    shares = ps.load_shares()
    # (team_strength_index.csv is NOT read here. It used to be, and the value was never used -
    #  a dead read of a file built on LAST season's clubs. The live table comes from
    #  build_strength_2627 below, on this season's clubs with the cold-start shrinkage applied.)
    players = read_csv(os.path.join(ROOT, "outputs", "player_rankings_2026_27.csv"))
    aidx = {t: i for i, t in enumerate(model["teams"])}

    # The active gameweek is needed by the scorer-minutes block below AND by the fantasy
    # section much further down. Computed once, here, because the fixture cards need it
    # first; it depends only on weeks_raw and events, both already built.
    last_finished = max([wk["gw"] for wk in weeks_raw
                         if all(fx["id"] in {e["id"] for e in events if e["finished"]}
                                for fx in wk["fixtures"])] or [0])
    active_gw = min(last_finished + 1, weeks_raw[-1]["gw"])

    # RULE 48: expected minutes for the scorer model. The share is a RATE times expected
    # minutes, so without this the prior is spread over ~31 squad players when only ~14
    # play, and every real scorer is diluted. Built once here and handed to both the fixture
    # card and the FPL projection, so the two cannot drift apart.
    scorer_minutes = {}
    try:
        import fpl_minutes as fm
        import simulate_fpl as sf        # also imported further down; `sf` is function-local,
        # so without this line it is unbound HERE and the whole block silently falls back to
        # availability weights -- which is precisely the dilution this block exists to stop.
        _sp = sf.fpl_players()
        _mn = fm.predict(_sp, active_gw)
        # Keyed BOTH ways: (club, surname, position) always, and (club, surname) only where
        # that surname belongs to exactly one FPL player at the club. A shared surname with
        # no position match is then unresolvable by design rather than resolved to whichever
        # namesake happened to be seen last -- see prem_scorer._minutes_for.
        _bysn = {}
        for _p in _sp:
            _m = _mn.get(_p["id"])
            if not _m:
                continue
            _club, _sn = ps.canon_team(_p["ot"]), ps._surname(_p["name"])
            _pos = ps.canon_pos(_p.get("pos"))
            if _pos:
                scorer_minutes[(_club, _sn, _pos)] = _m["exp_min"]
            _bysn.setdefault((_club, _sn), []).append(_m["exp_min"])
        _amb = 0
        for _k, _v in _bysn.items():
            if len(_v) == 1:
                scorer_minutes[_k] = _v[0]
            else:
                _amb += 1
        print(f"  scorer minutes: {len(_bysn)} players"
              + (f" ({_amb} ambiguous surname(s), resolved by position only)" if _amb else ""))
    except Exception as _e:        # fall back to availability weights, never fail the build
        _sp = None
        print(f"  ! scorer minutes unavailable, using availability only ({_e})")

    # availability weights for the scorer model, from FPL status/chance-of-playing
    avail = {}
    for n in fpl["news"]:
        w = 0.0 if n["flag"] == "out" else ((n.get("chance") or 50) / 100.0 if n["flag"] == "doubt" else 1.0)
        avail[(ps.canon_team(n["team"]), ps._surname(n["who"]))] = w
    # news indexed by club so each card can show its own absentees
    news_by_team = {}
    for n in fpl["news"]:
        news_by_team.setdefault(n["team"], []).append(n)

    def reliability(h, a, priced, vig, cold_pair):
        """0-100 DATA-QUALITY score for a fixture, with reasons.

        RULE 43. This was called "confidence", which it is not. It is not a calibrated
        probability, it is not derived from the model's own uncertainty, and it says nothing
        about how likely the forecast is to be right. It starts at 100 and subtracts
        hand-chosen penalties for known data problems: no rating history, stale team news, no
        market line to cross-check. That is a reliability-of-inputs indicator, and it is now
        named and presented as one.
        """
        c, why = 100, []
        if cold_pair:
            c -= 50; why.append("newly-promoted team, no rating history (priors are guesses)")
        if fpl["season"] != "2026/27":
            c -= 10; why.append("team news is last-season (FPL not rolled over)")
        if not priced:
            c -= 6; why.append("no market line yet to cross-check")
        elif vig is not None and vig > 8:
            c -= 8; why.append(f"soft/thin line (vig {vig:.1f}%)")
        c = max(5, min(100, c))
        tier = "high" if c >= 75 else ("medium" if c >= 55 else "low")
        if cold_pair:
            tier = "low"          # promoted-team inputs are too thin to rely on
        return c, tier, why

    weeks, n_edges, n_odds = [], 0, 0
    for wk in weeks_raw:
        matches = []
        for e in wk["fixtures"]:
            h, a = e["home"], e["away"]
            # RULE 49: one pipeline. The blend, the normalisation and the rounding are
            # forecast.forecast(), which every backtest calls too, so the evidence page
            # cannot drift away from the numbers on the card again.
            fc = F.forecast(model, h, a, form=form, mapping=mapping, weights=(wdc, wsup))
            dp = fc
            p = fc["p"]
            hf, af = form.get(h, 0), form.get(a, 0)
            hfn, afn = form_n.get(h, 0), form_n.get(a, 0)
            ph, pd_, pa = fc["pct"]
            cold_pair = (h in cold or a in cold)
            priced = bool(e["odds"])
            vig = e["odds"]["overround"] if priced else None
            conf, tier, conf_why = reliability(h, a, priced, vig, cold_pair)

            edge = None
            if priced:
                n_odds += 1
                dec = e["odds"]["dec"]
                evs = {k: (float(p[i]) * dec[k] - 1) * 100 for i, k in enumerate(("h", "d", "a"))}
                side, best = max(evs.items(), key=lambda kv: kv[1])
                if best >= EDGE_MIN:
                    # grade the edge by confidence. Cold-start (promoted) fixtures can NEVER be
                    # RULE 43: these grade the SIZE OF THE DISAGREEMENT with the market, not
                    # a bet. This desk has never demonstrated an edge: blending toward the
                    # closing line improved the score at every weight over 1,893 matches, and
                    # every apparent profit collapsed once its two luckiest tickets were
                    # removed. A gap is a thing to investigate, not a thing to back.
                    grade = ("low" if cold_pair
                             else ("wide" if tier == "high"
                                   else ("watch" if tier == "medium" else "low")))
                    if grade == "wide":
                        n_edges += 1
                    edge = {"side": {"h": h, "d": "Draw", "a": a}[side],
                            "ev": round(best, 1), "odds": dec[side], "grade": grade}

            # "why this pick" factors
            ih, ia = aidx.get(h), aidx.get(a)
            ah = round(float(model["attack"][ih]), 2) if ih is not None else None
            da = round(float(model["defense"][ia]), 2) if ia is not None else None
            fav = h if ph >= pa and ph >= pd_ else (a if pa >= pd_ else "Draw")
            why = {
                "fav": fav, "confidence": conf, "tier": tier, "conf_reasons": conf_why,
                "factors": [
                    {"k": "Long-run strength", "v": f"{h} net {round(float(model['attack'][ih]+model['defense'][ih]),2) if ih is not None else 'n/a'} vs {a} net {round(float(model['attack'][ia]+model['defense'][ia]),2) if ia is not None else 'n/a'}"},
                    {"k": "Recent form (last 6)",
                     "v": (f"{h} {hf:+d}" + (f" ({hfn} games)" if hfn < 6 else "")
                           + f" vs {a} {af:+d}" + (f" ({afn} games)" if afn < 6 else ""))},
                    {"k": "Expected goals", "v": f"{dp['xg_h']:.2f} - {dp['xg_a']:.2f}"},
                    {"k": "vs market", "v": (f"{edge['side']} +{edge['ev']}% ({edge['grade']})" if edge else ("in line with market" if priced else "no market yet"))},
                ],
            }

            # Kalshi cross-reference (display only — never feeds the model or the edge above)
            kro = kmk.get((h, a))
            kal = None
            if kro:
                cmp_ = kalshi.compare((float(p[0]), float(p[1]), float(p[2])), kro)
                b = cmp_["best"]
                nm = {"h": h, "d": "Draw", "a": a}
                kal = {
                    "url": kro["url"], "event": kro["event"], "vig": kro["vig"],
                    "vol": kro["vol"], "thin": kro["thin"], "rows": cmp_["rows"],
                    "mid": {k2: (round(kro["legs"][k2]["mid"] * 100, 1)
                                 if kro["legs"][k2]["mid"] is not None else None)
                            for k2 in ("h", "d", "a")},
                    "entry": ({"side": nm[b["leg"]], "ev": b["ev"], "ask": b["ask"],
                               "model": b["model"], "kalshi": b["kalshi_mid"],
                               # an entry is only "candidate" when the market is liquid AND the
                               # fixture isn't cold-start; otherwise it's flagged, never promoted
                               "grade": ("candidate" if (b["ev"] >= 5 and not kro["thin"]
                                                         and not cold_pair and tier == "high")
                                         else "watch" if b["ev"] >= 5 else "none")}
                              if b and b["ev"] is not None else None),
                }

            # ---- PROPS: BTTS / totals / spreads, priced off the SAME score matrix ----
            Mx, _, _ = dc.score_matrix(model, h, a)
            pm = kalshi.price_props(Mx.tolist())
            kp = kprops.get((h, a))
            plist = []
            def add_prop(kind, label, line, side, mp, leg):
                ask = leg["ask"] if leg else None
                bid = leg["bid"] if leg else None
                mid = leg["mid"] if leg else None
                ev = round((mp / ask - 1) * 100, 1) if ask and ask > 0 else None
                plist.append({
                    "kind": kind, "label": label, "line": line, "side": side,
                    "model": round(mp * 100, 1),
                    "bid": round(bid * 100, 1) if bid is not None else None,
                    "ask": round(ask * 100, 1) if ask is not None else None,
                    "mid": round(mid * 100, 1) if mid is not None else None,
                    "thin": (leg or {}).get("thin", True), "ev": ev,
                    "url": (leg or {}).get("url", ""),
                })
            # always publish the model's prop prices, with or without a Kalshi quote
            add_prop("btts", "Both teams to score", None, None, pm["btts"],
                     (kp or {}).get("btts"))
            kt_tot = {t["line"]: t["leg"] for t in (kp or {}).get("total", [])}
            for ln in (1.5, 2.5, 3.5):
                add_prop("total", f"Over {ln} goals", ln, None, pm["over"][int(ln)], kt_tot.get(ln))
            kt_sp = {(s["side"], s["line"]): s["leg"] for s in (kp or {}).get("spread", [])}
            for ln in (1.5, 2.5):
                add_prop("spread", f"{h} wins by >{ln}", ln, "h", pm["home_by"][int(ln)], kt_sp.get(("h", ln)))
                add_prop("spread", f"{a} wins by >{ln}", ln, "a", pm["away_by"][int(ln)], kt_sp.get(("a", ln)))
            # ---- TEAM CORNERS: the one market with validated out-of-sample signal.
            # prem_corners beat a naive baseline by 7.7% on TEAM corners (corr 0.375) and by
            # 0.4% on totals (corr 0.123), so only the team side is priced here as a prop.
            kt_c = {(c["side"], c["line"]): c["leg"] for c in (kp or {}).get("tcorners", [])}
            cprice = pcorn.price(cmodel, h, a)
            for (sd, ln), leg in sorted(kt_c.items()):
                book = cprice["home_at_least"] if sd == "h" else cprice["away_at_least"]
                if ln in book:
                    who = h if sd == "h" else a
                    add_prop("tcorners", f"{who} {ln}+ corners", ln, sd, book[ln] / 100.0, leg)

            # ---- CORRECT SCORE and TEAM TOTAL: pure marginals of the same score matrix.
            # No new model - we were already computing these cells and discarding them.
            for sc in (kp or {}).get("score", []):
                i, j = sc["hs"], sc["as"]
                mp = pm["score"].get((i, j))
                if mp is not None:
                    add_prop("score", f"{i}-{j}", (i, j), None, mp, sc["leg"])
            for tt in (kp or {}).get("teamtotal", []):
                book = pm["home_goals_at_least"] if tt["side"] == "h" else pm["away_goals_at_least"]
                mp = book.get(tt["line"])
                if mp is not None:
                    who = h if tt["side"] == "h" else a
                    add_prop("teamtotal", f"{who} {tt['line']}+ goals", tt["line"], tt["side"],
                             mp, tt["leg"])

            # a prop entry is only worth showing when the quote is real AND the fixture is sound
            best_prop = None
            live_props = [p_ for p_ in plist if p_["ev"] is not None and not p_["thin"]]
            if live_props and not cold_pair and tier == "high":
                b2 = max(live_props, key=lambda x: x["ev"])
                if b2["ev"] >= 5:
                    best_prop = {"label": b2["label"], "ev": b2["ev"], "ask": b2["ask"]}
            props = {"rows": plist, "quoted": sum(1 for p_ in plist if p_["ask"] is not None),
                     # `.get("btts", {})` returns None when the key EXISTS but is null, which
                     # Kalshi does when a prop series has no live market - the {} default never
                     # applies. Crashed the whole build the first time it happened unattended.
                     "best": best_prop, "url": ((kp or {}).get("btts") or {}).get("url", "")}

            # corners: team markets carry real signal, totals validated at only +0.4% vs naive
            cp = pcorn.price(cmodel, h, a)
            cactual = None
            if e["finished"]:
                _st = feeds.espn_match_stats(espn_ids.get(e["id"]))
                if _st:
                    try:
                        cactual = {"h": int(_st[0]["stats"].get("wonCorners", 0)),
                                   "a": int(_st[1]["stats"].get("wonCorners", 0))}
                    except (TypeError, ValueError):
                        cactual = None
            corners = {"xc_home": cp["xc_home"], "xc_away": cp["xc_away"], "xc_total": cp["xc_total"],
                       "home_at_least": cp["home_at_least"], "away_at_least": cp["away_at_least"],
                       "total_at_least": cp["total_at_least"], "total_weak": True,
                       "actual": cactual}

            kt = datetime.fromisoformat(e["utc"].replace("Z", "+00:00"))
            slug = f"{e['home_abbr']}-{e['away_abbr']}".lower()
            matches.append({
                "id": slug, "home": h, "away": a,
                # RULE 51: the PROVIDER's fixture id, kept so the ledger key survives a
                # reschedule and a club rename. `id` above is a display slug and is not it.
                "fixture_id": str(e.get("id") or ""),
                "home_abbr": e["home_abbr"], "away_abbr": e["away_abbr"],
                "home_color": e["home_color"], "away_color": e["away_color"],
                "venue": e["venue"], "time": kt.strftime("%a %d %b %H:%M"),
                "status": e["status"], "finished": e["finished"], "live": e["live"],
                "result": (f"{e['hs']}-{e['as']}" if e["finished"] and e["hs"] is not None else None),
                # the absolute kickoff, kept so RULE 42 can compare against a real clock -
                # m["time"] is a display string with no year and no timezone
                "utc": e.get("utc", ""),
                "ph": ph, "pd": pd_, "pa": pa,
                "fair": {k: round(1 / float(p[i]), 2) for i, k in enumerate(("h", "d", "a"))},
                "mkt": e["odds"], "edge": edge, "conf": conf, "tier": tier,
                "reliability": conf, "reliability_tier": tier, "why": why,
                "kalshi": kal, "props": props, "corners": corners,
                "score": top_scores(model, h, a)[0]["s"],
                "scorelines": top_scores(model, h, a),
                "xg": f"{dp['xg_h']:.2f} - {dp['xg_a']:.2f}",
                "form": {"h": hf, "a": af},
                "scorers": {"h": [{"n": n, "p": round(v * 100)} for n, v in ps.match_scorers(h, dp["xg_h"], shares, avail, scorer_minutes, n=3)],
                            "a": [{"n": n, "p": round(v * 100)} for n, v in ps.match_scorers(a, dp["xg_a"], shares, avail, scorer_minutes, n=3)]},
                "news": {"h": news_by_team.get(h, [])[:3], "a": news_by_team.get(a, [])[:3]},
                "cold_start": cold_pair,
            })
        weeks.append({"gw": wk["gw"], "matches": matches,
                      "start": wk["fixtures"][0]["utc"][:10]})

    # ---- FPL WEEK-BY-WEEK: only ever simulate the ACTIVE gameweek (never all 38), and only
    # reveal it 2 days before its first kickoff. The team is regenerated from the freshest data
    # each build, so the model effectively re-learns each matchweek. ----
    import simulate_fpl as sf
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    # last_finished / active_gw are computed once, above the fixture cards, which need them
    active_wk = next(w for w in weeks_raw if w["gw"] == active_gw)
    first_ko = min(fx["utc"] for fx in active_wk["fixtures"])
    reveal_at = datetime.fromisoformat(first_ko.replace("Z", "+00:00")) - timedelta(days=2)
    locked = now_dt < reveal_at
    fpl_players = _sp if _sp is not None else sf.fpl_players()
    active_rows = sf.project_gw(active_gw, players=fpl_players, model=model, shares=shares,
                                weeks=weeks_raw, avail=avail, minutes=scorer_minutes)
    active_team = sf.build_team(active_gw, weeks=weeks_raw, team_meta=team_meta, rows=active_rows)

    # RULE 34: lock EVERY player projection before kickoff, then grade it. Match outcomes and
    # prop markets have been forward-tested since day one; players never were, so the minutes
    # model and the scorer model have been emitting numbers for weeks with nothing checking
    # them. One row per (gw, player), written once and never restated.
    try:
        import player_ledger as pl
        players_graded = pl.record(
            active_gw, active_rows, now_dt.isoformat(timespec="minutes"),
            finished=bool(last_finished and last_finished >= active_gw),
            first_ko=first_ko)
        pg = players_graded
        print(f"  player ledger: {pg['tracked']} locked (+{pg.get('locked_now', 0)} new), "
              f"{pg.get('graded', 0)} graded"
              + (f" | start Brier {pg['brier_start']} vs {pg['brier_start_base']} base, "
                 f"minutes MAE {pg['mae_minutes']}" if pg.get("graded") else ""))
    except Exception as e:                    # never let the ledger take the build down
        players_graded = None
        print(f"  ! player ledger skipped ({e})")
    # ---- TRANSFER REALITY: you hold last week's squad and get ONE free transfer (extras -4).
    # build_team drafts from scratch, which is only reachable in GW1 or on a wildcard, so we
    # also compute what you can actually GET TO from the squad you hold. ----
    # Source of truth is the FPL API - the squad you ACTUALLY hold, with your real bank.
    # (The model's own GW1 snapshot was tainted, and using it as the starting squad produced
    # advice to buy a player the user already owned.) Falls back to the snapshot only if no
    # entry id is configured in fpl_config.json.
    real = fpl_transfers.real_squad(active_gw)
    if real:
        held = real["ids"]
        by_price = {p["id"]: p["price"] for p in fpl_players}
        budget = round(sum(by_price.get(i, 0.0) for i in held) + real["bank"], 1)
        src = f"FPL entry {real['entry']} (picks as of GW{real['src_gw']})"
    else:
        held = fpl_transfers.held_squad(active_gw)
        budget, src = 100.0, "model snapshot (no FPL entry id configured)"
    # A transfer is not a one-week decision, so the planner is given the next gameweeks too and
    # optimises the decayed total (fpl_transfers.HORIZON / DECAY). Future weeks project from the
    # same model and the same minutes model; only the fixtures differ.
    future_rows = []
    for k in range(1, fpl_transfers.HORIZON):
        if any(w["gw"] == active_gw + k for w in weeks_raw):
            future_rows.append(sf.project_gw(active_gw + k, players=fpl_players, model=model,
                                             shares=shares, weeks=weeks_raw))
    # FORM vs QUALITY (see fpl_form.py) - built here rather than at render time because the
    # transfer bar needs it. Failing to build it must not take the planner down with it.
    try:
        form_rows, _ = fpl_form.build()
        for fr in form_rows:
            fr["quadrant"] = fpl_form.quadrant(fr)
    except Exception as e:
        form_rows = []
        print(f"  form ratings: FAILED ({e})")
    form_map = {int(f["id"]): float(f["form_adj"]) for f in form_rows if str(f.get("id", "")).isdigit()}
    # RULE 57: the real number of free transfers, replayed from your FPL history. This was a
    # hard-coded 1, which priced a free second transfer as a -4 hit.
    n_free = ((real or {}).get("free_transfers") if real else None) or 1
    transfer_plan = (fpl_transfers.plan(active_rows, held, budget=budget, free_transfers=n_free,
                                        all_players=fpl_players, future_rows=future_rows,
                                        form=form_map) if held else None)
    if transfer_plan:
        transfer_plan["source"] = src
        transfer_plan["budget"] = budget
        # RULE 57: who to start and captain AFTER the recommended moves, with the scorer
        # model's position bias removed (defenders' goal chances run ~3x too high).
        try:
            import fanduel as _fdc
            _pl = os.path.join(HERE, "player_ledger.csv")
            _cal = _fdc.scorer_calibration(read_csv(_pl) if os.path.exists(_pl) else [])
            transfer_plan["lineup"] = fpl_transfers.lineup(transfer_plan["best"]["squad"], _cal)
            transfer_plan["scorer_calibration"] = {k: round(v, 2) for k, v in _cal.items()}
        except Exception as e:
            transfer_plan["lineup"] = None
            print(f"  ! lineup skipped ({type(e).__name__}: {e})")
    if transfer_plan:
        transfer_plan["gws"] = [active_gw + k for k in range(len(future_rows) + 1)]
        transfer_plan["future_gws"] = transfer_plan["gws"][1:]
        print(f"  transfers: {transfer_plan['verdict']}"
              f" | held XI {transfer_plan['base_xi']} pts this week, bank {transfer_plan['bank']}m"
              f" | objective = {transfer_plan['horizon']} GW, decay {transfer_plan['decay']}")
    elif held:
        print("  transfers: held squad could not be resolved from this week's player pool")
    else:
        print("  transfers: no held squad yet - the from-scratch draft IS the advice this week")
    # The squad that gets graded must be the one you could actually FIELD: last week's squad
    # plus the recommended transfer(s). Grading the from-scratch draft measures a team no one
    # could have owned. In GW1 (or after a wildcard) there is no held squad and the draft IS
    # the advice, so it is graded as-is.
    draft_team = active_team
    if transfer_plan:
        reach = fpl_transfers.decorate(transfer_plan["best"]["squad"], active_gw,
                                       weeks=weeks_raw, team_meta=team_meta)
        if reach:
            reach["draft"] = {k: draft_team[k] for k in ("cost", "formation", "xi_proj",
                                                         "captain", "squad", "bench_order")}
            active_team = reach
    active_team["transfers"] = transfer_plan
    active_team["draft_only"] = held is None
    active_team["locked"] = locked
    active_team["reveal_at"] = reveal_at.isoformat(timespec="minutes")
    active_team["first_kickoff"] = first_ko
    picks_gw = [{"nm": r["name"], "team": r["team"], "pos": r["pos"], "price": r["price"],
                 "proj": r["proj"], "own": r["own"]} for r in active_rows[:16]]
    print(f"  active GW={active_gw} (last finished {last_finished}); "
          f"reveal {reveal_at.date()}; locked={locked}")

    # The chip advisor values the wildcard against the squad you hold, so it must be handed the
    # SAME held squad the transfer planner used (Rule 12) - re-deriving it from the model's own
    # snapshot valued the chip against a squad the user does not own.
    chips = fpl_chips.advise(active_gw, active_team, active_rows, held=held, held_source=src)
    if chips:
        print(f"  chips: {chips['summary']} | held squad: {chips['held_n']} from {chips['held_source']}")
    # forward-test: snapshot the active team's projections, grade past weeks vs actual FPL points
    forward = forward_test(active_gw, active_team, weeks_raw, events, now_dt.isoformat(timespec="minutes"))

    # strength index over THIS SEASON'S clubs (relegated sides gone, promoted sides in)
    ABBR = {m["home"]: m["home_abbr"] for w in weeks for m in w["matches"]}
    COL = {m["home"]: m["home_color"] for w in weeks for m in w["matches"]}
    strength_rows = build_strength_2627(model, clubs, cold)
    for r in strength_rows:
        r["abbr"] = ABBR.get(r["team"], r["team"][:3].upper())
        r["color"] = COL.get(r["team"], "#5B7A72")
    # attach each player's current club news count is not needed; players list stays model-based
    players_2627 = [{"pos": p["position"], "nm": p["player"], "team": p["latest_team"],
                     "rating": float(p["rating"]),
                     "g": float(p["w_goals"]), "a": float(p["w_assists"])} for p in players[:15]]

    # ---- per-source freshness (each feed carries its own "as of" + rule) ----
    now = datetime.now(timezone.utc)
    news_dates = [n["added"] for n in fpl["news"] if n.get("added")]
    model_asof = dc.get_model().get("date_max", "")
    bt = {}
    bt_path = os.path.join(HERE, "backtest.json")
    if os.path.exists(bt_path):
        bt = json.load(open(bt_path))
    sources = [
        {"key": "fixtures", "name": "Fixtures", "src": "ESPN", "as_of": now.isoformat(timespec="minutes"),
         "fresh": True, "rule": "refetched every build", "note": f"{sum(len(w['matches']) for w in weeks)} fixtures"},
        {"key": "odds", "name": "Market odds", "src": "ESPN / DraftKings", "as_of": now.isoformat(timespec="minutes"),
         "fresh": n_odds > 0, "rule": "priced fixtures only; books open ~1 week out",
         "note": f"{n_odds} of {sum(len(w['matches']) for w in weeks)} priced"},
        {"key": "news", "name": "Team news", "src": "FPL", "as_of": (max(news_dates) if news_dates else ""),
         "fresh": fpl["season"] == "2026/27", "rule": "stale until FPL rolls the new season on",
         "note": f"serving {fpl['season']} ({fpl['current_gw']})"},
        {"key": "model", "name": "Model ratings", "src": "Dixon-Coles", "as_of": model_asof,
         "fresh": True, "rule": "refit on daily rebuild", "note": f"trained through {model_asof}"},
        {"key": "backtest", "name": "Validation", "src": "walk-forward", "as_of": (bt.get("meta") or {}).get("generated_at", ""),
         "fresh": bool(bt), "rule": "out-of-sample evidence behind every edge",
         "note": (f"RPS {bt['headline'][0]['rps']}" if bt else "not run")},
    ]

    data = {
        "meta": {
            "generated_at": now.isoformat(timespec="minutes"),
            "season": "2026/27", "weeks": len(weeks),
            "fixtures": sum(len(w["matches"]) for w in weeks),
            "sources_line": "ESPN (fixtures, odds) + FPL (team news) + local Dixon-Coles model",
            "fpl_season": fpl["season"], "fpl_gw": fpl["current_gw"],
            "fpl_stale": fpl["season"] != "2026/27",
            "cold_start": sorted(cold),
            "model": f"Dixon-Coles {wdc:g} x supremacy-form {wsup:g}",
            "priced": n_odds, "edges": n_edges,
        },
        "sources": sources,
        "weeks": weeks, "strength": strength_rows,
        "news": fpl["news"], "ticker": fpl["news"][:16],
        "team": active_team, "active_gw": active_gw, "picks_gw": picks_gw,
        "forward": forward, "chips": chips,
        "players": players_2627, "backtest": bt,
    }
    data["meta"]["active_gw"] = active_gw
    data["meta"]["team_locked"] = active_team["locked"]
    data["fanduel"] = fanduel_section(weeks, active_gw, model, shares, avail, scorer_minutes,
                                      active_rows, now_dt)
    _fd = data["fanduel"]
    print(f"  FanDuel: {_fd.get('status')} | {_fd.get('legs', 0)} legs priced, "
          f"{len(_fd.get('singles', []))} singles, {len(_fd.get('combos', []))} combos"
          + (f" | {_fd.get('note')}" if _fd.get("note") else ""))
    data["transfers"] = transfer_plan
    # YOUR OWN SCORES, beside the model's. The forward test answers "is the model any good";
    # this answers "how am I doing", which is the question you actually open the page for.
    you = fpl_transfers.entry_history()
    data["you"] = you
    if you:
        byg = {w["gw"]: w for w in you["weeks"]}
        for wk in (forward.get("weeks") if isinstance(forward, dict) else []) or []:
            mine = byg.get(wk.get("gw"))
            if mine:
                wk["you"] = mine["points"]
                wk["you_bench"] = mine["bench"]
                wk["you_rank"] = mine["rank"]
                # the comparison that matters: your squad vs the one the model picked
                if wk.get("actual") is not None:
                    wk["vs_model"] = round(mine["points"] - wk["actual"], 1)
        print(f"  your FPL: {you['total']} pts over {len(you['weeks'])} gameweeks "
              f"(latest rank {you['weeks'][-1]['rank']:,})")
    # FORM vs QUALITY, kept separate on purpose - see fpl_form.py. Conflating them is what
    # makes raw "form" tables recommend the player about to regress. Built earlier, because the
    # transfer bar consumes it; this only renders what is already computed.
    data["form"] = form_rows[:60]
    if form_rows:
        hot = [f for f in form_rows if f["quadrant"] == "hot elite"][:5]
        print(f"  form ratings: {len(form_rows)} players; hot elite -> "
              + ", ".join(f["name"] for f in hot))
    data["meta"]["reveal_at"] = active_team["reveal_at"]

    # RULE 5: record every prediction (with the closing line) BEFORE kickoff, then grade it
    # against the result + closing odds once the game is played. This is the live evidence log.
    if players_graded:
        data["players_graded"] = players_graded

    # RULE 38: display-only. Attached AFTER every model number is final, so it cannot
    # influence ph/pd/pa, edges, tiers or props even by accident.
    _c = attach_council(data["weeks"])
    if _c["forecasts"]:
        print(f"  AI Council (display only): {_c['forecasts']} locked forecast(s) attached, "
              f"{_c['with_reasoning']} with saved reasoning")
    # RULE 50 (audit §10): publish the Council's record so the page states its sample size
    # instead of leaving a reader to infer one from a confident-looking panel. A handful of
    # forecasts is not evidence, and the only way to make that obvious is to print the count
    # next to the numbers.
    try:
        import council_ledger as _cl
        data["council_record"] = _cl.summary()
        _r = data["council_record"]
        print(f"  council record: {_r['graded']} graded of {_r['valid']} valid "
              f"({_r['late']} late, excluded) | council RPS {_r['council_rps']} "
              f"vs model {_r['model_rps']} vs market {_r['market_rps']} (n={_r['market_n']})")
    except Exception as _e:
        data["council_record"] = None
        print(f"  ! council record unavailable ({_e})")

    # RULE 44: declare what each store should hold, and what it actually does.
    _played = len([m for wk in data["weeks"] for m in wk.get("matches", []) if m.get("finished")])
    try:
        # `fixture` is already the match id and there is one row per team, so the distinct
        # count IS the fixture count - halving it again reported 25 of 50.
        _tm = len({r["fixture"] for r in read_csv(
            os.path.join(ROOT, "outputs", "team_match_2026_27.csv"))})
    except Exception:
        _tm = 0
    try:
        _fm = len({(r["date"], frozenset((r["team"], r["opponent"]))) for r in read_csv(
            os.path.join(ROOT, "outputs", "team_fotmob_2026_27.csv"))})
    except Exception:
        _fm = 0
    check_source("fixtures", "Fixture feed", len([m for wk in data["weeks"]
                                                  for m in wk.get("matches", [])]),
                 380, as_of=data["meta"]["generated_at"], critical=True)
    check_source("team_match", "Per-match team stats", _tm, _played,
                 as_of=data["meta"]["generated_at"],
                 note="drives form and the rolling tables")
    check_source("team_rich", "Rich team stats (xG, shots)", _fm, _played,
                 as_of=data["meta"]["generated_at"],
                 note="xG strength index; a short store silently narrows it")
    check_source("strength", "Strength index clubs", len(data.get("strength") or []), 20,
                 as_of=data["meta"]["generated_at"])
    data["source_health"] = source_report()
    if data["source_health"]["any_incomplete"]:
        bad = [r["name"] for r in data["source_health"]["sources"] if r["status"] != "ok"]
        print(f"  source health: {', '.join(bad)} incomplete - shown as stale on the desk")

    data["results"] = match_log()
    if data["results"].get("matches"):
        r = data["results"]
        print(f"  played record: {len(r['matches'])} matches through GW{r['through_gw']}, "
              f"{len(r['players'])} standout player gameweeks")

    data["settled"] = record_ledger(weeks, now.isoformat(timespec="minutes"), model=model)
    data["settled_props"] = record_props_ledger(weeks, now.isoformat(timespec="minutes"))
    with open(OUT, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    print(f"wrote {OUT}: {data['meta']['fixtures']} fixtures, {n_odds} priced, "
          f"{n_edges} edges, {len(data['news'])} news rows "
          f"({os.path.getsize(OUT)/1024:.0f} KB)")


if __name__ == "__main__":
    build()
