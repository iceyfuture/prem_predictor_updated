"""
Live feeds for the Floodlit terminal — ESPN (fixtures + market odds) and FPL (team news).

Both are public, key-less endpoints. Every field read here was verified against a live
response before being used (see verify_feeds() at the bottom — run it any time the shapes
look suspect; it prints exactly what it found rather than guessing).

ESPN  https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/scoreboard?dates=YYYYMMDD-YYYYMMDD
      -> real 2026/27 fixtures, kickoff, venue, status, live/final scores,
         team abbreviation + club colours, and DraftKings moneyline / totals.
FPL   https://fantasy.premierleague.com/api/bootstrap-static/
      -> player status, injury news, chance-of-playing, price, form, expected points.

SEASON GUARD: the FPL API rolls over to a new season late. fpl_feed() reports which season
it is actually serving so the UI can label stale news instead of showing it as current.
"""
import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, ".cache")
os.makedirs(CACHE, exist_ok=True)

# Books open roughly a week out; asking for days beyond this buys nothing but requests.
ODDS_HORIZON_DAYS = 14

ESPN = ("https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/"
        "scoreboard?dates={}&limit=500")
FPL = "https://fantasy.premierleague.com/api/bootstrap-static/"
# ESPN's scoreboard API 403s any browser-like User-Agent. Measured against the live endpoint:
#     curl/8.7.1            -> 200
#     Python-urllib/3.12    -> 200
#     Mozilla/5.0           -> 403
#     Mozilla/5.0 (full Chrome UA, with Referer) -> 403
#     prem-predictor/1.0    -> 403
# So it wants a default library agent, not a spoofed browser - the opposite of the usual rule.
# The old "Mozilla/5.0" was refused; it only appeared to work locally because every response
# was being served from the 180-minute disk cache. On the GitHub runner, with no cache, all
# seven date ranges came back 403 and the build proceeded with 0 fixtures.
# Sending no User-Agent lets urllib use its own default, which ESPN accepts.
# Verified with no User-Agent: FPL bootstrap OK, FPL entry OK, ESPN scoreboard OK, Kalshi OK.
UA = {}

FINISHED = {"STATUS_FULL_TIME", "STATUS_FINAL", "STATUS_FINAL_PEN", "STATUS_FINAL_AET"}
LIVE = {"STATUS_IN_PROGRESS", "STATUS_HALFTIME", "STATUS_FIRST_HALF", "STATUS_SECOND_HALF"}

# ESPN display name -> the team names used across this repo (football-data style)
ESPN_TEAMS = {
    "Arsenal": "Arsenal", "Aston Villa": "Aston Villa", "AFC Bournemouth": "Bournemouth",
    "Bournemouth": "Bournemouth", "Brentford": "Brentford",
    "Brighton & Hove Albion": "Brighton", "Chelsea": "Chelsea",
    "Coventry City": "Coventry", "Crystal Palace": "Crystal Palace", "Everton": "Everton",
    "Fulham": "Fulham", "Hull City": "Hull", "Ipswich Town": "Ipswich",
    "Leeds United": "Leeds", "Liverpool": "Liverpool", "Manchester City": "Man City",
    "Manchester United": "Man United", "Newcastle United": "Newcastle",
    "Nottingham Forest": "Nott'm Forest", "Sunderland": "Sunderland",
    "Tottenham Hotspur": "Tottenham",
}
# FPL short/long names -> same canonical set
FPL_TEAMS = {
    "Arsenal": "Arsenal", "Aston Villa": "Aston Villa", "Bournemouth": "Bournemouth",
    "Brentford": "Brentford", "Brighton": "Brighton", "Burnley": "Burnley",
    "Chelsea": "Chelsea", "Coventry": "Coventry", "Crystal Palace": "Crystal Palace",
    "Everton": "Everton", "Fulham": "Fulham", "Hull": "Hull", "Ipswich": "Ipswich",
    "Leeds": "Leeds", "Liverpool": "Liverpool", "Man City": "Man City",
    # FPL uses the full club name for the promoted sides - without these the alias lookup
    # falls through and "Coventry City" / "Hull City" / "Ipswich Town" leak in as separate teams
    "Coventry City": "Coventry", "Hull City": "Hull", "Ipswich Town": "Ipswich",
    "Man Utd": "Man United", "Newcastle": "Newcastle", "Nott'm Forest": "Nott'm Forest",
    "Spurs": "Tottenham", "Sunderland": "Sunderland", "West Ham": "West Ham",
    "Wolves": "Wolves",
}


