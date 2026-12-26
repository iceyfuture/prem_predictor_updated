"""
sharpapi.py — FanDuel prices for the active matchweek, pulled on the bot's own schedule.

WHY IT EXISTS
The desk compares itself with Kalshi and with DraftKings' 1X2 line from ESPN. The user bets at
FanDuel, whose props (shots on target, team corners, goalscorers) Kalshi does not list at all.
SharpAPI (https://docs.sharpapi.io) carries FanDuel and DraftKings on its free tier.

THE KEY NEVER TOUCHES THE REPO
It is read from the environment variable SHARPAPI_KEY and nowhere else - a GitHub Actions
secret on the bot, an `export` in your own shell on the laptop. With no key the module returns
status "no_key" without opening a socket, and the dashboard says so instead of failing.

STAYING INSIDE THE FREE TIER
  12 requests / minute, 60 s delayed data, FanDuel + DraftKings only.
  * one refresh = 1 events call + ~10 odds pages, spaced MIN_GAP_S apart (~11/min)
  * a refresh is skipped while the cached pull is younger than REFRESH_MIN (6 h), so the bot's
    nine Saturday runs cost at most four pulls
  * a 429 is honoured once (Retry-After, capped at 65 s); a second one ends the pull with
    whatever was already fetched, marked partial
  * MAX_REQUESTS caps any single refresh, whatever the pagination says
"""
import json, os, re, time, unicodedata, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, ".cache")
BASE = "https://api.sharpapi.io/api/v1"
KEY_ENV = "SHARPAPI_KEY"
BOOK = "fanduel"
MARKETS = ("moneyline", "total_goals", "both_teams_to_score", "team_total_corners",
           "anytime_goal_scorer", "player_shots_on_target")
MIN_GAP_S = 5.5
MAX_REQUESTS = 24
REFRESH_MIN = 360
KEEP = ("event_id", "market_type", "selection", "selection_type", "player_name", "line",
        "odds_american", "odds_decimal", "price_updated_at", "is_main_line")

# SharpAPI's club names -> the football-data spellings the rest of the repo uses
ALIASES = {"leeds united": "Leeds", "tottenham hotspur": "Tottenham", "tottenham": "Tottenham",
           "ipswich town": "Ipswich", "ipswich": "Ipswich", "hull city": "Hull", "hull": "Hull",
           "coventry city": "Coventry", "coventry": "Coventry", "nottingham forest": "Nott'm Forest",
           "nottm forest": "Nott'm Forest", "manchester united": "Man United",
           "manchester city": "Man City", "newcastle united": "Newcastle", "newcastle": "Newcastle",
           "brighton & hove albion": "Brighton", "brighton and hove albion": "Brighton",
           "afc bournemouth": "Bournemouth", "wolverhampton wanderers": "Wolves",
           "west ham united": "West Ham", "sheffield united": "Sheffield United"}


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9& ]", " ", s)).strip()


def canon_team(name, known=()):
    """SharpAPI club name -> repo spelling. `known` (the desk's own names) is tried first."""
    n = norm(name)
    for k in known:
        if norm(k) == n:
            return k
    return ALIASES.get(n, name)


class _Client:
    def __init__(self, key, opener=None, sleep=time.sleep, clock=time.monotonic):
        self.key, self.n, self.last = key, 0, None
        self.opener = opener or urllib.request.urlopen
        self.sleep, self.clock = sleep, clock
        self.partial = False

    def get(self, path, params):
        if self.n >= MAX_REQUESTS:
            self.partial = True
            return None
        for attempt in (1, 2):
            if self.last is not None:
                wait = MIN_GAP_S - (self.clock() - self.last)
                if wait > 0:
                    self.sleep(wait)
            url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
            req = urllib.request.Request(url, headers={"X-API-Key": self.key,
                                                       "Accept": "application/json"})
            self.n += 1
            self.last = self.clock()
            try:
                with self.opener(req, timeout=40) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt == 1:
                    ra = e.headers.get("Retry-After") if e.headers else None
                    self.sleep(min(float(ra) if ra else 60.0, 65.0))
                    continue
                raise
        return None

    def paged(self, path, params, cap_pages=12):
        out, cursor = [], None
        for _ in range(cap_pages):
            p = dict(params, **({"cursor": cursor} if cursor else {}))
            d = self.get(path, p)
            if d is None:
                break
            out += d.get("data") or []
            pg = d.get("pagination") or {}
            cursor = pg.get("next_cursor")
            if not pg.get("has_more") or not cursor:
                break
        else:
            self.partial = True
        return out


