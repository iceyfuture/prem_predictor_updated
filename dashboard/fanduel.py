"""
fanduel.py — FanDuel's prices as percentages, beside the model, cut down to a short list.

For every FanDuel price the desk can model it records:
    FanDuel %   1 / decimal odds - what the price says, margin included
    fair %      the same with the margin removed, when FanDuel quotes both sides
                (result, totals, BTTS, team corners). Goalscorer and shots-on-target props
                are "yes"-only, so there is no second side to remove a margin from.
    model %     the desk's own number
    EV          model % x decimal odds - 1: what a $1 bet returns on average IF the model is right

Then it keeps three short lists - the page is meant to be read in ten seconds:
    best singles   positive EV, model >= 30% (no lottery tickets), max two per match
    most probable  model >= 65% and not overpriced - the "what is most likely to happen" list
    best combos    2-3 legs from DIFFERENT matches, paying 3x-5x. FanDuel prices a cross-game
                   parlay as the product of the legs, so its price is known exactly; same-game
                   parlays are repriced by FanDuel and are left out.

Where a number is known to be weak it says so rather than ranking it as if it were not:
    result      the model underrates heavy favourites (5 seasons: 70%+ favourites won 78.5%,
                the model said 70.3%), so an underdog it "likes" is flagged and not ranked
    scorer      the scorer model over-predicts; each position is recalibrated on its own graded
                record before it is compared with anything
    corners     corners have been close to a coin flip for every forecaster this season
    thin        a player rate built on under 700 minutes is shown but not ranked
    big gaps    more than 15 points from FanDuel's fair price is shown but not ranked - at that
                size the market usually knows something the model does not
"""
import itertools, math
from collections import defaultdict

FAMILY = {"moneyline": "Result", "total_goals": "Goals", "both_teams_to_score": "BTTS",
          "team_total_corners": "Corners", "anytime_goal_scorer": "Scorer",
          "player_shots_on_target": "Shots on target"}
MIN_SINGLE_P, MIN_SINGLE_EV = 0.30, 0.03
PROBABLE_P = 0.65
COMBO_POOL_P, COMBO_MIN, COMBO_MAX = 0.55, 3.0, 5.0
THIN_MIN = 700
MAX_GAP_PTS = 15      # further than this from FanDuel's fair price: shown, flagged, not ranked


def dec(r):
    d = r.get("odds_decimal")
    if d:
        return float(d)
    a = r.get("odds_american")
    if a in (None, ""):
        return None
    a = float(a)
    return 1 + a / 100 if a > 0 else 1 + 100 / -a


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def scorer_calibration(ledger_rows, min_n=150):
    """Position -> (goals scored / probability shown), on graded rows. Below `min_n` rows a
    position keeps factor 1.0 rather than being corrected on noise."""
    tot = defaultdict(lambda: [0.0, 0.0, 0])
    for r in ledger_rows:
        if not r.get("graded"):
            continue
        p = _f(r.get("close_p_score_shown")) if r.get("close_p_score_shown") not in (None, "") \
            else _f(r.get("p_score_shown"))
        if p is None:
            continue
        p = p / 100 if p > 1 else p
        t = tot[(r.get("pos") or "").upper().replace("GKP", "GK")]
        t[0] += 1.0 if (_f(r.get("goals")) or 0) > 0 else 0.0
        t[1] += p
        t[2] += 1
    return {k: (v[0] / v[1] if v[1] > 0 and v[2] >= min_n else 1.0) for k, v in tot.items()}


