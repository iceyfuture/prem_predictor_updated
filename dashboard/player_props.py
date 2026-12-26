"""
player_props.py — P(player has k+ shots on target) for the active matchweek.

WHERE THE NUMBERS COME FROM
  shots on target per player per match   ESPN's match summary (`rosters`), already cached by
                                         team_stats.py as .cache/espn_sum_<id>.json. FPL does
                                         not publish shots at all.
  minutes per player per match           FPL's per-gameweek file (ESPN has none)
  opponent and venue strength            this season's team-match file
  this week's start chance / minutes     the desk's own minutes model (the player-ledger rows)

THE MODEL
  rate   = opponent-adjusted SOT per 90, shrunk toward the position mean with K_MIN
           pseudo-minutes (a 300-minute hot streak cannot read as elite)
  lambda = rate x minutes/90 x opponent SOT-conceded factor x venue factor
  P(k+)  = Poisson tail, mixed over "starts" and "comes off the bench", CONDITIONAL on the
           player appearing - FanDuel and DraftKings void a player prop if he does not play
Poisson, not negative binomial: on full 90-minute appearances the median variance/mean of a
player's SOT is 0.82, so there is no overdispersion to model.

VALIDATED, WALK-FORWARD, GW8-16 (each week predicted from earlier weeks only, minutes known):
    1+ SOT  n=2745  predicted 21.9%  actual 22.8%  Brier 0.1447 vs 0.1760 base rate
    2+ SOT  n=2745  predicted  4.9%  actual  5.5%  Brier 0.0465 vs 0.0520
It is NOT yet forward-tested against prices; treat it as a new model.

KNOWN BLIND SPOT: it sees this season only. A striker having a slow year (Igor Thiago, 7 SOT
in 1,084 minutes) reads lower than a market that remembers his previous seasons.
"""
import csv, glob, json, math, os, re, unicodedata
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CACHE = os.path.join(HERE, ".cache")
OUT = os.path.join(ROOT, "outputs")
K_TEAM, K_MIN = 6.0, 450.0
SUB_P, SUB_MIN = 0.4, 20.0
POS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z ]", " ", s.replace("-", " "))).strip()


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def poisson_ge(k, lam):
    if lam <= 0:
        return 0.0 if k > 0 else 1.0
    return max(0.0, 1.0 - sum(math.exp(-lam) * lam ** i / math.factorial(i) for i in range(k)))


def _canon_espn(name):
    import team_stats
    return team_stats.canon(name)


def _canon_fpl(name):
    import prem_scorer
    return prem_scorer.canon_team(name)


def player_matches(cache=CACHE):
    """One row per player per finished match, from the cached ESPN summaries."""
    rows = []
    for f in sorted(glob.glob(os.path.join(cache, "espn_sum_*.json"))):
        try:
            d = json.load(open(f))
        except (OSError, ValueError):
            continue
        rs = d.get("rosters") or []
        if len(rs) != 2:
            continue
        eid = os.path.basename(f)[len("espn_sum_"):-len(".json")]
        teams = [_canon_espn(r["team"]["displayName"]) for r in rs]
        for i, r in enumerate(rs):
            for p in r.get("roster") or []:
                st = {s.get("name"): s.get("value") for s in p.get("stats") or []}
                if not _f(st.get("appearances")):
                    continue
                a = p.get("athlete") or {}
                rows.append({"event": eid, "team": teams[i], "opp": teams[1 - i],
                             "home": r.get("homeAway") == "home", "aid": str(a.get("id")),
                             "name": a.get("displayName") or "", "sot": _f(st.get("shotsOnTarget")),
                             "shots": _f(st.get("totalShots"))})
    return rows


def link_fpl(pm, elements, fpl_teams):
    """ESPN athlete id -> FPL element id, by club and name. A tie is left unlinked rather
    than guessed. Measured: 99.2% of linked players agree on season goals across the feeds."""
    by_team = defaultdict(list)
    for e in elements:
        by_team[_canon_fpl(fpl_teams.get(e["team"], ""))].append(e)
    seen, out = {}, {}
    for r in pm:
        seen.setdefault(r["aid"], (r["name"], r["team"]))
    for aid, (name, team) in seen.items():
        nm = norm(name); toks = set(nm.split())
        best, score = [], 1
        for e in by_team.get(team, []):
            full = norm(f"{e['first_name']} {e['second_name']}"); web = norm(e["web_name"]); s = 0
            if nm == full: s = 5
            elif web and (web in nm or nm.endswith(web.split()[-1])): s = 3
            elif toks & set(norm(e["second_name"]).split()): s = 2
            if toks & set(norm(e["first_name"]).split()): s += 1
            if s > score: best, score = [e["id"]], s
            elif s == score and s > 1: best.append(e["id"])
        if len(best) == 1:
            out[aid] = best[0]
    return out