def _get(url, cache_key, max_age_min=180):
    """Fetch with a short-lived disk cache so repeated builds don't hammer the feed."""
    p = os.path.join(CACHE, cache_key)
    if os.path.exists(p):
        age = (datetime.now() - datetime.fromtimestamp(os.path.getmtime(p))).total_seconds() / 60
        if age < max_age_min:
            return json.load(open(p))
    data = json.load(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=45))
    json.dump(data, open(p, "w"))
    return data


# --------------------------------------------------------------------- odds
def american_to_decimal(v):
    try:
        v = float(str(v).replace("+", ""))
    except (TypeError, ValueError):
        return None
    if v == 0:
        return None
    return round(1 + (100 / abs(v) if v < 0 else v / 100), 3)


def parse_odds(comp):
    """DraftKings moneyline -> decimal odds + vig-free implied probabilities."""
    odds = [o for o in (comp.get("odds") or []) if isinstance(o, dict)]
    if not odds:
        return None
    o = odds[0]
    ml = o.get("moneyline") or {}
    def side(k):
        d = (ml.get(k) or {})
        node = d.get("close") or d.get("open") or {}
        return american_to_decimal(node.get("odds"))
    h, dr, a = side("home"), side("draw"), side("away")
    if not (h and dr and a):
        return None
    inv = [1 / h, 1 / dr, 1 / a]
    s = sum(inv)
    tot = o.get("total") or {}
    return {
        "provider": (o.get("provider") or {}).get("displayName", "book"),
        "dec": {"h": h, "d": dr, "a": a},
        "imp": {"h": round(inv[0] / s, 4), "d": round(inv[1] / s, 4), "a": round(inv[2] / s, 4)},
        "overround": round((s - 1) * 100, 1),
        "ou_line": o.get("overUnder"),
    }


# --------------------------------------------------------------------- ESPN
def _espn_days(start="20260801", end="20270601", days=None, step=1):
    """The YYYYMMDD strings to ask ESPN for.

    RULE 39: ESPN's scoreboard stopped accepting DATE RANGES. Measured against the live
    endpoint on 2026-09-22:

        ?dates=20260801-20260915  -> 400 {"code":400,"message":"Failed to get events endpoint."}
        ?dates=20261010-20261017  -> 400   (a 7-day range fails too - not a length cap)
        ?dates=20261010           -> 200   77 KB, 6 events, all 6 carrying DraftKings odds
        (no dates param)          -> 200

    So the range SYNTAX is what broke, not our parameters, not the odds, and not the parser -
    parse_odds() still reads today's payload correctly and returns ~6.5-7% overround. That is
    why every fixture has been unpriced since: the fixtures come from FotMob regardless, and
    only the odds overlay depended on this call.

    `days` lets the caller name the exact matchdays it needs, which is what the odds overlay
    does - a whole season fetched one day at a time would be ~300 requests for the ~40 days
    that actually have a fixture on them.
    """
    if days is not None:
        return sorted({d for d in days if d})
    s = datetime.strptime(start, "%Y%m%d")
    e = datetime.strptime(end, "%Y%m%d")
    out, cur = [], s
    while cur <= e:
        out.append(cur.strftime("%Y%m%d"))
        cur += timedelta(days=step)
    return out


def _espn_events_raw(start="20260801", end="20270601", chunk_days=45, days=None,
                     max_age_min=180):
    """All PL events for the given days. One request per day - ESPN rejects ranges now."""
    seen, out = set(), []
    failed = 0
    for day in _espn_days(start, end, days):
        try:
            data = _get(ESPN.format(day), f"espn_{day}.json", max_age_min)
        except Exception as ex:
            failed += 1
            if failed <= 3:                     # one line per broken day, not three hundred
                print(f"  ! ESPN {day}: {ex}")
            continue
        for ev in data.get("events", []):
            if ev["id"] in seen:
                continue
            seen.add(ev["id"])
            comps = ev.get("competitions") or []
            if not comps:
                continue
            c = comps[0]
            try:
                # KeyError matters as much as StopIteration here: a malformed event with no
                # `competitors` used to raise out of the whole loop and lose every remaining
                # fixture for that day. One bad record should cost one record.
                h = next(x for x in c["competitors"] if x.get("homeAway") == "home")
                a = next(x for x in c["competitors"] if x.get("homeAway") == "away")
            except (StopIteration, KeyError, TypeError):
                continue
            hn = ESPN_TEAMS.get(h["team"]["displayName"])
            an = ESPN_TEAMS.get(a["team"]["displayName"])
            if not hn or not an:            # not a PL club we know -> report, don't guess
                print(f"  ! unmapped ESPN team: {h['team']['displayName']} / {a['team']['displayName']}")
                continue
            st = ev["status"]["type"]["name"]
            out.append({
                "id": ev["id"], "utc": ev["date"], "home": hn, "away": an,
                "home_abbr": h["team"].get("abbreviation", hn[:3].upper()),
                "away_abbr": a["team"].get("abbreviation", an[:3].upper()),
                "home_color": "#" + (h["team"].get("color") or "5B7A72"),
                "away_color": "#" + (a["team"].get("color") or "5B7A72"),
                "venue": (c.get("venue") or {}).get("fullName", ""),
                "status": st,
                "finished": st in FINISHED, "live": st in LIVE,
                "hs": int(h["score"]) if str(h.get("score", "")).isdigit() else None,
                "as": int(a["score"]) if str(a.get("score", "")).isdigit() else None,
                "odds": parse_odds(c),
            })
    out.sort(key=lambda x: x["utc"])
    return out