def legs(rows, events, matches, matrices, scorers, sot):
    """Every FanDuel price the desk can put a number on.

    rows      SharpAPI odds rows      events   {"home|away": event_id}
    matches   {(home, away): match dict from the build (ph/pd/pa, corners, time)}
    matrices  {(home, away): kalshi.price_props(...)}  - over / btts from the score matrix
    scorers   {(team, norm name): (p, pos)} calibrated   sot  player_props.build(...) output
    """
    import player_props as pp
    ev_to_fx = {eid: tuple(k.split("|", 1)) for k, eid in events.items()}
    groups = defaultdict(list)
    for r in rows:
        fx = ev_to_fx.get(r.get("event_id"))
        mt = r.get("market_type")
        if fx is None or mt not in FAMILY or dec(r) is None or dec(r) <= 1:
            continue
        st = (r.get("selection_type") or "").lower()
        line = _f(r.get("line"))
        if mt == "team_total_corners":
            side = st.split("_")[0] if "_" in st else ""
            g = (fx, mt, side, line)
        elif mt in ("total_goals",):
            g = (fx, mt, "", line)
        elif mt in ("moneyline", "both_teams_to_score"):
            g = (fx, mt, "", None)
        else:                                 # one-sided player props: each row stands alone
            g = (fx, mt, r.get("player_name"), line, id(r))
        groups[g].append(r)
    out = []
    for g, rs in groups.items():
        fx, mt = g[0], g[1]
        m = matches.get(fx)
        if m is None:
            continue
        h, a = fx
        two_sided = mt in ("moneyline", "total_goals", "both_teams_to_score", "team_total_corners")
        overround = sum(1 / dec(r) for r in rs) if two_sided and len(rs) >= 2 else None
        for r in rs:
            d = dec(r); st = (r.get("selection_type") or "").lower(); line = _f(r.get("line"))
            model, label, flags, extra = None, None, [], {}
            if mt == "moneyline":
                k = {"home": "ph", "draw": "pd", "away": "pa"}.get(st)
                if k:
                    model = m[k] / 100.0
                    label = {"home": f"{h} win", "draw": "Draw", "away": f"{a} win"}[st]
            elif mt == "total_goals" and line is not None and abs(line * 2 % 2 - 1) < 1e-9:
                over = matrices.get(fx, {}).get("over", {})
                k = int(line)
                if k in over or str(k) in over:
                    po = float(over.get(k, over.get(str(k))))
                    model = po if st == "over" else 1 - po if st == "under" else None
                    label = f"{'Over' if st == 'over' else 'Under'} {line:g} goals"
            elif mt == "both_teams_to_score":
                b = matrices.get(fx, {}).get("btts")
                yes = st == "yes" or (r.get("selection") or "").lower() == "yes"
                if b is not None:
                    model = b if yes else 1 - b
                    label = f"BTTS {'yes' if yes else 'no'}"
            elif mt == "team_total_corners" and line is not None and abs(line * 2 % 2 - 1) < 1e-9:
                side, ou = (st.split("_") + [""])[:2]
                c = m.get("corners") or {}
                tbl = c.get("home_at_least" if side == "home" else "away_at_least") or {}
                n = int(line + 0.5)
                v = tbl.get(n, tbl.get(str(n)))
                if v is not None and side in ("home", "away") and ou in ("over", "under"):
                    po = float(v) / 100.0
                    model = po if ou == "over" else 1 - po
                    team = h if side == "home" else a
                    label = f"{team} {'over' if ou == 'over' else 'under'} {line:g} corners"
                    flags.append("corners are a weak signal")
            elif mt == "anytime_goal_scorer":
                name = r.get("player_name") or r.get("selection") or ""
                hit = None
                for team in (h, a):
                    hit = scorers.get((team, pp.norm(name)))
                    if hit:
                        break
                if hit:
                    model, pos = hit
                    label = f"{name} to score"
                    extra["pos"] = pos
            elif mt == "player_shots_on_target" and st == "over" and line is not None:
                name = r.get("player_name") or ""
                hit = None
                for team in (h, a):
                    hit = sot.get((team, pp.norm(name)))
                    if hit:
                        break
                k = int(line + 0.5)
                if hit and k in hit["p"]:
                    model = hit["p"][k]
                    label = f"{name} {k}+ shots on target"
                    if hit["sample_min"] < THIN_MIN:
                        flags.append(f"thin sample ({hit['sample_min']} min)")
                    if hit["p_start"] < 0.8:
                        flags.append("may not start")
                    extra.update(rate90=hit["rate90"], sample_min=hit["sample_min"])
            if model is None or label is None:
                continue
            fd_pct = 1 / d
            fair = fd_pct / overround if overround else fd_pct
            leg = {"match": f"{h} v {a}", "time": m.get("time", ""), "utc": m.get("utc", ""),
                   "family": FAMILY[mt], "label": label, "american": r.get("odds_american"),
                   "decimal": round(d, 3), "fd_pct": round(fd_pct * 100, 1),
                   "fair_pct": round(fair * 100, 1), "two_sided": bool(overround),
                   "model_pct": round(model * 100, 1), "edge_pts": round((model - fair) * 100, 1),
                   "ev_pct": round((model * d - 1) * 100, 1), "flags": flags,
                   "updated": r.get("price_updated_at"), **extra}
            if mt == "moneyline" and fair < 0.35 and model - fair > 0.05:
                leg["flags"].append("model underrates favourites - not ranked")
                leg["bias"] = True
            if abs(model - fair) * 100 > MAX_GAP_PTS:
                # a gap this size usually means the model is missing information (news, a
                # player back, last season's form), not that the market is wrong
                leg["flags"].append(f"{abs(model - fair) * 100:.0f} pts from FanDuel - model likely missing information")
                leg["bias"] = True
            if any(f.startswith("thin") for f in leg["flags"]):
                leg["bias"] = True
            out.append(leg)
    return out