def team_factors(team_match_csv):
    rows = list(csv.DictReader(open(team_match_csv)))
    vals = [_f(r["shots_on_target"]) for r in rows]
    lg = sum(vals) / len(vals)
    home = [_f(r["shots_on_target"]) for r in rows if r["venue"] == "H"]
    away = [_f(r["shots_on_target"]) for r in rows if r["venue"] == "A"]
    fac = {"home": (sum(home) / len(home)) / lg, "away": (sum(away) / len(away)) / lg}
    against = defaultdict(list)
    for r in rows:
        against[r["opponent"]].append(_f(r["shots_on_target"]))
    conc = {t: ((sum(v) + lg * K_TEAM) / (len(v) + K_TEAM)) / lg for t, v in against.items()}
    gw_of = {r["fixture"]: int(_f(r["gw"])) for r in rows}
    return conc, fac, gw_of


def build(active_rows, fixtures, cache=CACHE, out=OUT):
    """{(team, norm(name)): {...}} for every active-week player with a rate and a fixture.

    `fixtures` = [(home, away), ...] for the active matchweek, repo spellings.
    `active_rows` = the desk's player rows (id, team, pos, p_start, xmin)."""
    boot = json.load(open(os.path.join(cache, "fpl_bootstrap.json")))
    fpl_teams = {t["id"]: t["name"] for t in boot["teams"]}
    pos_of = {e["id"]: POS.get(e["element_type"], "MID") for e in boot["elements"]}
    pm = player_matches(cache)
    if not pm:
        return {}
    a2f = link_fpl(pm, boot["elements"], fpl_teams)
    conc, fac, gw_of = team_factors(os.path.join(out, "team_match_2026_27.csv"))
    mins = {}
    for r in csv.DictReader(open(os.path.join(out, "fpl_player_gameweek_2026_27.csv"))):
        k = (int(r["id"]), int(_f(r["gw"])))
        mins[k] = mins.get(k, 0.0) + _f(r["minutes"])
    per = defaultdict(lambda: {"mins": 0.0, "sot_adj": 0.0, "name": "", "team": "", "aid": ""})
    for r in pm:
        fid = a2f.get(r["aid"]); gw = gw_of.get(r["event"])
        if fid is None or gw is None:
            continue
        m = mins.get((fid, gw), 0.0)
        if m <= 0:
            continue
        p = per[fid]
        p["mins"] += m
        p["sot_adj"] += r["sot"] / conc.get(r["opp"], 1.0)
        p["name"], p["team"], p["aid"] = r["name"], r["team"], r["aid"]
    pos_tot = defaultdict(lambda: [0.0, 0.0])
    for fid, p in per.items():
        t = pos_tot[pos_of.get(fid, "MID")]; t[0] += p["sot_adj"]; t[1] += p["mins"]
    prior = {k: (v[0] / v[1] * 90 if v[1] else 0.0) for k, v in pos_tot.items()}
    opp_of = {}
    for h, a in fixtures:
        opp_of[h] = (a, "home"); opp_of[a] = (h, "away")
    out_ = {}
    for r in active_rows or []:
        fid = int(_f(r.get("id"), -1))
        if fid not in per or per[fid]["team"] not in opp_of:
            continue
        p = per[fid]; pos = pos_of.get(fid, "MID")
        if pos == "GK":
            continue
        rate = (p["sot_adj"] + prior.get(pos, 0.0) * K_MIN / 90) / (p["mins"] + K_MIN) * 90
        opp, ven = opp_of[p["team"]]
        mult = conc.get(opp, 1.0) * fac[ven]
        ps = min(max(_f(r.get("p_start")), 0.0), 1.0); xm = _f(r.get("xmin"))
        w_s, w_b = ps, (1 - ps) * SUB_P
        if w_s + w_b <= 0:
            continue
        smin = min(max((xm - (1 - ps) * SUB_P * SUB_MIN) / ps, 45.0), 90.0) if ps > 0 else 0.0
        probs = {}
        for k in (1, 2, 3, 4):
            ps_k = poisson_ge(k, rate * smin / 90 * mult)
            pb_k = poisson_ge(k, rate * SUB_MIN / 90 * mult)
            probs[k] = (w_s * ps_k + w_b * pb_k) / (w_s + w_b)
        out_[(p["team"], norm(p["name"]))] = {
            "name": p["name"], "team": p["team"], "fpl": fid, "pos": pos, "p": probs,
            "rate90": round(rate, 3), "sample_min": round(p["mins"]), "p_start": round(ps, 3),
            "xmin": round(xm, 1), "opp": opp}
    return out_