def _cache_path():
    return os.path.join(CACHE, "sharpapi_fanduel.json")


def _age_min(stamp, now):
    try:
        t = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return (now - t).total_seconds() / 60.0


def fetch(fixtures, now=None, key=None, max_age_min=REFRESH_MIN, opener=None, sleep=time.sleep,
          clock=time.monotonic, cache_path=None):
    """FanDuel rows for `fixtures` = [(home, away, kickoff_utc_iso), ...] in repo spellings.

    Returns {"status", "fetched_at", "events": {(home, away): event_id}, "rows": [...],
    "requests", "partial", "note"}. status is "ok", "cached", "no_key", "no_events" or "error".
    Never raises: the dashboard must build without this.
    """
    now = now or datetime.now(timezone.utc)
    key = key if key is not None else os.environ.get(KEY_ENV, "").strip()
    path = cache_path or _cache_path()
    want = sorted(f"{h}|{a}" for h, a, _ in fixtures)
    cached = None
    if os.path.exists(path):
        try:
            cached = json.load(open(path))
        except (OSError, ValueError):
            cached = None
    if cached and cached.get("fixtures") == want:
        age = _age_min(cached.get("fetched_at", ""), now)
        if age is not None and age < max_age_min:
            return dict(_unpack(cached), status="cached", age_min=round(age))
    if not key:
        base = _unpack(cached) if cached and cached.get("fixtures") == want else _empty()
        return dict(base, status="no_key",
                    note=f"set {KEY_ENV} (a GitHub Actions secret on the bot) to pull FanDuel")
    if not fixtures:
        return dict(_empty(), status="no_events", note="no upcoming fixtures this matchweek")
    c = _Client(key, opener=opener, sleep=sleep, clock=clock)
    try:
        evs = c.paged("/events", {"league": "epl", "date_range": "week", "limit": 100}, cap_pages=3)
        known = {t for h, a, _ in fixtures for t in (h, a)}
        events = {}
        for e in evs:
            h, a = canon_team(e.get("home_team"), known), canon_team(e.get("away_team"), known)
            if f"{h}|{a}" in want:
                events[f"{h}|{a}"] = e.get("id")
        if not events:
            return dict(_empty(), status="no_events", requests=c.n,
                        note="SharpAPI listed none of this matchweek's fixtures")
        rows = c.paged("/odds", {"event_id": ",".join(events.values()), "sportsbook": BOOK,
                                 "market": ",".join(MARKETS), "limit": 200})
    except Exception as e:                    # bad key, network, schema change: report, never raise
        base = _unpack(cached) if cached and cached.get("fixtures") == want else _empty()
        return dict(base, status="error", requests=c.n, note=f"{type(e).__name__}: {e}"[:200])
    slim = [{k: r.get(k) for k in KEEP} for r in rows]
    out = {"fixtures": want, "fetched_at": now.isoformat(timespec="minutes"), "events": events,
           "rows": slim, "requests": c.n, "partial": c.partial}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(out, open(path, "w"))
    except OSError:
        pass
    return dict(_unpack(out), status="ok", age_min=0)


def _empty():
    return {"fetched_at": None, "events": {}, "rows": [], "requests": 0, "partial": False}


def _unpack(c):
    return {"fetched_at": c.get("fetched_at"), "events": dict(c.get("events") or {}),
            "rows": list(c.get("rows") or []), "requests": c.get("requests", 0),
            "partial": bool(c.get("partial"))}