def to_matchweeks(events):
    """Reconstruct matchweeks: ESPN has no round number, so group in date order,
    starting a new week when a club would appear twice or the week reaches 10 games."""
    weeks, cur, used = [], [], set()
    for ev in events:
        if len(cur) >= 10 or ev["home"] in used or ev["away"] in used:
            weeks.append(cur); cur, used = [], set()
        cur.append(ev); used |= {ev["home"], ev["away"]}
    if cur:
        weeks.append(cur)
    return [{"gw": i, "fixtures": w} for i, w in enumerate(weeks, 1)]


# ---------------------------------------------------------------------- FPL
def fpl_feed():
    """Team news / injuries / prices. Includes a guard reporting which season FPL serves."""
    b = _get(FPL, "fpl_bootstrap.json", max_age_min=120)
    teams = {t["id"]: FPL_TEAMS.get(t["name"], t["name"]) for t in b.get("teams", [])}
    events = b.get("events", [])
    first = (events[0].get("deadline_time") or "")[:4] if events else ""
    cur = next((e for e in events if e.get("is_current")), None)
    nxt = next((e for e in events if e.get("is_next")), None)
    season = f"{first}/{str(int(first)+1)[-2:]}" if first.isdigit() else "unknown"

    news = []
    for p in b.get("elements", []):
        status, chance = p.get("status", "a"), p.get("chance_of_playing_next_round")
        if status != "a" or (p.get("news") or ""):
            flag = {"i": "out", "s": "out", "u": "out", "d": "doubt"}.get(status, "back")
            link = (p.get("scout_news_link") or "").strip()
            news.append({
                "id": p.get("id"), "who": p.get("web_name", ""), "team": teams.get(p.get("team"), ""),
                "what": (p.get("news") or "").strip() or _status_text(status, chance),
                "flag": flag, "chance": chance,
                "added": (p.get("news_added") or "")[:16].replace("T", " "),
                "url": link if link.startswith("http") else "",
                "_s": (p.get("news_added") or ""),
            })
    # newest first — a live wire, not grouped by severity
    news.sort(key=lambda x: x["_s"], reverse=True)
    for n in news:
        n.pop("_s")
    picks = []

    def ep(p):
        try:
            return float(p.get("ep_next") or 0)
        except (TypeError, ValueError):
            return 0.0
    POS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
    for p in sorted([e for e in b.get("elements", []) if e.get("status") == "a"],
                    key=ep, reverse=True)[:8]:
        picks.append({"pos": POS.get(p.get("element_type"), "?"), "nm": p.get("web_name", ""),
                      "team": teams.get(p.get("team"), ""),
                      "price": f"{p.get('now_cost',0)/10:.1f}", "xpts": f"{ep(p):.1f}",
                      "form": p.get("form", "0")})
    return {
        "season": season,
        "current_gw": (cur or nxt or {}).get("name", ""),
        "deadline": (nxt or {}).get("deadline_time", ""),
        "teams": sorted(set(teams.values())),
        "news": news, "picks": picks,
    }


def fpl_event_live(gw):
    """Actual FPL points scored by every player in a finished gameweek (for the forward-test).
    Returns {element_id: total_points}. Empty until the gameweek is played."""
    try:
        data = _get(f"https://fantasy.premierleague.com/api/event/{gw}/live/",
                    f"fpl_live_gw{gw}.json", max_age_min=180)
    except Exception:
        return {}
    out = {}
    for e in data.get("elements", []):
        out[e.get("id")] = (e.get("stats") or {}).get("total_points", 0)
    return out