def pick(all_legs, n_single=6, n_probable=6, n_combo=3):
    rankable = [l for l in all_legs if not l.get("bias")]
    singles, per_match = [], defaultdict(int)
    for l in sorted(rankable, key=lambda x: -x["ev_pct"]):
        if l["ev_pct"] < MIN_SINGLE_EV * 100 or l["model_pct"] < MIN_SINGLE_P * 100:
            continue
        if per_match[l["match"]] >= 2:
            continue
        singles.append(l); per_match[l["match"]] += 1
        if len(singles) >= n_single:
            break
    probable = sorted([l for l in rankable if l["model_pct"] >= PROBABLE_P * 100
                       and l["ev_pct"] >= 0 and l["model_pct"] < 97],
                      key=lambda x: (-x["model_pct"], -x["ev_pct"]))
    prob_out, seen = [], set()
    for l in probable:
        if l["match"] in seen:
            continue
        prob_out.append(l); seen.add(l["match"])
        if len(prob_out) >= n_probable:
            break
    pool = [l for l in rankable if l["model_pct"] >= COMBO_POOL_P * 100 and l["ev_pct"] >= 0]
    pool = sorted(pool, key=lambda x: -x["ev_pct"])[:40]
    combos = []
    for n in (2, 3):
        for c in itertools.combinations(pool, n):
            if len({l["match"] for l in c}) < n:
                continue
            price = math.prod(l["decimal"] for l in c)
            if not (COMBO_MIN <= price <= COMBO_MAX):
                continue
            p = math.prod(l["model_pct"] / 100 for l in c)
            combos.append({"legs": [{k: l[k] for k in ("match", "label", "american", "model_pct", "fair_pct")}
                                    for l in c],
                           "decimal": round(price, 2), "american": _to_american(price),
                           "model_pct": round(p * 100, 1), "ev_pct": round((p * price - 1) * 100, 1)})
    combos.sort(key=lambda x: -x["ev_pct"])
    best, used = [], set()
    for c in combos:                          # three DIFFERENT combos, not one leg three times
        key = frozenset(l["label"] for l in c["legs"])
        if any(len(key & u) >= len(key) - 1 for u in used):
            continue
        best.append(c); used.add(key)
        if len(best) >= n_combo:
            break
    return singles, prob_out, best


def _to_american(d):
    return f"+{round((d - 1) * 100)}" if d >= 2 else f"{round(-100 / (d - 1))}"


def board(fd, matches, matrices, scorers, sot):
    """The dashboard's FanDuel section. Small on purpose."""
    base = {"status": fd.get("status"), "fetched_at": fd.get("fetched_at"),
            "age_min": fd.get("age_min"), "requests": fd.get("requests", 0),
            "partial": fd.get("partial", False), "note": fd.get("note", "")}
    if not fd.get("rows"):
        return dict(base, legs=0, singles=[], probable=[], combos=[])
    L = legs(fd["rows"], fd.get("events", {}), matches, matrices, scorers, sot)
    s, p, c = pick(L)
    fam = defaultdict(int)
    for l in L:
        fam[l["family"]] += 1
    return dict(base, legs=len(L), by_family=dict(fam), singles=s, probable=p, combos=c,
                matches=len({l["match"] for l in L}))