def _status_text(status, chance):
    label = {"i": "injured", "d": "doubtful", "s": "suspended", "u": "unavailable"}.get(status, "")
    if chance not in (None, 100):
        return f"{label} - {chance}% chance".strip(" -")
    return label or "flagged"


# ------------------------------------------------------------------ verify
def verify_feeds():
    print("== ESPN ==")
    evs = espn_events()
    wks = to_matchweeks(evs)
    withodds = sum(1 for e in evs if e["odds"])
    print(f"  {len(evs)} fixtures, {len(wks)} matchweeks, {withodds} with moneyline odds")
    print(f"  first: {evs[0]['utc'][:16]} {evs[0]['home']} v {evs[0]['away']} @ {evs[0]['venue']}")
    print(f"  last : {evs[-1]['utc'][:16]} {evs[-1]['home']} v {evs[-1]['away']}")
    sizes = {}
    for w in wks:
        sizes[len(w["fixtures"])] = sizes.get(len(w["fixtures"]), 0) + 1
    print(f"  matchweek sizes: {sizes}")
    print("== FPL ==")
    f = fpl_feed()
    print(f"  serving season {f['season']} | {f['current_gw']} | {len(f['news'])} news rows")
    print(f"  teams: {len(f['teams'])}")
    for n in f["news"][:3]:
        print(f"    [{n['flag']}] {n['who']} ({n['team']}): {n['what'][:60]}")


if __name__ == "__main__":
    verify_feeds()


def espn_ids_for(events):
    """{event id -> ESPN event id} for every FINISHED event, whichever feed supplied it.

    RULE 53. When fixtures moved to FotMob (RULE 25) every fixture's `id` became a FotMob
    match id. Three callers kept handing that id to ESPN's summary endpoint, which has never
    heard of it and returns an empty box score:

        espn_match_stats('5795363')    -> nothing          (FotMob id)
        espn_match_stats('401879301')  -> 28 stats         (ESPN id, the same match)

    So since mid-GW4 the corners model has folded in "+0 from this season", every team-corners
    prop has been locked and never graded, and team_match_2026_27.csv has carried 19 empty
    columns. The odds overlay hit the same wall and was fixed by matching on date and teams;
    these three callers never were.

    Matched on the ORDERED (home, away) pair, which is unique within a season - each fixture
    is played once at each ground - so a rescheduled game still matches even if its date
    moved. Each finished fixture's own date is fetched first, then the day either side for
    anything still unmatched. Past days are cached for good: an ESPN event id is assigned when
    the fixture is scheduled and does not change.

    If the fixtures came from ESPN after all (the fallback), this maps each id to itself.
    """
    fin = [e for e in events if e.get("finished") and e.get("utc")]
    if not fin:
        return {}
    today = datetime.now(timezone.utc).strftime("%Y%m%d")

    def _fetch(days):
        past = sorted(d for d in days if d < today)
        now = sorted(d for d in days if d >= today)
        raw = []
        if past:
            raw += _espn_events_raw(days=past, max_age_min=10 ** 6)
        if now:
            raw += _espn_events_raw(days=now)
        return {(r["home"], r["away"]): r["id"] for r in raw}

    def _day(e, shift=0):
        d = datetime.fromisoformat(str(e["utc"]).replace("Z", "+00:00")) + timedelta(days=shift)
        return d.strftime("%Y%m%d")

    try:
        by_pair = _fetch({_day(e) for e in fin})
    except Exception as ex:
        print(f"  ! ESPN ids unavailable ({ex}) - box scores and corners stay empty")
        return {}
    out = {e["id"]: by_pair[(e["home"], e["away"])] for e in fin
           if (e["home"], e["away"]) in by_pair}
    miss = [e for e in fin if e["id"] not in out]
    if miss:
        try:
            more = _fetch({_day(e, k) for e in miss for k in (-1, 1)})
        except Exception:
            more = {}
        for e in miss:
            if (e["home"], e["away"]) in more:
                out[e["id"]] = more[(e["home"], e["away"])]
    left = len(fin) - len(out)
    print(f"  ESPN ids: {len(out)} of {len(fin)} finished fixtures"
          + (f" ({left} unmatched - their box scores stay empty)" if left else ""))
    return out


def espn_match_stats(event_id, max_age_min=100000):
    """Full team stat line for ONE finished match (corners, shots, possession, passing,
    tackles, cards...). Cached forever once the game is over, so the season costs one call
    per match, not one per build.

    Takes an ESPN event id. Pass a FotMob id and ESPN returns an empty box score, which is
    then cached for ~69 days -- use espn_ids_for() to translate first (RULE 53)."""
    if not event_id:
        return None
    try:
        d = _get_url(f"https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/summary?event={event_id}",
                     f"espn_sum_{event_id}.json", max_age_min)
    except Exception:
        return None
    out = []
    for t in (d.get("boxscore") or {}).get("teams", []):
        st = {s.get("name"): s.get("displayValue") for s in t.get("statistics", [])}
        out.append({"team": t.get("team", {}).get("displayName", ""), "stats": st})
    return out if len(out) == 2 else None


def _get_url(url, cache_key, max_age_min):
    p = os.path.join(CACHE, cache_key)
    if os.path.exists(p) and os.path.getsize(p) > 0:
        age = (datetime.now() - datetime.fromtimestamp(os.path.getmtime(p))).total_seconds() / 60
        if age < max_age_min:
            return json.load(open(p))
    data = json.load(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=45))
    json.dump(data, open(p, "w"))
    return data


def espn_events(*a, **kw):
    """Fixtures for the season. FOTMOB FIRST, ESPN as the fallback.

    ESPN 403s browser User-Agents and refused every request from the GitHub Actions runner on
    the first CI run, leaving the build with 0 fixtures - which then had refresh_clubs conclude
    that 164 players had changed club. FotMob answered normally from that same runner.

    The two were cross-checked on this season's 37 finished matches: identical scores on all
    37, and identical `utc` formatting, so this is a like-for-like swap rather than a
    downgrade. FotMob also carries `round` directly instead of having matchweeks inferred.

    Either source can fail, so try both before giving up; the caller's empty-feed guard
    handles the case where neither answers.
    """
    try:
        import fotmob
        ev = fotmob.events()
        if ev:
            return _overlay_odds(ev, *a, **kw)
        print("  ! FotMob returned 0 fixtures - falling back to ESPN")
    except Exception as e:
        print(f"  ! FotMob fixtures unavailable ({e}) - falling back to ESPN")
    return _espn_events_raw(*a, **kw)


def _overlay_odds(ev, *a, **kw):
    """Put ESPN's bookmaker odds back onto FotMob fixtures.

    FotMob carries no closing line - fotmob.events() sets odds=None on every fixture - so
    making it the fixture source silently zeroed the market side of the desk: the banner went
    from "20 of 380 priced" to "0 of 380", every edge disappeared, and record_ledger had no
    line to store against a prediction. Nothing was deleted; the odds simply stopped being
    fetched. Fixtures still come from FotMob because that is what survives CI, and only the
    odds are borrowed from ESPN.

    Keyed on (date, home, away), which matched all 380 fixtures and all 12 priced ones when
    measured - the two feeds agree on naming, so no alias table is needed. ESPN failing is the
    normal case this module exists to tolerate, so a failure here leaves the fixtures intact
    and unpriced rather than taking the build down.
    """
    # Ask ONLY for the days that have an unplayed fixture within the window a book actually
    # prices. A season fetched day-by-day would be ~300 requests for ~40 useful ones, and a
    # finished match's closing line is already locked in the ledger - refetching it is waste.
    horizon = datetime.now(timezone.utc) + timedelta(days=ODDS_HORIZON_DAYS)
    want = set()
    for e in ev:
        if e.get("finished") or e.get("live"):
            continue
        t = e.get("utc")
        if not t:
            continue
        try:
            when = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
        except ValueError:
            continue
        if datetime.now(timezone.utc) <= when <= horizon:
            want.add(when.strftime("%Y%m%d"))
    if not want:
        print(f"  odds: no unplayed fixture inside {ODDS_HORIZON_DAYS} days - nothing to price")
        return ev
    try:
        espn = _espn_events_raw(days=sorted(want))
    except Exception as e:
        print(f"  ! ESPN odds unavailable ({e}) - fixtures stay unpriced")
        return ev
    by_key = {(e.get("utc", "")[:10], e.get("home"), e.get("away")): e.get("odds")
              for e in espn if e.get("odds")}
    if not by_key:
        print("  ! ESPN returned no odds - fixtures stay unpriced")
        return ev
    hit = 0
    for e in ev:
        o = by_key.get((e.get("utc", "")[:10], e.get("home"), e.get("away")))
        if o and not e.get("odds"):
            e["odds"] = o
            hit += 1
    print(f"  odds: {hit} of {len(ev)} fixtures priced from ESPN")
    return ev
