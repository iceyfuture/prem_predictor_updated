# Model rules (enforced every build)

These are hardcoded into the pipeline so they are always followed. Each rebuild
(`build_dashboard.py`) applies all five.

### 1. Refit team attack/defence after each matchday
`prem_dixon_coles.fit(extra=...)` accepts freshly-finished results, and `build_dashboard`
calls it **every run** (not the cache), folding in any 26/27 games that have finished from
the live ESPN feed (de-duplicated by date+teams). So ratings update as the season unfolds.
*Preseason:* no results yet, so the refit uses full history; the fold activates automatically
once games are played.

### 2. Weight new matches strongly, but not excessively
Recency decay `w = 8^(-age/DECAY_SPAN)` with `DECAY_SPAN = 3` (a game ~3 seasons old counts
~1/8), plus `RIDGE = 8` shrinkage. These weren't guessed — they won the out-of-sample sweep in
`validate.py` (RPS 0.2056 vs 0.2061 for the old settings). Strong recency without overreacting.

### 3. Update from xG where possible, not only final scores
When a folded finished game exposes shot data, `build_dashboard` blends the final score with a
shots-on-target xG proxy (`0.55·goals + 0.45·(0.31·SoT)`) before refitting, so a lucky 1-0 with
few chances doesn't spike a team's rating. Damps luck-driven "form". (Uses final scores when no
shot data is present.)

### 4. Keep early-season promoted-team predictions visibly provisional
Newly-promoted clubs get an **empirically-calibrated** cold-start prior — attack −0.12,
defence −0.32 — derived from 95 promoted sides (1994–2026) who averaged 1.0 pt/game and lost
49% of their first 5. Their cards show a `PROV` flag and **low** confidence, edges on their
games can never be "actionable" or "watch", and their FPL projections are discounted 30%.

### 5. Record predictions before kickoff, then grade them
`record_ledger()` writes every fixture's prediction **and the closing line** to `ledger.csv`
before kickoff (locked on first sighting, never overwritten), then grades each against the
actual result once it finishes. This is the always-on backtest of live predictions vs outcomes
and the market — the running evidence log behind the Backtest page.

---
Changing any of these is a deliberate edit here + in the code it points to — not a side effect.

### 6. Kalshi forward test (added 2026-08-07)
`kalshi.py` pulls the public `KXEPLGAME` series (no key). It is a **comparison layer only** —
it never feeds the model's probabilities or the sportsbook edge calc.

`record_ledger()` now logs three forecasts per fixture and freezes them at kickoff:
- `pred_*`  the model's FIRST locked prediction (made far ahead)
- `close_*` the model's LAST pre-kickoff prediction
- `kal_*`   Kalshi's LAST pre-kickoff mid (its closing price; refreshed each build until the
            game starts, because Kalshi only lists EPL ~a week ahead)
- `line_*`  the sportsbook's last pre-kickoff implied probabilities

On settlement each is scored with Brier + RPS and `closer` records whether the model or Kalshi
was nearer the truth. The running scorecard + settled-market board appear in the dashboard's
**Backtest -> Forward test** section.

### 7. Prop pricing + prop forward test (added 2026-08-07)
`kalshi.price_props(M)` derives BTTS, Over N.5 totals and win-by->N.5 spreads from the **same
Dixon-Coles score matrix** that prices the 1X2 — BTTS = P(both >=1), totals = P(sum > line),
spreads = P(margin > line). No extra model, no extra data.

`kalshi.fetch_props()` reads the public prop series `KXEPLBTTS` / `KXEPLTOTAL` / `KXEPLSPREAD`.
A quote is marked **thin** (and can never produce an entry) when volume < 50 or the bid/ask
spread exceeds 8c — which is every prop quote at the moment, since they open as placeholders.

`record_props_ledger()` locks the model price for **every** market on every fixture and Kalshi's
last pre-kickoff quote where one exists, then settles each from the final score with a binary
Brier. Results appear under **Backtest -> Forward test -> Props**.

Not covered: corners and goalscorer props. Kalshi lists neither for EPL today, and the FPL API
has no corner counts (only who takes them). Corner data does exist in
`~/premier_league_history/results.csv` (9,880 matches back to 2000-01) if a corners model is
ever wanted — it would be a separate Poisson fit, not free from the goals model.


### Fix log — 2026-08-20 (season-eve check)
**Ledger keys made stable.** Keys were `time|home|away`; when TV picks moved October kickoff
times, 25 fixtures got a SECOND ledger row and the orphaned originals could never settle
(ledger 380 -> 405, props 3040 -> 3240). Keys are now `home|away` (an ordered pair occurs
exactly once per PL season) with `kickoff` stored as a mutable column. Existing files were
migrated: duplicates merged, keeping the EARLIEST locked prediction and the newest closing
values. Verified stable across repeated builds.

### Fix log — 2026-08-24 (first graded matchweek)
**Forward-test snapshot now locks once per gameweek.** The FPL squad is regenerated on every
build (by design). The snapshot guard was `if key not in rows`, which ADDED each rebuild's new
picks to the same gameweek — GW1 grew to 26 players with 17 marked as the "XI" across 4 batches.
Now a gameweek is sealed once it has any snapshot. GW1 was reset to its first genuine locked
15 (snapshot 2026-07-29, 11 in XI); backup at /tmp/fpl_forward.bak.csv.

### 8. Corners model (added 2026-08-24) — a DIFFERENT method, on purpose
`prem_corners.py` does NOT reuse the Dixon-Coles architecture. I built it that way first and
it failed validation: team-corner MAE 2.314 vs 2.207 for a plain rolling average, and total
corners came out WORSE than naive. Corner rates track current tactics/personnel, which an
8-year window with a 3-year half-life follows far too slowly. Higher ridge made it worse still
(swept 8/50/200/800/3000), so the MLE was abandoned.

Shipped method: rolling mean of each club's last 30 matches (window swept 8/12/20/30/50/80),
expected corners = (team's corners-for + opponent's corners-against) / 2, Poisson for the
P(>= N) curves Kalshi quotes.

Validated walk-forward, leak-free, on 9,170 matches:
  TEAM  corners  MAE 2.207 vs 2.391 naive (+7.7%), correlation 0.375  -> real signal
  TOTAL corners  MAE 2.838 vs 2.849 naive (+0.4%), correlation 0.123  -> essentially none
Total-corner rows carry `total_weak: True` and are never treated as an edge. This season's
corner counts are folded in each build from ESPN match stats.

### 9. FPL chip advisor (added 2026-08-24)
`fpl_chips.py` values each chip in EXTRA POINTS from the same per-matchweek projections that
build the squad, against a threshold for what the chip is worth in a week that justifies it:
  Bench Boost    = sum(bench projections)              bar 16.0
  Triple Captain = captain's projection (one more x)   bar 9.0
  Wildcard       = optimal XI - squad held, minus the ~1 free transfer you get anyway   bar 18.0
  Free Hit       = same one-week gap, only pays in a blank/double/injury week            bar 18.0
Wildcard and Free Hit need a previous gameweek's locked squad, so they are "unknown" in MW1.

### Fix log — 2026-08-24 (fantasy grading)
Two forward-test bugs found via a user-reported score mismatch (they scored 52, the ledger
said 39): (1) the snapshot was taken during the LOCKED preview window (2026-07-29) instead of
at reveal, so it graded a month-old preview squad; (2) the captain was not doubled. Both fixed:
snapshots now only happen once the team is revealed, a `cap` column is stored, and totals count
the captain 2x on both projection and actual.

### Fix log — 2026-08-25 (leak I introduced, then closed)
Clearing GW1's bad fantasy snapshot let it RE-lock on the 2026-08-24 build, by which point 9 of
GW1's 10 games had finished and Rule 1 had already refit the model on those results. The squad
was therefore picked with hindsight and its 58.0 is not evidence of anything.

Two changes: (1) `forward_test()` now refuses to snapshot a gameweek whose first ball has been
kicked (`before_ko` guard, on top of the existing lock-once and reveal guards); (2) any week
whose snapshot post-dates its first kickoff is flagged `tainted` and the UI labels it
"not valid" with a banner excluding it from claims about model skill.
GW2 (locked 2026-08-26, first kickoff 2026-08-28) is the first clean fantasy forward test.

### 10. Current club comes from FPL, every build (added 2026-08-25)
The 2026/27 squad list was scraped from premierleague.com in July. Transfers kept happening,
so it went stale: 15 players were at the wrong club, including Morgan Rogers still shown at
Aston Villa after moving to Chelsea. That is not cosmetic - the scorer model splits each club's
expected goals by its players' historical goal shares, so a transferred player was still
contributing his share to his OLD club and inflating its scorer probabilities.

`refresh_clubs()` now re-derives current club from the live FPL API on every build and rewrites
it into squad_2026_27_linked.csv, player_rankings_2026_27.csv and top50_players.csv. It is
idempotent: a second run reports zero changes. Transfers self-correct from now on.

Bug found while doing this: FPL names the promoted clubs "Coventry City" / "Hull City" /
"Ipswich Town" but FPL_TEAMS only had the short forms, so the alias lookup fell through and
those leaked in as three EXTRA clubs (23 teams instead of 20), splitting their squads. Added
the full names to feeds.FPL_TEAMS.

### Rule 3 RETIRED — 2026-08-25 (validated harmful)
The xG-proxy blend was never validated when it was added. It has now been swept out-of-sample
over 2018-26, fitting on (1-w)*goals + w*(SoT * league conversion) and always GRADING against
real goals:
    w=0.00 goals only   RPS 0.2092   <- best
    w=0.45 (shipped)    RPS 0.2102
    w=1.00 proxy only   RPS 0.2141
Monotonically worse. SoT x conversion discards shot quality, so it is a noisier training target
than the goals it replaced. The blend is now OFF. Real per-shot xG (FPL publishes it per player
per gameweek from 2026-27) is worth re-testing once a season or two has accumulated.

### Finding — the model adds no incremental information on 1X2 (2026-08-25)
Blending model and closing line out-of-sample over 3,040 priced matches:
    100% model  RPS 0.2092
     50/50      RPS 0.1994
    100% market RPS 0.1953   <- optimal
Monotonic: every step toward the market improves RPS, log loss and accuracy. There is no
weight at which the model improves on the closing line, so for match outcomes it carries no
signal the market has not already priced. Consequences: do not trade 1X2 against a sharp book;
the model's value has to come from markets the book prices loosely (thin props) or from
domains with NO market at all (FPL team selection, which is where it demonstrably helps).

> **Annotated 2026-09-22 (Rule 46).** Those 3,040 matches were priced by a benchmark that
> silently switched provider mid-2025/26 — 2,870 Pinnacle rows and 170 average-closing rows
> pooled as one "market". Re-cut to a single provider (`avg_closing`, 2,660 matched fixtures,
> 7 seasons) the finding is unchanged and now has an interval on it: paired RPS
> +0.01488, 95% CI [+0.01061, +0.01915] clustered by season. The market is still ahead, by
> more than the mixed-provider figure suggested. The conclusion stands; the evidence for it
> is now clean.

### Rule 4 REPAIRED — 2026-08-25 (evidence shrinkage for thin-data clubs, "K")

**The bug.** Rule 4 only ever applied to clubs *missing* from the fitted model. Rule 1 refits
after every matchday, so a promoted club stopped being missing the moment it played once —
and from then on carried a full-strength rating fit on a single game, with every Rule 4
guardrail silently switched off.

Live example that exposed it: Hull have **0** matches in the 8-year window. They beat Man
United 2-0 in MW1 and came out rated **4th in the league with its best defence** (defense
+0.673 vs Arsenal +0.504), `provisional: False`, and an unguarded 76%-EV "edge" on their
own MW2 fixture. Coventry, on one loss to Arsenal, sat 19th. All three markets had that game
at Coventry 51.8 / draw 26.8 / Hull 21.4; the model had Hull the favourite.

**The fix.** `apply_cold_start()` now shrinks toward the COLD_* prior by how much evidence a
club actually has, instead of discarding the prior on first contact:

    w = n_eff / (n_eff + COLD_K)      rating = w*fitted + (1-w)*cold_prior
    COLD_K = 15.0    PROVISIONAL_N = 40.0

`n_eff` is the model's own time-weighted match count, so established clubs sit in the
hundreds, w ~ 1, and nothing about them changes. Clubs under PROVISIONAL_N stay in the
`cold` set, which keeps Rule 4's flags, confidence penalty and edge-downgrade switched on
until they have roughly a season of weighted evidence.

**How K was chosen — and the honest verdict.** `sweep_coldstart.py` walk-forwards 14 seasons
(2012-13..2025-26) refitting before EVERY matchday, which is what Rule 1 does live and what
validate.py's season-level harness could not test. One fit per matchday serves all K, since
shrinkage is applied post-fit. Null (K=0 = shipped behaviour) included.

    ALL FIXTURES (n=5320)     K=0 0.1992 | K=15 0.1992 | K=25 0.1993 | K=inf 0.2321
    THIN ONLY   (n= 163)      K=0 0.1923 | K=15 0.1891 | K=25 0.1890 (+1.7%)

The thin-fixture gain is **NOT statistically significant** — paired t = 0.83 at K=25 (and
1.10, 0.98, 0.70 at K=10/15/40). Stratified, the gain sits almost entirely in n_eff 15-40;
in the 5-15 band where Hull actually sits (live n_eff = 5.96) it is flat.

So this ships as a **guardrail, not an accuracy improvement**, and must not be described as
one. It is justified because it costs nothing overall (RPS identical to 4dp), it restores
Rule 4's protections to the case they were written for, and it removes an output the model
had no business producing. Effect on the live pathology:

    Hull net rating  +0.578 (4th)  ->  -0.150 (18th),  provisional restored
    Coventry v Hull  25/36/39      ->  38/30/32        (market 52/27/21)
    the 76%-EV Hull "edge"         ->  graded low, confidence 50, tier low

Still open: even at K=40 the model has Coventry only ~38% where the market says 52%. The
shrinkage bounds the damage; it does not make the model right about promoted clubs.

### 11. Transfer reality — 2026-08-27 (the recommended squad must be REACHABLE)

`build_team()` drafts an optimal 15 from scratch every gameweek. That is correct in GW1 and
after a wildcard, and wrong every other week: you hold last week's squad and get **one free
transfer**, with each extra costing **-4 points**. A "best XI" you cannot reach is not advice,
and grading it in the forward test measures a team nobody could have owned.

`fpl_transfers.py` now plans from the squad actually held:
  * objective = points you would REALLY score (best legal XI with the **captain doubled**), so
    an upgrade that changes your captain is valued properly and a bench-only upgrade scores ~0
  * searches 1..3 transfers by beam search, subtracting the -4 hit per transfer beyond the free
    allowance, and reports the net at each count so "is a hit worth it" is visible, not implied
  * a held player who is injured is dropped by `project_gw` (zero expected minutes) but you STILL
    OWN HIM - he is carried at proj 0.0 from the full FPL list, which both keeps the squad at
    15 and correctly makes him first in line to sell
  * selling price is assumed = current price. Real FPL sells at purchase price plus half the
    profit, so a risen player nets slightly less. Affects affordability, not the ranking.

`forward_test()` now snapshots the **reachable** squad (held + recommended moves), not the
draft. The from-scratch draft is kept alongside as `team.draft` for reference. GW2's snapshot
had already locked the unreachable draft, so it was cleared and re-locked at 2026-08-27T19:47,
still ahead of the 2026-08-28 first kickoff (backup /tmp/fpl_forward.bak2.csv).

First run, GW1 -> GW2:
    0 transfers  +0.0 gross    0 hit   +0.0 net
    1 transfer   +3.9 gross    0 hit   +3.9 net   Gibbs-White (injured) -> Mbeumo   <- take
    2 transfers  +5.0 gross   -4 hit   +1.0 net
    3 transfers  +5.6 gross   -8 hit   -2.4 net
Reachable XI 44.9 vs the draft's 47.0 - that 2.1-point gap is the honest cost of holding one
free transfer, and it is now shown rather than hidden.

### 12. The held squad comes from the FPL API — 2026-08-27

Rule 11's planner started from the model's own GW1 snapshot. That snapshot was the **tainted**
one (locked 2026-08-24, after GW1 had finished), so it was never the user's real team — and
the planner duly recommended buying Mbeumo, a player the user already owned. Caught by the
user, not by a test.

`fpl_transfers.real_squad()` now reads the actual squad from the public FPL API using the
entry id in `fpl_config.json`:
  * `entry/{id}/event/{gw}/picks/` — picks for the LIVE gameweek are private until its
    deadline, so it walks back to the newest public gameweek and then applies
    `entry/{id}/transfers/` to carry forward anything already bought
  * `entry/{id}/history/` — real **bank** and squad value, replacing the assumed GBP100.0m
  * budget = sum(current prices of held players) + bank, keeping accounting consistent with
    the current-price basis used everywhere else (FPL's own `value` uses sell prices, which
    differ, so it is deliberately not used as the budget)
Falls back to the snapshot only when no entry id is configured, and says which source it used.

### 13. Availability is a probability, not a boolean — 2026-08-27

`fpl_players()` set `fit = (status == "a")`, and `project_gw` hard-filtered on it. A 75% doubt
was therefore valued at **0.00** — Gibbs-White was a 75% doubt whom FPL itself projected at
ep_next 2.1. That distorts the XI and makes a doubtful player look like free money to sell.

`_avail(p)` now returns `chance_of_playing_next_round / 100`, falling back to
`{a: 1.0, d: 0.75}` by status when FPL publishes no percentage. The likely XI is picked on
availability-weighted ep, and each projection is scaled by that probability.

Residual limitation, deliberately not fixed here: the likely XI is still a hard top-11 cut, so
a player outside it projects 0 no matter how available he is. Proper handling needs a rotation
/ minutes model rather than a cut-off. The GW2 recommendation was identical before and after
this change, so it is robust to the simplification.
**RESOLVED 2026-09-01 — see Rule 19.** The cut is gone.

### 14. Player projections now use this season's xG / xA / defensive contribution — 2026-08-27

`build_player_stats.py` compiles every FPL player's individual statistics to
`outputs/fpl_player_stats_2026_27.csv` (616 players x 50 cols) and
`outputs/fpl_player_gameweek_2026_27.csv` (per-player per-gameweek, from `event/{gw}/live`).

Source is `bootstrap-static`, NOT a scrape of the /statistics page: that page renders from the
same endpoint but shows one stat column at a time behind pagination. Verified field-by-field
against the live page - price and total points matched on 8/8 distinct players checked (the
9th apparent mismatch was two different players both named Palmer).

Three changes to `simulate_fpl.project_gw`:

1. **Goal share** was purely historical (`prem_scorer` shares over the fitting window), which
   cannot see a transfer, a new signing or a changed role - the same blind spot that mis-priced
   promoted clubs at team level. Now blended with each player's share of his projected XI's
   xG this season: `share = (1-w)*historical + w*current`.
2. **Assist share** was a flat `0.6 * goal_share`. Now driven by xA share on the same blend.
3. **Defensive contribution** was MISSING ENTIRELY. FPL awards 2 pts at a threshold of
   defensive actions (10 for DEF, 12 for MID/FWD); the formula modelled goals, assists and
   clean sheets but not this, understating defenders and holding midfielders.
   Added as `P(actions >= threshold) * 2`, Poisson on the per-90 rate.

All three are evidence-shrunk on minutes, `w = m/(m+900)` (~10 full matches for half weight),
because one gameweek of per-90 rates is meaningless - a player with 1 minute read as 270
defensive actions per 90. DC rates shrink toward the POSITIONAL MEDIAN, not toward zero;
shrinking to zero would permanently understate defenders, which is the bug being fixed. The
minutes bar for that median steps 180 -> 60 -> 1 so it does not silently return zero in August.

Effect after MW1 (w = 0.09, so this season barely counts yet, by design):
  * DC is near-flat at ~0.30-0.34 pts for every defender - it will only differentiate once
    minutes accumulate. Currently inert, deliberately.
  * The xG/xA blend does move players: White (xg90 0.18, xa90 0.21) displaced Calafiori
    (0.04, 0.10) in the XI despite identical fixture and near-identical DC.
  * XI projection 46.0 -> 47.8.
  * The GW2 transfer recommendation (Thiago -> Isak, +1.1 net) was UNCHANGED by this, by the
    availability fix, and by the real-squad fix - three independent changes, same answer.

Not yet done: these are correlational inputs, not a validated improvement. There is no
out-of-sample test that the blend beats historical shares alone, because 2026/27 has one
gameweek. Worth a walk-forward once a season of FPL expected-stats has accumulated.

### 15. Scheduled refresh — 2026-08-27 (the season rolls forward on its own)

A daily launchd agent (`com.samiakil.premrefresh`, 06:30 local) runs `refresh.sh`, which chains
`build_player_stats.py` -> `build_dashboard.py` -> `make_standalone.py`. It runs whether or not
Claude is open, which is the point: the desk going stale is what made the GW2 fantasy squad
still show as "locked" a full day after it had actually unlocked.

**Daily, not weekly.** Gameweeks do not land on a fixed weekday (midweek fixtures, TV
reschedules), FPL prices and injury news move nightly, and deadlines shift. A weekly job leaves
the desk up to six days stale. Every step is idempotent, so extra runs cost nothing:
stat snapshots de-dupe on date, the ledger locks once per fixture, the fantasy snapshot seals
once per gameweek and refuses to touch a gameweek whose first ball has been kicked.

**Roll-forward.** `fpl_player_history.csv` appends a dated snapshot per player per run (xG, xA,
xGI, xGC, price, ownership, form, minutes, points), so the season keeps its trajectory instead
of being overwritten by the latest totals. `fpl_player_gameweek_2026_27.csv` re-derives every
finished gameweek from `event/{gw}/live`, so it grows a gameweek at a time on its own.

**Three bugs the first unattended run exposed** — all of them invisible when running by hand:
1. `ProcessType Background` + `LowPriorityIO` throttled the job so hard it took ~2 hours for
   work that takes seconds, and starved a network read into "connection reset". Now `Standard`;
   the same run finishes in seconds.
2. `python x.py | grep ...` reports GREP's exit status, so `refresh.sh` logged `exit=0` while
   `build_dashboard.py` was crashing on a traceback. A scheduler that reports success while the
   build is broken is worse than no scheduler. Now uses `pipefail` + `pipestatus[1]`.
3. `(kp or {}).get("btts", {}).get("url", "")` crashed the whole build: the `{}` default does
   not apply when the key EXISTS and is null, which is what Kalshi returns for a prop series
   with no live market. Fixed here and at the one other instance of the pattern
   (`bt.get("meta", {})`). The per-gameweek fetch now retries 4x with backoff and exits
   non-zero if a gameweek is genuinely unfetchable, rather than silently dropping it.

To check on it: `tail ~/prem_predictor/dashboard/refresh.log`, or `launchctl list | grep
premrefresh` (second column is the last exit status; 0 is healthy).

### 16. Away-goal calibration — 2026-08-30 (a real, significant bias, found by score analysis)

The MLE fit systematically UNDER-predicts away goals. Walk-forward over 2,774 matches
(2018-19..2025-26): away rate **+0.103 goals light**, total goals **+0.114 light, t = +3.63**.
Per season it is positive in **8 of the last 10** (mean +0.099, sd 0.098), so it is a standing
bias, not one freak year. Home goals are well calibrated (+0.011).

`prem_dixon_coles.AWAY_CAL = 1.08`, set to cancel the measured bias rather than fitted to an
outcome metric. Swept effect:

    total-goals bias   +0.114 -> +0.017
    Over-2.5 pricing    51.3% ->  53.6%   (actual 55.1%)
    RPS                0.2052 -> 0.2051   (no cost)

**This matters for TOTALS and BTTS, not the moneyline.** 1X2 depends on the RATIO of the two
rates, so scaling one barely moves it - which is why the bias survived unnoticed while RPS
looked fine. It is also the likely explanation for the prop ledger being full of losing
"under"/"no" bets: an under-predicted goal rate makes every under look like value. Season to
date the props were 44/95 with P&L +$27.51 that collapses to -$16.33 once the top two winners
are removed, and the losing side was overwhelmingly unders.

Residual, deliberately not papered over: even at zero mean bias, Over-2.5 still prices ~1pt
under the actual 55.1%. That is over-dispersion - real scorelines have fatter tails than a
Poisson - and a multiplier cannot fix it. Inflating AWAY_CAL further would be fitting the
symptom. The proper fix is a negative-binomial count model.

### 17. Form vs quality ratings — 2026-08-30

`fpl_form.py` -> `outputs/fpl_form_ratings.csv`. Reports form and quality as SEPARATE numbers
because conflating them is what makes a raw form table recommend the player about to regress:

    QUALITY  established level, recency-weighted historical output per 90
    FORM     this season's underlying output per 90, z-scored within position
    HEAT     FORM - QUALITY, i.e. performance against the player's OWN baseline

Form is measured on UNDERLYING output (xGI/90), not points: points are lumpy - bonus, clean
sheets and hauls swamp a handful of games - while xGI accumulates from every chance. Points/90
is carried as a cross-check only. The blend is position-aware (GK/DEF lean on defensive work
and points, MID/FWD on xGI). `confidence = m/(m+900)`; `form_adj` is the shrunk value used for
ranking, `form_raw` is what the player actually did.

Bug fixed while building it: 16 surnames in `player_rankings_2026_27.csv` map to two different
players, usually an outfielder and a keeper at the same club. Keying a dict on the bare name
kept whichever row came last, so Cole Palmer was rated on Chelsea's GOALKEEPER Palmer's zero
xGI and scored -2.02 for quality. Now resolved on position first, then most minutes. Same class
of bug as the earlier Bruno Fernandes miss.

Also fixed: `build_player_stats.gameweeks()` only pulled FINISHED gameweeks, so a gameweek with
9 of 10 games played was invisible to every consumer until the last match ended - exactly when
form data is most wanted. The in-progress gameweek is now pulled and flagged `provisional`.

### 18. Team corners, correct score and team totals — 2026-08-30

We had been pricing **4 of the 30+ EPL series Kalshi lists**, and all four were markets the
1X2 evidence says we cannot beat. Enumerating `/series?category=Sports` turned up the rest.
Three are now priced and logged, all from models that already existed:

| Series | Market | Priced from |
|---|---|---|
| `KXEPLTCORNERS` | **Team** corners | `prem_corners` - the ONLY market where we have validated out-of-sample signal |
| `KXEPLSCORE` | Correct score | the Dixon-Coles matrix cell, which we were computing and discarding |
| `KXEPLTEAMTOTAL` | A team's goals | a marginal of that same matrix |

**Team corners is the one that matters.** Rule 8 validated the corners model at +7.7% MAE over
a naive baseline on TEAM corners (correlation 0.375) and +0.4% on TOTALS (correlation 0.123).
Kalshi lists both; only the team side is priced as a prop, and `KXEPLCORNERS` (totals) is
deliberately left alone. This is the first market we have entered where the model has
demonstrated signal against reality rather than against a price.

First live quote, Aston Villa v Arsenal:

    Arsenal 6+ corners   model 38.4%   YES ask 45c (EV -14.7%)   NO ask 57c (EV +8.1%)
    Villa 5+ corners     model 40.0%   YES ask 41c (EV  -2.4%)   NO ask 60c (EV  0.0%)

Not thin: 1,124 volume and a 2c spread on the Arsenal leg. Villa prices within a point of our
number; Arsenal is a 5.6-point disagreement.

Settlement uses the real corner counts already captured from ESPN into `corners.actual`.
`settle_prop` returns None when corners are not yet known, and the row is left ungraded for a
later build rather than being force-settled as a loss.

Correct score carries the (home, away) pair in the `line` column instead of a number, and
`settle_prop` special-cases it. Both `KXEPLSCORE` and `KXEPLTEAMTOTAL` currently have no open
markets; the parsers and pricing are in place for when they list.

Discipline unchanged: these are LOGGED, not traded. The prop ledger exists to build evidence
before anything is staked, and every previous "edge" in it collapsed once the top two winners
were removed.


### 19. Expected minutes replace the top-11 cut — 2026-09-01

**The bug this closes.** `project_gw` built each club's "likely XI" by sorting available players
on availability-weighted `ep_next` and keeping the top 1 GK + 10 outfield. Everyone below the
line projected **exactly 0.0** — not "less", zero — so a fit, in-form, coin-flip-to-start player
was valued identically to an injured one. That is a discontinuity at an arbitrary boundary, and
it is what benched Gibbs-White in weeks he returned points. Rule 13 named it and left it.

Measured on held-out seasons, the cut zeroes **~21,400 player-matches a season, of which 1,813
actually started and 4,188 played at all** (2025-26; 1,776 / 4,214 in 2024-25) — roughly 1.8 real
starters per team-match discarded. It was also silently deciding transfers: Thiago had started
both of this season's games and carried `ep_next` 1.0, so the cut dropped him and the planner
listed a player the user owns and who plays every week as "unavailable", worth 0.

**What replaced it.** `fpl_minutes.py`: two logistic models — P(start) and P(appear | !start) —
on recency-weighted prior minutes, price, and price rank inside the club roster, fit on
2023-24..2025-26 player-gameweeks (86,765 rows). Then the constraint the logistic does not know:
**exactly 11 players start**, so P(start) is scaled inside each club to sum to 1 (GK) and 10
(outfield), water-filled at the 1.0 cap. Availability multiplies BEFORE that scaling, so an
injured starter's minutes are redistributed to his own team-mates rather than vanishing.

Minutes then follow from four empirical constants (started: P(60+) 0.932, E[min] 82.8; sub:
P(60+) 0.013, E[min] 18.2; 4.11 sub appearances per team-match). Consumers get the whole state
distribution, because FPL pays 1 appearance point under 60 minutes and 2 at 60+, and a clean
sheet only counts for a player who reached 60 — thresholds that must be integrated over, not
evaluated at E[minutes].

**Validated walk-forward** (train on earlier seasons only; baseline credited with the empirical
P(60+|start) rather than the certainty of 90 minutes the shipped code actually assumed):

| test season | metric | top-11 cut | minutes model |
|---|---|---|---|
| 2024-25 | 3-state Brier | 0.4522 | **0.3198** |
| 2024-25 | 3-state log loss | 2.7718 | **0.5825** |
| 2024-25 | minutes RMSE | 29.15 | **23.71** |
| 2025-26 | 3-state Brier | 0.4140 | **0.2902** |
| 2025-26 | 3-state log loss | 2.5464 | **0.5388** |
| 2025-26 | minutes RMSE | 28.18 | **22.64** |
| both, GW<=6 | 3-state Brier | 0.5490 / 0.5299 | **0.3592 / 0.3376** |

The gain is largest in the opening weeks, which is where the season is. Minutes **MAE** goes the
other way (12.59 -> 15.11) and that is not a defect: minutes are bimodal, MAE is minimised by the
median, and everything downstream multiplies the expectation — so squared error and the proper
scoring rules are what bind.

`W_K` (history shrinkage, `w = n/(n+W_K)`) was **swept, and the first guess was wrong**. Set to
3.0 by analogy with the other shrinkage constants in this project, it predicted 0.67 for players
who had started both openers against an actual 0.84. Minutes persist far more strongly than
per-90 rates do. At W_K = 0.25: all-rounds Brier 0.0840 -> 0.0818, GW<=6 0.1077 -> 0.0986 (-8.5%),
and that cell lands at 0.83 against 0.84.

**Deliberately not included.** Last season's minutes (name-matched from
`player_season_totals.csv`) improved GW<=6 Brier by ~2%. It needs cross-source name matching,
which has produced three separate bugs here already (Bruno Fernandes, both Palmers, the two
Wilsons). Not worth 2%. `ep_next` is also excluded — history does not carry it, so its weight
cannot be validated; where FPL's ep disagrees with our minutes the disagreement is now visible
in the `p_start` / `xmin` columns instead of silently deciding the XI.

**Effect on the live GW3 decision:** held XI 58.5 -> 61.0, the "unavailable" list emptied
(Thiago 0.0 -> 4.5), the captain moved Isak -> Gibbs-White, and the recommended transfer changed
from **sell Mbeumo -> Gakpo (+0.9)** to **sell Núñez -> Iwobi**. The Mbeumo sale was a
consequence of the cut, not of the transfer objective.

Also added: `build_player_stats.py` now stores `status`, `chance_next` and `ep_next` in the
daily roll-forward snapshot. Without them a past gameweek cannot be re-projected from what was
known before kickoff, which is exactly what a head-to-head between two projection versions
needs. That test is not possible for GW1/GW2 — those inputs are already gone — and is possible
from GW3 on.

Refit: `python dashboard/fpl_minutes.py --fit` (writes `.state/fpl_minutes.json`).

### 20. The transfer objective looks past this week — 2026-09-01

`fpl_transfers.plan` optimised a **single gameweek**, which is how it came to recommend selling
the squad's best in-form player for +0.9: one awkward fixture is enough to tip a fractional
gain, and the fixture after it never entered the sum. The objective is now the decay-weighted
XI total (captain doubled, as before) over `HORIZON = 3` gameweeks, `DECAY = 0.65`.

`DECAY` is a judgement, not a swept constant, and is deliberately steep — you get another free
transfer every week, so a squad three weeks out is only loosely the squad you will own. Hits stay
a one-time -4, which is the correct economics: the cost lands once, the gain accrues over the
weeks you hold the player.

Each option reports the **raw gain in every gameweek** (`by_gw`) alongside the weighted score
(`gross_h`), and the panel shows them as columns, because the weighted number cannot be checked
otherwise. The first version of that panel showed a one-week gross next to a three-week net, so
the row did not add up left to right, and the verdict read "net +2.8 pts over 3 GW" — which is
wrong: 2.8 is the DECAYED score, and the undecayed three-week gain is about 4.0. Both are fixed;
the panel now spells out Score = GW3x1 + GW4x0.65 + GW5x0.42 and Net = Score - Hit - Form bar.

**Form is a bar, not a bonus.** `fpl_form.form_adj` (this season's underlying output per 90,
z-scored within position, shrunk by `w = m/(m+900)`) now sets a threshold a move must clear:

    bar = FORM_GUARD * max(0, form_adj(out) - form_adj(in)),  FORM_GUARD = 0.75

It is a threshold rather than something added to the projection because `project_gw` already
carries part of the same evidence (this season's xG/xA share, at the same shrinkage) and adding
it twice would double-count. Two things checked rather than assumed:

  * it uses `form_adj` (shrunk), **not** `heat`. At this point in the season `heat` is
    small-sample noise — the current top 8 by heat have confidence 0.05-0.17, i.e. 45-170
    minutes — and gating transfers on it is precisely the trap `fpl_form.py` warns about.
  * `FORM_GUARD` is **not** derived from the observed form-to-points relationship. That
    regression looks strong (pts90 = 3.6 x form_raw, r = 0.88) and is circular: pts90 is one of
    `form_raw`'s own inputs. It measures what a player has scored, not what he will score.

**Honest status: the form bar is currently near-inert, by construction.** Two gameweeks in,
confidence is ~0.13, so `form_adj` spans about +/-0.25 and the bar on any live move is 0.0-0.1
points. It scales up as minutes accumulate and is worth roughly a point by mid-season. The thing
that actually stopped the Mbeumo sale was Rule 19, not this.

Robustness: the GW3 recommendation (Núñez -> Iwobi, 1 transfer) is **unchanged** across
HORIZON 1/2/3, DECAY 0.5/0.65/0.8 and FORM_GUARD 0.0/0.75/2.0. Only the size of the gain moves
(+1.9 one-week, +3.5 over three).

**Still open, deliberately.** A banked free transfer has option value — FPL banks up to five —
and the planner still does not price it, so it will recommend a move worth slightly more than
zero. The honest fix needs a number this project cannot yet ground; the horizon at least means
that number is now a three-week gain rather than a one-week one.


### 21. Team match statistics now have a record — 2026-09-01

The player side of this desk has kept a per-gameweek record since Rule 15
(`fpl_player_gameweek_2026_27.csv`, plus a dated roll-forward of season totals). **The team side
had none.** Club ratings were recomputed in memory every build and overwritten, this season's
results were re-derived from the ESPN feed and discarded, and the 28-stat team line ESPN
publishes for every finished match was fetched, read for its two corner counts, and thrown away.
Nothing at team level had a trajectory: you could ask what the model thought of a player on a
given date and not what it thought of a club.

`team_stats.py` writes it down, and is now step 2 of `refresh.sh` (after the player build, whose
output it consumes):

| file | what |
|---|---|
| `outputs/team_match_2026_27.csv` | one row per team per match, full ESPN stat line + xG/xA |
| `outputs/team_match_history.csv` | the same core stats per team-match back to 2000-01 (19,760) |
| `outputs/team_rolling_2026_27.csv` | rolling form AS AT each match, prior matches only |
| `outputs/team_form_2026_27.csv` | each club's rolling form as of now, one row per club |

**Sources, and the gaps, because they are not one feed.** Shots, shots on target, corners, fouls
and cards come from ESPN this season and football-data back to 2000-01. Possession, passing,
crosses, long balls, tackles, interceptions, clearances, blocked shots, saves and **offsides**
are ESPN-only, so 2026-27 forward. Offsides in particular **cannot be backfilled**: football-data
never carried it and FPL's `offside` column is populated for three seasons (2016-19) at ~5% of
rows. Team **xG/xA** is summed from FPL's per-player per-gameweek expected goals, 2023-24 forward
(2022-23 is half-populated — season total 732 against ~1,100 in full seasons — the same cutoff
`fpl_minutes.py` uses for `starts`). **xGC is the opponent's xG in the same match**, so xG and
xGC are one scale by construction. **Free kicks won = the opponent's fouls committed**: no feed
publishes free kicks, this is the standard proxy, and it is labelled as one. Offsides are
deliberately not folded into it so the definition is identical in both eras.

**The join is validated against a number neither side was asked for.** FPL also publishes a
per-player `expected_goals_conceded` — the xG faced while that player was on the pitch — so a
club's xGC should equal its opponent's xG. It does on **18 of 20** matches this season, within
0.35; the two that miss are provider rounding on penalty/own-goal xG, and all 20 line up on club
identity. (Summing that per-player xGC would be badly wrong: a player who lasted 90 minutes
carries the WHOLE team's figure, so the sum is ~14x the truth. Aston Villa's GW1 read 40.25.)

**Two bugs caught in the first run, both from taking a shortcut:**
1. Stat blocks were matched to clubs by name, and ESPN's spellings are its own. "Brighton & Hove
   Albion" did not match "Brighton", so Brighton's entire stat line for one match came out blank
   while its opponent's filled in. Now: alias table, prefix match, then **block order** as the
   backstop — verified 20/20 that ESPN puts the home side first — and a printed warning whenever
   the fallback is used, so an unknown spelling is loud rather than silent.
2. The rolling window carried back across the season boundary with no age limit, so the form
   table filled up with Bolton and Portsmouth, and **Hull's "last 6" mixed 2026 matches with
   2016-17** — they were last in this division a decade ago. Now `MAX_AGE_DAYS = 400`, the table
   is restricted to this season's 20 clubs, and `l6_n` / `l20_n` report how many matches actually
   made the window (Hull and Coventry: 2; Arsenal: 6 and 20).

Rolling form is strictly leak-free — a match's own numbers never enter its own rolling columns —
and uses two windows mirroring the form/quality split in `fpl_form.py`: `l6` is current form,
`l20` is level. **Neither window is swept**, and should not be described as tuned: there is no
out-of-sample target these general team stats are fitted to. Where a window IS tuned against an
outcome, that is `prem_corners.py`, swept to 30.

**Found while doing this:** `outputs/team_rankings.csv`, `team_rankings_2026_27.csv` and
`team_strength_index.csv` were orphans — nothing called `build_rankings.py`,  `link_squads.py`
or `compute_strength.py`, so they were frozen at 2026-07-17/22 with `decay 8**(-age/4)` against
a shipped `DECAY_SPAN` of 3. **Fixed in Rule 22.**


### 22. The ranking exports are back in the build — 2026-09-01

Three scripts wrote files that nothing regenerated: `build_rankings.py`, `link_squads.py` and
`compute_strength.py` were in no build and in no schedule. Their outputs had been sitting at
17-22 July since before the season started. They are now steps 3-5 of `refresh.sh`, and the
order is a dependency chain rather than a preference:

    build_player_stats -> team_stats -> build_rankings -> link_squads -> compute_strength
                                     -> build_dashboard -> make_standalone

`build_rankings` fits the history and writes `player_rankings.csv` + `team_rankings.csv`;
`link_squads` reads BOTH and filters them to this season's squads; `compute_strength` reads
`player_rankings_2026_27.csv`; and `build_dashboard` re-derives every player's current club
(Rule 10) into those same files, so it has to run LAST of the four or `link_squads` silently
undoes the club corrections. Verified: the whole chain is byte-for-byte idempotent across two
consecutive runs.

**The decay discrepancy fixed itself.** `build_rankings` already read `dc.DECAY_BASE/DECAY_SPAN`
rather than hardcoding them — the CSV said `8**(-age/4)` only because it was written when
`DECAY_SPAN` was 4. Regenerating produces `8**(-age/3)`.

**Two real bugs had to be fixed first, or wiring these in would have shipped wrong numbers daily
instead of stale ones.**

1. **`compute_strength` was building this season's table out of last season's league.** It
   called `dc.get_model()` — the plain historical fit, no Rule 1 fold of this season's results,
   no Rule 4 cold-start shrinkage — over a hardcoded `season == "2025-26"` club filter. The
   output contained **Burnley, West Ham and Wolves, all relegated**, and was missing
   **Coventry, Hull and Ipswich, all promoted**. It now refits through
   `build_dashboard.live_model()`, over the clubs in this season's fixture list, and carries a
   `provisional` column. It agrees with `dashboard.json` on the net strength of all 20 clubs to
   4dp, where before it disagreed about which clubs were even in the division.

2. **`build_dashboard` was reading the stale file and throwing the result away.** Line 554 did
   `strength = read_csv(.../team_strength_index.csv)` and `strength` was never used again — the
   rendered table has always come from `build_strength_2627()`. A dead read of a wrong file is
   the kind of thing that looks load-bearing the moment someone tries to use it, so it is gone.

Rule 1's fold is now a function, `build_dashboard.fold_finished(events)`, with `live_model()`
wrapping it and `apply_cold_start` together. `compute_strength` calls that rather than keeping a
second copy of Rule 1 that can drift from the first — which is exactly how these files got out
of step in the first place.

**Known limitation, not fixed:** `team_rankings_2026_27.csv` contains **18 clubs, not 20**.
`link_squads` filters the fitted ranking to this season's squads, and Coventry and Hull have no
matches in the 8-year window, so they have nothing to filter down to. The file is honest about
what it is — a filtered historical fit — but it is not the current-season team table. That is
`team_strength_index.csv`, which now covers all 20 with cold-start priors and flags the two as
provisional. Use that one.

### 19. "Recent form" was not recent — 2026-09-03 (two bugs, user-spotted)

The card read `Brentford -1 vs Sunderland -3` after Brentford had opened W/D and Sunderland
L/W. Both numbers were wrong, for two separate reasons.

**(a) This season was not in it.** `current_form()` is goal difference over the last 6 matches
and reads the historical results file, which ends at the close of LAST season. Rule 1 folds
finished 26/27 games into the ratings but nothing was folding them into form, so every card
showed last season's form. Tottenham read **+2** after losing 0-3 and 0-2. Fixed by passing the
same folded frame the refit uses.

    Brentford -1 -> +3      Sunderland -3 -> +3      Tottenham +2 -> -4      Arsenal +6 -> +10

**(b) "Last 6" reached back a decade.** The deque had no time cutoff, so a promoted club's last
six *Premier League* matches were whenever it was last in the league:

    Coventry  - form built from matches played April-May 2001   (25 years old)
    Hull      - form built from matches played in 2017          (9 years old)

`FORM_MAX_AGE_DAYS = 550` (~18 months) now bounds it, and `with_counts=True` reports how many
matches actually contributed so a thin number can be labelled. Clubs with six genuine recent
games are untouched; only the stale cases move.

    Hull -9 -> +3 (2 games)      Coventry -9 -> -4 (2 games)

Cards now print "(2 games)" when fewer than six contributed. This was never cosmetic: the value
feeds the supremacy blend, which was fitted on contiguous in-season form and had no business
being handed a result from 2001.

### 20. FotMob team stats + an xG strength index — 2026-09-07

`team_stats.py` already records a per-match team line from ESPN, and keeps it. What ESPN does
not publish is the measure that separates a good performance from a lucky one: **expected
goals**. `team_stats.py` derives team xG second-hand by summing FPL's per-player xG (2023-24
forward only). FotMob publishes it directly, plus several things nothing else here carries:

    xG, xG open play, xG set play, xG non-penalty
    xGOT (post-shot xG)          shot quality AFTER it leaves the boot - separates finishing
                                 and goalkeeping from chance creation
    big chances / missed         FotMob's own high-quality-chance count
    shots inside / outside box   location, not just volume
    touches in opposition box    territory where it matters
    duels, dribbles, sprints, distance covered

`fotmob.py` pulls `api/data/matchDetails` per fixture (ids from `api/data/leagues?id=47`),
caches each match for 30 days since a finished stat line never changes, and writes
`outputs/team_fotmob_2026_27.csv` — one row per team per match, 42 columns.

**The index.** Attack and defence are fit by ridge least squares on xG:

    xg_for(i vs j, home) = attack_i - defence_j + home_adv

The Dixon-Coles structure, solved on expected goals instead of scored ones. Over three matches
a 4-0 and a 1-0 are both a win and say very different things; xG accumulates from every chance
and so says more per match played. RIDGE = 1.0 because 60 rows cannot support 41 confident
parameters. Home advantage comes out at **+0.71 xG**.

Bug caught by sanity-checking the output: `defence` is solved with a minus sign in the design
matrix, so a high value already means "concedes less". Negating it on the way out inverted the
whole table and put Arsenal - the best xGA in the league by a distance - **20th**.

**This is a measurement, not a change to the match model.** The Dixon-Coles predictor is
validated walk-forward on goals; swapping its training target to xG is a change that needs its
own out-of-sample test, not an assumption. The index sits alongside it.

Runs on every build (`refresh.sh`), and `finished_rounds()` auto-detects new matchweeks, so it
picks up MW4 with no edit.

### 21. Corner probabilities were Poisson; corners are not — 2026-09-07

The live 60-75% probability band was reading 65.7% predicted against 50.0% actual. Tested first
rather than fixed: **z = -1.59 on n=29, NOT significant**, and the breakdown showed totals (17 of
the 29) were well calibrated at 66.5% vs 64.7%. The band was not broken. Five corner props were.

Testing those where the sample is large found something real. Across **19,760 team-matches**
(2000-01 to 2025-26) team corners have **variance/mean = 1.665**, where a Poisson requires
exactly 1.0. Corners are over-dispersed, so pricing P(>= N) off a Poisson over-states the common
lines and under-states the tails:

        line   actual   Poisson    NegBinom
         3+     83.5%    90.4%       83.7%
         4+     70.9%    78.5%       71.0%
         5+     57.0%    62.5%       56.9%
         8+     22.2%    17.7%       21.9%
        10+      9.7%     4.8%        9.5%

    mean absolute calibration error   4.74pt  ->  0.24pt

The 4+/5+ lines are exactly where a 60-75% quote sits, which is why the failure surfaced in that
band. The band was the symptom; the distribution was the cause.

`_pois` is now a negative binomial with `DISPERSION = 1.665`, giving variance = mu * 1.665 via
r = mu/(dispersion - 1). Measured, not assumed - and stable across 26 years (1.576 / 1.652 /
1.671 / 1.696 / 1.751 by era), so it is a property of football rather than a fit to one period.

**`expected()` is untouched**, so Rule 8's validated +7.7% MAE over the naive baseline still
stands - only the distribution around the mean changed, not the mean.

### 22. Scheduler reliability — 2026-09-12 (one DNS blip was costing a whole day)

Reported symptom: fantasy squads not posting, Kalshi settlements not fetched, data going stale.
Audit of 14 scheduled runs found 2 not-ok and durations from 0 to 96 minutes.

**Root cause, 2026-09-11 06:35:** `socket.gaierror: nodename nor servname provided`. The Mac was
waking from sleep and DNS was not up. The first network step died, and because nothing retried,
the failure took out **four of eight steps** - build_player_stats, fotmob, compute_strength and
build_dashboard. No fantasy squad, no settlement, no dashboard. With a once-daily schedule,
nothing recovered for 24 hours.

Four fixes:

1. **Wait for the network.** `net_ready()` polls fotmob / FPL / ESPN on port 443, up to ~5
   minutes, before the chain starts. A machine waking at 06:30 no longer loses the day.
2. **Retry each step**, 3 attempts with backoff, re-checking connectivity between tries. Every
   script here is idempotent - predictions lock once per fixture, the fantasy snapshot seals
   once per gameweek, stat snapshots de-duplicate on date - so a retry costs nothing and
   rescues a transient error. Verified with a harness: a step that fails twice then succeeds is
   reported "recovered on attempt 3"; one that always fails still sets the failure flag.
3. **Every 3 hours, not daily.** `StartInterval 10800` also fires on wake when a slot was
   missed, which `StartCalendarInterval` does not do reliably. `RunAtLoad` is now true so a
   reboot does not leave the desk stale until the next slot. Caches (ESPN 180 min, FotMob 30
   days for finished matches) keep repeat runs cheap - a fully cached run takes 33 seconds.
4. **`refresh_status.json`** records per-step ok/failed and a finish timestamp, so a silent
   failure is visible instead of only surfacing as stale data days later.

### 23. Chip advice was valued against a squad you do not own — 2026-09-12

Found by tracing a stray worktree (`.claude/worktrees/gracious-leakey-bd3091`) that a prior
session left behind with uncommitted work in it. The fix was written on 2026-09-01 and never
merged, so the bug had been live for eleven days.

`fpl_chips._held_squad()` read `fpl_forward.csv` - the squad the model once **recommended** -
and called it "the squad you hold". Rule 12 already established that this is not the same thing:
the moment you make a transfer the model did not suggest, the two diverge. Checked live at GW4,
they differed by two players - it believed Mbeumo was owned when the actual squad had Gakpo.

That is not cosmetic for chips. Wildcard and Free Hit are valued as
`optimal XI - the XI you already hold`, so valuing them against the wrong 15 is wrong by
whatever those players are worth.

`held_squad()` now resolves the same way `fpl_transfers.plan`'s caller does - FPL API first,
the model snapshot only when no entry id is configured - and `build_dashboard` passes the
already-resolved squad straight through rather than re-deriving it. Every verdict now names the
source it used, so a fallback to the snapshot is visible instead of silent:

    chips: Hold all four chips | held squad: 15 from FPL entry 1102866 (picks as of GW4)

The MODEL_RULES entry from that worktree could not be applied (the file has moved on
substantially since) so it is rewritten here; the code changes applied cleanly.

### 24. ESPN 403s any browser User-Agent — 2026-09-13 (found by the first CI run)

GitHub Actions run #1 failed with `IndexError: list index out of range` on `weeks_raw[-1]`.
The real cause was seven lines above it:

    ! ESPN 20260801-20260915: HTTP Error 403: Forbidden   (x7, every date range)
      0 fixtures over 0 matchweeks

`feeds.UA` sent `"Mozilla/5.0"`. Measured against the live endpoint:

    curl/8.7.1                                  -> 200
    Python-urllib/3.12                          -> 200
    Mozilla/5.0                                 -> 403
    Mozilla/5.0 (full Chrome UA, with Referer)  -> 403
    prem-predictor/1.0                          -> 403

ESPN wants a **default library agent, not a spoofed browser** - the opposite of the usual rule.
`UA = {}` now, letting urllib send its own; FPL and Kalshi were re-verified against it.

**This had been broken locally too and was invisible.** Every response was being served from
the 180-minute disk cache, so no local build ever hit the network for it. Clearing `.cache`
reproduced the 403 immediately on this machine. A cache can hide a dead feed indefinitely.

Two guards added, because the failure mode was worse than a crash:

1. **An empty fixture feed now aborts the build.** With 0 events it carried on regardless and
   `refresh_clubs`, seeing no clubs, concluded **164 players had changed club**. The build only
   died later, on the empty week list. Had it reached the commit step it would have written 164
   false transfers into the repo.
2. **A mass-transfer sanity bar.** A real window moves a handful of players; triple figures
   means the club list is broken, not that the league emptied out. Same class of error as the
   223-false-transfer bug from missing FPL_TEAMS aliases.

Also set `PYTHONIOENCODING=utf-8` / `LC_ALL=C.UTF-8` on the Actions job. The runner's default
locale is ASCII and the transfer verdict contains a right-arrow, which raises UnicodeEncodeError
mid-print. That was not the cause of run #1, but it would have been the cause of run #2.

### 25. Fixtures come from FotMob now, ESPN is the fallback — 2026-09-13

Rule 24 fixed the ESPN User-Agent, but ESPN remains the weaker source: it refused **every**
request from the GitHub Actions runner while FotMob answered normally from the same machine.
A feed that works locally and not in CI is not a feed you can schedule on.

`feeds.espn_events()` now tries FotMob first and falls back to ESPN. Every existing caller
(`build_dashboard`, `compute_strength`, `simulate_fpl`, `team_stats`, `fpl_chips`) picks this up
unchanged, because FotMob is shaped into the exact ESPN payload.

Cross-checked before switching, not after:

    380 fixtures from each source
    all ESPN keys present in the FotMob payload
    37 of 37 finished matches agree on the score
    `utc` string identical in format ("2026-08-21T19:00Z")

FotMob also carries `round` explicitly, so matchweeks no longer have to be inferred from dates.

What FotMob's fixture list does NOT carry: venue, club colour, abbreviation. Those are 20 stable
rows, captured once from ESPN into `dashboard/team_meta.json` rather than re-fetched per build.
ESPN's `odds` field was already null, so nothing was lost there.

### 26. Your own FPL score is on the page — 2026-09-13

The desk graded the squad the MODEL picked and never showed the user's own score. Those answer
different questions: the forward test answers "is the model any good", and the page is opened to
answer "how am I doing". Only the first was on screen.

`fpl_transfers.entry_history()` reads the real gameweek scores from
`entry/{id}/history/` - points, bench points, transfers and hits taken, overall rank, squad
value and bank. A new **Your season** panel leads the fantasy tab with four tiles (total, rank,
best week, points left on the bench) over a per-gameweek table that puts your score beside what
the model's squad scored the same week.

It reads as a straight comparison because that is the honest framing - and so far it is not
flattering to the model:

    GW1  you 59  model 58   +1
    GW2  you 76  model 70   +6
    GW3  you 71  model 58  +13
    GW4  you 30  model  -    -   (not graded yet)

236 points, beating the recommended squad in all three graded weeks. The largest single leak is
visible in the same table: **26 points left on the bench in GW2**, more than any transfer
decision has been worth.

### 27. Ask the analyst — 2026-09-13

A chat panel in the fantasy tab. The page asks Claude directly through the `sample` runtime
capability: no API key exists anywhere in the page, and the call runs on the viewer's own Claude
account with their per-call consent.

**It only works in the Claude artifact.** `claude.use('sample')` resolves null on the GitHub
Pages copy, and the panel hides itself there rather than offering a box that does nothing. Two
surfaces, one HTML file.

Claude is memory-less per call, so the page supplies everything. `analystContext()` compacts the
desk into ~8,900 characters: the next 14 fixtures with model and market probabilities, xG and
edge grade; all 20 strength ratings; the top 18 form/quality rows; the viewer's own FPL history,
squad, transfer options and chip values; and the settled track record.

**The caveats are part of the prompt, not decoration.** A chatbot bolted onto a prediction model
will cheerfully tell you what to bet. This one is told, in the same breath as the data, that the
model does not beat the market on 1X2 (blending toward the closing line improved the score at
every weight over 1,893 matches), that every apparent betting profit collapsed once its two
luckiest tickets were removed, that promoted clubs are provisional, and that its genuine value is
FPL selection and team corners. It is instructed never to advise a bet and never to present a
model-market disagreement as an edge.

Streams via `onText`, has a Stop button backed by an AbortController, keeps the last 8 turns for
context, and branches on the documented error codes - `not_granted` hides the feature,
`rate_limited` asks the user to wait, `cancelled` is not an error.

### 28. The CI push race — 2026-09-13

Run #2 built cleanly (the FotMob switch worked) and then failed on **Commit the evidence log**.
Cause: the ledgers are keyed, append-style CSVs that the build reads, updates and rewrites. If
another commit lands while a run is building, the push is rejected and git cannot auto-merge a
CSV - there is no sensible line-level merge of `ledger.csv`.

Fixed by removing the race rather than resolving it:

1. **Sync before building.** A `git pull` right after checkout means the build starts from the
   newest ledgers, so the push afterwards is a fast-forward. This covers the ordinary case, where
   a commit landed between the run starting and the build finishing.
2. **On a genuine race, rebuild instead of choosing a side.** If the push is still rejected, the
   run resets to `origin/main` - taking the newest ledgers - and re-runs `build_dashboard`. The
   build is idempotent and keyed, so replaying it re-applies this run's rows on top of whatever
   arrived. That IS the correct merge for these files.

What was deliberately NOT done, and why: `git checkout --theirs` on a rebase, or a
`--force-with-lease` fallback, both resolve the conflict by discarding one side's ledger rows.
These files are the evidence log - dropping rows to make a push succeed would quietly corrupt
the only record of what the model predicted and when. A failed push is recoverable; a silently
truncated ledger is not.

### 29. The ledgers were rewriting themselves every build — 2026-09-13

The CI push kept failing with an unresolvable conflict in `ledger.csv` and `props_ledger.csv`.
The commit said why: **9,324 insertions and 9,324 deletions** - equal counts, i.e. the whole
file rewritten, every run.

It was not line endings and not row order (verified: two consecutive local builds produced
byte-identical files, stable key order). Comparing the committed blob against a fresh build,
exactly two columns differed:

    close_at   343 rows   '2026-09-13T04:02+00:00' -> '2026-09-13T04:15+00:00'
    kal_at      13 rows   same

Only **timestamps**. Rule 5 refreshes the closing prediction until kickoff and was stamping
`built_at` on every pre-kickoff row on every build, whether or not a single number had moved.
343 lines of pure clock noise per run - and two writers touching 343 identical-but-restamped
lines is a conflict git cannot resolve, because a CSV has no sensible line-level merge.

Now the timestamp moves only when a value moves. The comparison goes through `_same()`, which
normalises to string first: rows read back from CSV are all strings (`'80'`) while the model
yields ints (`80`), so a naive `!=` is always true and restamps everything - the first attempt
at this fix did exactly that and doubled the churn.

    ledger.csv     686 -> 0 changed lines between builds a minute apart
    props_ledger  5576 -> 14   (real price movements, still recorded)

This is the actual fix for the CI conflicts. Rule 28's sync-before-build and rebuild-on-race
remain as the backstop for a genuine simultaneous write, but there is now almost nothing to
collide over.

## Rule 30 — the analyst must remember what happened, not only what is coming

`analystContext()` built its fixture list from `if(!m.finished ...)`, so the assistant
was shown **upcoming games only**. Every played result, and every per-match statistic
FotMob had already been writing since the season started, was filtered out before the
prompt was assembled. Asked "how did Arsenal play?", it had literally nothing to read.

The data was never missing — it was never plumbed:

| store | rows | written by |
|---|---|---|
| `outputs/team_fotmob_2026_27.csv` | 74 team-match rows, 43 columns | `fotmob.py`, every refresh |
| `outputs/team_match_2026_27.csv` | 74 | the match collector |
| `outputs/fpl_player_gameweek_2026_27.csv` | 1,177 player-gameweeks | the FPL puller |

`match_log()` in `build_dashboard.py` now folds these into `dashboard.json` as `results`:

- **`matches`** — the two team-rows of each game paired into one record (score, xG, xGOT,
  shots, shots on target, big chances, possession, touches in the box). A half-written
  match is skipped rather than have the missing side invented.
- **`table`** — season to date per club, including **xGA taken from the paired row**, so
  xGD is real. This is the table the strength index is fit on, which lets the assistant
  explain *why* a club is rated where it is.
- **`players`** — the top 12 FPL scorers per gameweek, played minutes only.

Cost: **15 KB** on a 1.6 MB payload. The context the assistant receives went from
~2.2k to ~3.9k tokens.

It pays for itself immediately: Hull sit 3rd on 8 points with an **xGD of −2.28**, the
worst in the top half. Before this the assistant could not have said so.

Two guards ship with it. The system prompt now states the assistant can see results and
must use them, **and** that four gameweeks is far too small a sample to quote a hit rate
from or turn into a prediction. `match_log()` returns `{}` when the FotMob store is
absent, so a fresh clone still builds.

## Rule 31 — the analyst is a floating dock, and its UI is wired before the sampling gate

It used to live inside the fantasy accordion, so it was reachable only when that section
was open and scrolled to. It is now a fixed launcher (bottom-right) opening a dock, at
any scroll position, on any tab.

Two bugs were found and fixed while moving it:

1. The old failure path called `panel.closest('.disclosure-item').hidden = true`. Outside
   the accordion `closest()` returns `null`, so the no-sampling path — the **normal** path
   on GitHub Pages — threw a `TypeError`.
2. Open/close listeners were registered *after* `await window.claude.use('sample')`. A slow
   or absent grant left a launcher that opened nothing, and made the dock untestable
   without a live grant. The UI is now wired **before** the await; only sending is gated.

`closeDock()` restores focus to the launcher only when it actually closed an open dock and
the launcher is still visible, so it cannot steal focus during init or focus a hidden node.

**The launcher hides itself when sampling is unavailable.** `window.claude` is an artifact
runtime capability, so the analyst works in the Claude artifact and not on the GitHub Pages
copy. A dead button is worse than no button.

## Rule 32 — the public copy links to the artifact rather than hosting a key

`sample` is an **artifact runtime capability**: it exists only inside the Claude artifact,
where each question runs on the *viewer's* own Claude account. It does not exist on the
GitHub Pages origin and no retry will make it appear.

Putting the analyst on the public URL would mean a hosted endpoint holding an Anthropic
key, because GitHub Pages is static and anything in the page is readable by anyone. That
key would then be spendable by anyone who found the link. Declined deliberately: the
public copy shows the same launcher, which opens the dock with an explanation and a link
to the artifact. No endpoint to run, no key in a public page, no bill that scales with
strangers.

The two dead-end cases are distinguished by `window.claude`:

- **absent** → static copy → `offerArtifactInstead()` (link out)
- **present but `use('sample')` is null** → we are *in* the artifact and the viewer declined
  consent → hide the launcher; linking would point at the page already open

Also: `capabilities: {sample: {}}` has to be declared at publish time. Without it
`claude.use('sample')` resolves `null` and the analyst silently disappears — which is
exactly what "it won't let me ask anything" looked like.

### Rule 32, corrected — "signed out" and "declined" are the same `null`

The first cut of Rule 32 hid the launcher when `window.claude` was present but `sample`
resolved `null`, on the assumption that this meant a **declined consent prompt**. It does
not only mean that. A **signed-out viewer** produces the identical `null`, and the two are
indistinguishable from inside the page.

Signed out is how every first-time visitor arrives. So that branch hid the chat from
exactly the people who most needed telling why it was off — reproducing the original
complaint ("it won't let me ask anything") in a new place.

Both dead ends now keep the launcher and say what is wrong:

| condition | what the viewer sees |
|---|---|
| `window.claude` absent (GitHub Pages) | explanation **+ link to the artifact** |
| `window.claude` present, `sample` null | "sign in to Claude and reload" — no link, they are already here |

One helper, two messages, the link omitted when it would point at the page already open.

The general lesson, which cost two rounds to learn: **hiding a feature is never the right
answer to "this viewer cannot use it yet."** It is the difference between *unavailable* and
*broken*, and only one of those is something a viewer can act on.

## Rule 33 — compare two books on the same markets

`avg()` skips blanks, so averaging `brier_model` over every settled prop and `brier_kalshi`
over only the quoted ones scored the model on **440** markets and Kalshi on **387**. The 53
extras are exactly the long-shot correct-scorelines Kalshi declines to quote, which the model
prices near zero and almost always gets right — free wins, counted only for our side.

That artifact was **~88% of the reported edge**: 0.0099 → **0.0012** once matched.

Fixed, and two honest statistics added beside the mean:

| | before | after |
|---|---|---|
| Brier model vs Kalshi | 0.1398 vs 0.1497 | **0.1437 vs 0.1449** (same 387) |
| median edge / market | — | **−0.0002** |
| t, clustered by fixture | — | **−0.05** over 39 |

A Brier mean is dominated by outliers: five markets of 387 carried **224%** of the model's
total edge, and removing them left it **behind** on the other 382. The median says what a
typical market did; clustering by fixture respects that props inside one match are not
independent. Both say no edge.

`by_kind` also only reported `btts`/`total`/`spread` — hiding **128 of 440** settled props,
including `tcorners`, the class with the supposedly validated edge. It now enumerates whatever
is in the ledger. (`tcorners` on 27 matched markets: model 0.2500 vs Kalshi 0.2409 — behind.)

## Rule 34 — players get a ledger too

Match outcomes and prop markets have been forward-tested since day one. Players never were:
`fpl_minutes.predict` and `simulate_fpl.project_gw` emitted a start probability, expected
minutes and projected points for ~485 players every build, and nothing ever checked them. The
only player grading was `fpl_forward.csv` — 60 rows covering the user's own XI.

`player_ledger.py` locks one row per (gameweek, player) before kickoff and grades it after:
`p_start, xmin, p_score, proj` → `started, minutes, goals, assists, points` →
`brier_start, ae_minutes, brier_score, err_points`.

### Two bugs found while building it, both of which would have produced false findings

**1. Selection bias.** `fpl_player_gameweek_2026_27.csv` contains only players who APPEARED —
405 of 658 players, and not one row with `minutes == 0`. Grading against it alone conditions on
getting on the pitch:

| | naive (appeared only) | correct (+1,045 non-appearances) |
|---|---|---|
| n | 929 | **1,974** |
| predicted start rate | 57.3% | 33.4% |
| actual start rate | 71.0% | **33.4%** |
| apparent bias | **−13.7 pts** | **+0.0 pts** |
| Brier vs base rate | +13.3% skill | **+50.0% skill** |

The naive read said the minutes model was badly broken. It is not — it is well calibrated. A
player whose **club** played and who has no row did not play: that is a 0, and omitting those
zeros inverted the conclusion.

**2. Retrodiction.** The first run locked 485 GW4 rows a day after GW4 was played. Without a
guard those would have scored as a forward test. Rows locked at or after that gameweek's first
kickoff are now stamped `late=1` and excluded from every statistic — RULE 5, enforced in code
rather than by hoping the build runs on time.

### What the leak-free backfill actually says

`features()` uses only gameweeks strictly before `gw`, so GW1–3 can be evaluated honestly
(caveat: `players` carries today's price and availability, a small forward leak).

```
START    Brier 0.1112  vs base-rate 0.2226   skill +50.0%
MINUTES  MAE 17.4 min (all)   23.6 min (appeared)
bias     predicted 33.4%  actual 33.4%   +0.0 pts
```

Calibration is excellent through the middle and **overconfident in both tails**:

| band | n | predicted | actual | gap |
|---|---|---|---|---|
| 0–5% | 618 | 0.7% | 4.4% | **+3.7** |
| 35–65% | 350 | 48.8% | 48.6% | −0.2 |
| 65–85% | 123 | 74.4% | 74.8% | +0.4 |
| 95–100% | 202 | 99.2% | 94.6% | **−4.6** |

A player the model writes off at 0.7% starts 4.4% of the time; a "nailed-on" 99.2% starter is
really 94.6%. The fix is mild shrinkage of extreme probabilities toward the base rate — one
knob, and the gate is that `brier_start` must improve on held-out gameweeks.

## Rule 35 — richer player stats come from a licensed feed

FotMob has no public player-stats endpoint. Getting per-player shots and touches from it means
scraping player pages: against their terms, and it breaks without warning. This desk is
published to a public URL and shared with other people, so that is the wrong foundation.

`apifootball.py` uses API-Football instead — same Opta-style stats, key already provisioned,
read from `API_FOOTBALL_KEY` and never written to disk. Budget is not a constraint: ten
Premier League fixtures a gameweek is **ten requests against a 100/day allowance**, and a
finished fixture's stats never change so they are cached permanently.

What it adds over the FPL feed, which is the whole point:

| | FPL `bootstrap-static` | API-Football |
|---|---|---|
| xG, xA, xGI, xGC | yes | — |
| goals, assists, minutes, starts | yes | yes |
| **shots, shots on target** | no | **yes** |
| **key passes, dribbles, duels** | no | **yes** |
| **tackles, interceptions, rating** | no | **yes** |

FPL carries the *outcome* expected-stats; API-Football carries the *volume* underneath them.
Rule 36 is why that distinction matters.

## Rule 36 — after four games, volume beats outcome

Measured on 19,760 team-matches across 26 seasons (520 team-seasons), predictor built from
games 1–4 only, target rest-of-season points per game:

```
shot difference / game    r=+0.618   R²=0.382
SoT difference / game     r=+0.593
goal difference / game    r=+0.553
points / game             r=+0.531      <- the league table is FIFTH
goals against / game      r=+0.364      <- worst of everything tested
```

Shot difference beats goal difference, bootstrap 95% CI on the gap **[+0.003, +0.127]** —
excludes zero. And it never reverses: shots stay ahead at every horizon from 2 to 20 games,
though the edge is spent by about GW8 (+0.105 at N=2, +0.065 at N=4, +0.010 at N=8).

Two consequences worth stating plainly:

- **The league table is a worse guide to the future than four other statistics.** At GW4 of
  2026/27 it rates Hull 3rd (14th on shot difference, xGD −2.28) and Man United 13th (**1st**
  on shot difference, +11.0/game).
- **Goals against at four games is nearly pure noise.** Clean sheets this early tell you
  almost nothing.

Dixon-Coles currently fits on **goals only**; `fotmob.strength_index` knows about xG but feeds
nothing. The minimal change is to point the existing `apply_cold_start` shrinkage (K=15) at a
shot-derived strength estimate instead of a generic prior, decaying to zero by ~GW8.

**Gate: 1X2 Brier and RPS must improve or hold on held-out seasons in the walk-forward, with
the gain concentrated in GW1–8. In-sample-only improvement does not ship.**

## Rule 35a — correction: FPL already carries most of it

Rule 35 implied the richer stats needed API-Football. Measured, that is mostly wrong, and the
correction matters because it removes a dependency.

FPL's `event/{gw}/live` gives 29 fields per player per gameweek. No `shots` column — but
`expected_goals`, `expected_assists`, `threat` (Opta-derived from goal attempts and their
locations) and `creativity` (chances created) are all there, and all already collected.

Against the team feed's real numbers, 74 matched team-gameweeks:

| FPL field | vs shots | vs SoT | vs real xG | vs big chances | vs box touches |
|---|---|---|---|---|---|
| `expected_goals` | **+0.751** | +0.612 | **+0.997** | **+0.807** | +0.584 |
| `threat` | +0.633 | +0.501 | +0.649 | +0.394 | +0.607 |
| `expected_assists` | +0.538 | +0.451 | +0.649 | +0.506 | **+0.675** |
| `creativity` | +0.569 | +0.330 | +0.518 | +0.224 | +0.526 |

**`r = +0.997` against the feed's own xG: it is literally the same Opta data.** And FPL xG
tracks real shot volume (+0.751) *better than* `threat` does (+0.633).

So Rule 36's shot-difference result is a finding about the **historical** file, which has no
xG. Where xG exists — 2026/27 onward, per player, already on disk, refreshed weekly — it is
strictly better than a raw shot count, because it weights chance quality instead of counting
a 30-yard hopeful the same as a tap-in.

**The model change needs no new data source.** Team shots for the historical fit, player and
team xG for the live season, both already collected.

API-Football still adds what FPL genuinely lacks — per-player raw shots, key passes, dribbles,
duels, touches in box — which matters for refining *scorer* shares later. It is an
enhancement, not a prerequisite. `apifootball.py` stays, unwired, until it is needed.

## Rule 41 — evidence is not likelihood weight, and shrinkage must not have a cliff

Found by an independent audit (Codex, 2026-09-22) and reproduced here before changing anything.

### Bug 1 — the evidence count was inflated 5.87x

`dc.fit()` divides the recency weights by their own mean so the optimiser sees weights
averaging 1. That is correct for the likelihood and meaningless as a count — and the same
normalised weights were then summed as `weighted_matches`:

```
normalisation multiplier  5.8685x        (audit reported 5.868478968011276 — exact match)

team        real matches   measured as   shrink weight
Hull                   5         28.47           0.655
Coventry               5         28.47           0.655
Arsenal              304        303.76           0.953
```

So a promoted club with **five** games was treated as having **28** and kept **65.5%** of its
fitted rating where the rule intends ~24%. The guardrail was running about **2.7x weaker than
designed**, and it scaled with the window — a longer history would have weakened it further.

Fixed by measuring evidence on the **raw, unnormalised** weights, which are scale-invariant.
`kish_ess` (Kish effective sample size) and `raw_matches` are now reported alongside. Hull's
five games measure 4.85 weighted / 5.00 ESS.

### Bug 2 — a 27-point discontinuity at an arbitrary threshold

`apply_cold_start` skipped any club at or above `PROVISIONAL_N`. A club at 39.9 evidence kept
**72.7%** of its rating; at 40.0 it kept **100%**. One ordinary result could move a club across
that line and jolt its price.

Shrinkage is now continuous — the same curve rescaled to reach exactly 1.0 at the threshold:

```
w(n) = [n/(n+K)] / [N/(N+K)]  for n < N,  else 1.0

n:     0     1     2     5    10    15    20    30    39  39.9    40   100
w:  0.00  0.09  0.16  0.34  0.55  0.69  0.79  0.92  0.99  0.999  1.00  1.00
```

The step at the threshold is now **0.001**, was **0.273**. Established clubs are untouched by
construction.

### Validation — passes the gate, and is NOT an accuracy claim

Walk-forward, refitting before every matchday exactly as Rule 1 does live, 223 matchdays
(2024-08-16 .. 2026-05-24), 760 predictions:

| | n | RPS |
|---|---|---|
| old (cliff, inflated evidence) | 760 | 0.2068 |
| **new (continuous, raw evidence)** | 760 | **0.2065** |

Difference +0.00027, **t = +1.20 clustered by matchday — not significant**. On thin-data
fixtures only (n=209): 0.1820 -> 0.1810, +0.00100.

It does not degrade, which is the bar for a correctness fix. It is **not** an accuracy
improvement and must not be described as one — the original K sweep found t=0.83 and
correcting the scale does not change that. What it fixes is a guardrail that was
quantifiably weaker than its own documentation claimed.

**Live effect:** provisional clubs went from 2 (Coventry, Hull) to 5, adding Ipswich, Leeds
and Sunderland — yo-yo clubs whose evidence genuinely is thin inside an 8-year window once it
is measured honestly.

## Rule 42 — a prediction made at or after kick-off is not a prediction

Audit finding §2, reproduced before changing anything.

`record_ledger` had **no kick-off guard at all** — it never compared `pred_at` to kick-off, and
it could not have: kick-off was stored as `'Fri 21 Aug 19:00'`, a display string with no year
and no timezone. A fixture first seen after full time was therefore stamped `pred_at = now`,
graded in the same build, and scored as a forecast. The audit's synthetic case returned
**Brier 0.0002** — a near-perfect "prediction" of a result already known.

**No live row was affected.** All 50 settled rows were predicted before the season started and
none shares a day between `pred_at` and `graded`; the audit's own `pred_at_late_settled: 0`
agrees. This was a latent path, not damage already done — worth stating plainly, because
"reproduced a case where…" reads worse than the data supports.

The irony is that `council_ledger.py` has had this guard since it was written, because
`player_ledger.py` once locked 485 rows a day after the gameweek. The main ledger never got it.

Now:

- **`kickoff_utc`** stores the absolute ISO timestamp alongside the display string, and
  **follows a reschedule** rather than only backfilling once.
- A first sighting at or after kick-off is written but stamped **`late=1`**, and late rows are
  **excluded from the settled scorecard**.
- Closing numbers freeze on the **clock**, not on feed status — a feed slow to flip `live`
  could otherwise let a closing number move after kick-off.
- The same guard now covers **props**, which had none.
- Migration is idempotent: 380/380 rows backfilled, 0 flagged late, all 50 settled preserved.

### Two real bugs my own tests caught while writing this

1. **The freeze landed on the wrong function.** `started = ... or after_ko` matched first in
   `record_props_ledger`, leaving `record_ledger` unguarded — and leaving a **latent
   `NameError`**, since `after_ko` was never defined there. It had not fired only because `or`
   short-circuits when a fixture is finished or live. Both functions now compute their own.
2. **`kickoff_utc` did not follow a reschedule.** The backfill was `if not rec.get(...)`, so a
   TV pick that moved a kick-off left a stale timestamp — precisely the value the late check
   depends on.

Tests (`test_ledger_guard.py`, 21 checks) cover before / at / after kick-off, opening
immutability, closing freeze, reschedule, repeated builds, timezone handling, a missing `utc`,
and assert the real ledger is byte-identical afterwards. They run against temporary copies.

## Rule 43 — "confidence" was a data-quality score, and the edge labels implied a bet

Audit finding §4.

The number shown as **confidence** starts at 100 and subtracts hand-chosen penalties: −50 for
a newly-promoted club, −10 for stale team news, −6 for no market line, −8 for a soft one. It
is not a calibrated probability, is not derived from the model's own uncertainty, and says
nothing about how likely a forecast is to be right. It is a **reliability-of-inputs**
indicator and is now named and presented as one (`reliability`, `reliability_tier`; the old
keys stay for compatibility).

Edge grades said **actionable / watch**. This desk has never demonstrated an edge — blending
toward the closing line improved the score at *every* weight over 1,893 matches, and every
apparent profit collapsed once its two luckiest tickets were removed. Grades now describe the
**size of the disagreement**: `wide` / `watch` / `low`, labelled "Wide gap vs market",
"Moderate gap", "Small gap".

The audit asked to keep the not-betting-advice statement visible. **There wasn't one** — it
existed only in `predict.py`'s CLI footer, not on the dashboard. A standing notice now sits
above the footer on every page, naming the 1,893-match result so the claim is checkable.

## Rule 44 — a source declares what it expected, what it got, and how old it is

Audit finding §5, reproduced: 50 settled fixtures, 50 rows in the per-match store, **38** in
the rich team-stat store. Twelve graded fixtures had no xG or shot data, and nothing compared
any store's row count to what the season should contain — a feed that quietly stopped updating
looked identical to a current one.

`check_source()` now records rows, expected rows, percentage, freshness and a note for every
store, and `source_health` is published in the payload and rendered on the desk when anything
is short. A source marked **critical** (the fixture feed) **fails the build** rather than
publish a table that would look complete.

Current state:

```
Rich team stats (xG, shots)   38/50   76.0%   thin
Fixture feed                 380/380 100.0%   ok
Per-match team stats          50/50  100.0%   ok
Strength index clubs          20/20  100.0%   ok
```

My first version of this check reported `25/50` for per-match stats. `fixture` is already the
match id and there is one row per team, so the distinct count *is* the fixture count — halving
it again invented a second gap. Fixed before shipping, and worth recording: a completeness
checker that miscounts is worse than none, because it cries wolf.

## Rule 45 — two model experiments, both REJECTED at the gate

Audit findings §8 (global scoring intercept) and §9 (chance-quality information). Both were
built, both were tested on an outer chronological holdout, and neither ships.

### §8 — a fitted global scoring intercept

The model centres attack and defence (`a -= a.mean()`, `d -= d.mean()`), so the overall
scoring level is not identified inside the likelihood; `home_adv` absorbs the home/away split
and a constant `AWAY_CAL = 1.08` is multiplied onto away goals afterwards. Structurally
untidy. The experiment fits an explicit global term `g` instead and drops the constant.

Outer holdout, 223 matchdays (2024-08-16 .. 2026-05-24), 760 predictions:

| | n | RPS | Brier | log loss | home bias | away bias | total bias |
|---|---|---|---|---|---|---|---|
| **current** | 760 | **0.2063** | **0.6034** | **1.0075** | +0.062 | **+0.050** | **+0.112** |
| intercept | 760 | 0.2071 | 0.6054 | 1.0105 | +0.058 | +0.129 | +0.187 |

RPS difference −0.00080, **t = −1.55, not significant**.

**Rejected.** The gate was "improve, or be indistinguishable *while correcting a demonstrated
bias*". It is indistinguishable but it does not correct a bias — away-goal bias gets **worse**
(+0.050 → +0.129) and total-goal bias nearly doubles. `AWAY_CAL = 1.08` is inelegant and it is
also doing its job; being structurally cleaner is not a reason to ship a model that prices
away goals worse.

### §9 — chance quality

The audit's preferred form is causal, opponent-adjusted xG-for and xG-against. **That cannot
be tested here**: `team_match_history.csv` has an `xg` column and it is empty for all 19,760
rows — 26 seasons with zero xG coverage. Shot difference is the documented fallback, and the
audit is explicit that the rejected shots-on-target conversion proxy must not be restored.

`SHOT_BLEND` (Rule 37) blends shot-implied goals into the Poisson target. Re-run after Rule 41
changed the evidence scale, same 223-matchday holdout:

```
blend      n     Brier       RPS   logloss    vs 0.0   t (day)
 0.00    760    0.6034    0.2063    1.0075   +0.0000    0.00
 0.10    760    0.6026    0.2059    1.0065   +0.0008    1.87   <- best t
 0.20    760    0.6020    0.2056    1.0059   +0.0014    1.67
 0.40    760    0.6017    0.2054    1.0057   +0.0017    1.27
```

**Still rejected. `SHOT_BLEND` stays 0.0.** Every blend improves all three metrics, and none
reaches significance — and the t-statistic *falls* as the blend grows, meaning the larger
gains are the less consistent ones. Across three independent runs now (3 seasons: t=1.67;
2 seasons pre-Rule-41: t=1.99; 2 seasons post: t=1.87) it has never cleared the bar.

The underlying correlation result is real and unchanged — shot difference predicts the next
match's goal difference better than goal difference does, at every window, on 17–19k
observations. It just does not survive the translation into priced 1X2 probabilities, because
Dixon-Coles already compresses that information through a score matrix.

Both experiments are kept in the tree (`sweep_shotblend.py`, the intercept harness) so the
next person does not rebuild them to reach the same answer.

## Rule 46 — a benchmark that changes provider mid-season is not a benchmark

Audit finding §6. The claim to check was that Football-Data's Pinnacle prices "became
systematically stale after 2025-07-23". Checked against `.state/odds_raw` rather than taken
on faith, and the reproducible problem turned out to be different — and worse.

### What the data actually shows

Coverage of Pinnacle closing prices on played fixtures, per season:

```
season    played  PinnCl  AvgCl   PinnOpen
2018/19      380     380      0        380
2019/20      380     380    380        380
...          380     380    380        380
2024/25      380     380    380        380
2025/26      380     210    380        210   <- collapse
```

The Pinnacle feed stops dead: present for every fixture to 2026-01-08, absent for every
fixture from 2026-01-17 on. A clean date break with zero interleaving. Opening and closing
columns die together, so this is a dead upstream feed, not a book that stopped pricing games.
**The break is in January 2026, not July 2025 — the audit's date is wrong for this dataset.**

The old `pick_odds` walked a five-deep fallback chain per row. So halfway through 2025/26 the
"market" silently became a different market, and nothing recorded it. `backtest.py` then
printed `vs bookmaker closing line (Pinnacle)` over 170 rows that were not Pinnacle.

### The accuracy claim, which does NOT survive

On the 210 fixtures of 2025/26 where both exist, Pinnacle scores *worse* than the average
closing line — paired dBrier **+0.0027**, which reverses the sign it held in all six prior
seasons. Tempting. But cluster by matchday and it is t=+1.39; difference-in-differences
against the pooled 2019–2025 baseline (n=2280) is **+0.0029, 95% CI [−0.0010, +0.0067],
t=+1.46**. Not significant.

**So: degraded accuracy is suspected, not established, and is not claimed anywhere.** The
coverage collapse is the hard evidence and it is sufficient on its own.

### The fix

Provenance, not a hard-coded stale-date cutoff:

* `ingest_odds.py` records `provider`, `price_type`, `overround`, `collected_at`,
  `source_file` and `source_sha8` on every row. `quotes()` returns every provider that priced
  a fixture; `pick()` chooses visibly instead of falling through a chain. The runner-up is
  kept in `alt_*` so a second source can be checked without re-downloading.
* **Primary is now average closing (`AvgC`), not Pinnacle.** This deliberately gives up the
  nominally sharpest line. A provider that is complete across the whole window is worth more
  than one that vanishes mid-season: 380/380 every season from 2019/20. Only 2018/19, where
  `AvgC` does not exist at all, still uses Pinnacle — labelled, and in its own season.
* `collected_at` is the mtime of our cached download. Football-Data does not timestamp
  individual quotes, so it is an upper bound on when *we* observed the price, not when the
  book posted it. Documented as such rather than dressed up as a quote time.
* Both consumers filter to one provider and refuse an `odds.csv` with no provenance column.
* Ingest now defaults forward to the current season, so the benchmark cannot silently freeze.

### Model versus market, recalculated on matched fixtures

Walk-forward, `avg_closing` only, paired and clustered by season — fixtures within a season
share a fitted model, so treating them as independent understates the interval:

```
n = 2660 matched fixtures over 7 seasons     model      market
  RPS                                       0.2116     0.1968
  Brier                                     0.6030     0.5717
  logloss                                   1.0107     0.9639
  accuracy                                   50.6%      55.0%

  paired model - market (positive = model worse)
  RPS       +0.01488   95% CI [+0.01061, +0.01915]   t=+6.83
  Brier     +0.03131   95% CI [+0.02285, +0.03976]   t=+7.25
  logloss   +0.04682   95% CI [+0.03194, +0.06170]   t=+6.17
```

The market wins on every proper scoring rule by a margin no clustering can absorb. Matched
coverage also went from 210 Pinnacle + 170 average in 2025/26 to 380 average — the comparison
got both cleaner and larger. **No edge, stated in the page itself rather than in a footnote.**

### The dashboard no longer hard-codes its own verdict

The Kalshi panel used to carry a frozen string, `RPS 0.2061 vs 0.1953`. Those numbers were
from an older build and did not match anything current. `marketCaveat()` now reads
`DATA.backtest.market` and writes the sentence from live figures, including the provider, the
matched n and the clustered CI — and phrases the verdict three ways, so if the model ever does
edge ahead the page says so without anyone remembering to update a literal.

## Rule 47 — one mangled character killed every panel on the site

Found while verifying Rule 46 in a browser, not by any test.

Commit `626cb71` (Rule 43/44) shipped this into `dashboard/index.html`:

```js
function renderNews();renderSourceHealth(){
```

The intended edit was to call `renderSourceHealth()` from the top of `renderNews()`. Instead
it merged two declarations into one invalid statement.

The page has **one** inline `<script>`. A single `SyntaxError` anywhere in it means the whole
script never executes — so `DATA` never loaded, no panel rendered, and every feature on the
site was dead. The build still succeeded. `dashboard.json` was still correct. All 561 tests
still passed. Nothing looked wrong from the command line.

This is almost certainly what "the github page looks like it did before we fixed it" was
describing, days before I found it.

**`dashboard/test_dashboard_html.py` now parses the page's JavaScript on every run**, with
JavaScriptCore (ships with macOS), and separately greps for `function name();` — the exact
shape of the mangle. Verified by reintroducing the bug: both checks fail, then pass again once
reverted. If the engine is missing the test SKIPs with a message saying so, so an absent
dependency is never mistaken for a pass.

The lesson is narrow and worth keeping: **a test suite that only imports Python can certify a
completely broken website.** Anything that ships a browser artefact needs one check that the
browser itself would have made.

## Rule 48 — the scorer model said "impossible" 14 times in two weeks, and graded a different model than it showed

Audit finding §7. Two defects, both reproduced before anything was changed.

### Defect 1 — half the league could not be predicted to score

`load_shares` set a player's share to `w_goals / sum(w_goals)` and dropped everyone with
`w_goals <= 0`. Measured on the 2026/27 squads:

```
287 of 614 squad players (46.7%) had share exactly 0
  of those, 129 had no Premier League minutes at all, and 22 were forwards
worst-hit clubs: Hull 78.6%, Coventry 75.8%, Sunderland 60.6%
```

Promoted clubs are hit hardest, which is the opposite of what you want: the squads the model
knows least about are the ones it speaks about most confidently. Across the two graded
gameweeks, **14 of the 47 players who actually scored had been assigned a probability of
exactly zero.** Brier treats that as a loss of 1.0. Log loss treats it as infinite, which is
the honest reading — the model asserted the event could not happen.

Concentration was the same failure from the other side. Hull's shares put 79.4% of the club's
goals on one striker, not because he is dominant but because every team-mate was zero. With
that striker marked out, the model kept team lambda unchanged and handed his 79% to whoever
was left: a midfielder went from 11.8% to 45.6% anytime, purely because a colleague was
injured.

### Defect 2 — the forward test graded a pipeline nobody could see

`player_ledger` computed its own `p_score = 1 - exp(-xg90 * xmin/90)` and its docstring
claimed this "grades the same pipeline the dashboard displays". It does not. The dashboard
displays `prem_scorer.match_scorers`, which is `1 - exp(-share * lambda)`. A third,
different share was used inside `simulate_fpl` for FPL points. **Three scorer numbers, one
codebase.** Over the graded gameweeks the ledger reported Brier 0.0395 while the figures
actually on screen scored 0.0445 — the forward test was flattering the desk by 13%.

Grading the displayed number needed a surname join, and that join is bad: 269 of 982 graded
rows (27.4%) had no squad-file match, and five of twenty clubs did not join at all because
the ledger says `Man Utd`/`Spurs`/`Hull City` where the squad file says `Man United`/
`Tottenham`/`Hull`. That is presumably why the shortcut was taken.

### The fix

* **A rate, not a goal count.** `player_rate` is a gamma-Poisson posterior: recency-weighted
  PL goals shrunk toward an empirical prior for the position, `(goals + K·prior)/(n90 + K)`.
  Priors are measured, not chosen — goals per 90 in a player's *first* PL season over
  2016-17..2025-26 (FWD 0.384, MID 0.143, DEF 0.047, GKP 0.000132, the last being one goal in
  683,955 minutes: small, but not impossible). `K = 10` ninety-minute appearances is a round
  shrinkage scale, not fitted to anything.
* **Minutes are expected minutes, not past minutes.** The first attempt scaled each player by
  his own historical PL minutes relative to his club's maximum. It looked reasonable and was
  badly wrong: Hull's Oliver McBurnie, a proven forward with only 197 weighted PL minutes
  after a spell outside the league, ranked *below* a team-mate who has never played in the
  Premier League at all. Having a little evidence scored worse than having none. An estimator
  must never do that, and there is now a test for it at three positions. Production passes
  real expected minutes from `fpl_minutes`; the library default is position-typical minutes.
* **One number, computed once.** `scorer_probs()` is the single source. The fixture card, the
  FPL projection and the ledger all read it, so what is displayed is by construction what is
  graded. `simulate_fpl.project_gw` captures it as `p_score_shown` at build time, where the
  FPL id and the scorer model's player name are both in hand — no grading-time join.
* **Blank is not zero.** A player the scorer model never priced stores `""`, not `0.0`. "We
  did not price him" and "we priced him at nothing" are different claims and are not scored
  alike. `TEAM_ALIAS`/`canon_team` fix the five-club mismatch.

### Validation — and what it does NOT establish

Both methods given the *same* pre-match expected minutes (the ledger's locked `xmin`) and the
same causal team lambda, so only the share formula differs:

```
                   Brier    logloss   E[scorers]  actual  zeros on goals  top-3 hits
GW4     current  0.04586    0.32682        23.3      26          8          13/26
        prior    0.04419    0.24063        25.0      26          4          13/26
GW5     current  0.04162    0.27366        23.4      21          6          10/21
(held)  prior    0.03786    0.26695        25.2      21          6          10/21
pooled  current  0.04371    0.29991        46.7      47         14          10/47
        prior    0.04099    0.25395        50.3      47         10          12/47

paired, clustered by club:
  GW5 Brier    +0.00376  95% CI [+0.00160, +0.00592]  t=+3.41   prior better
  pooled Brier +0.00273  95% CI [+0.00034, +0.00511]  t=+2.24   prior better
  pooled logloss +0.04596 95% CI [+0.00417, +0.08776] t=+2.16   prior better
```

**Read this carefully.** The sample is two gameweeks and 47 goals. More importantly, the
design was revised *after* seeing these numbers — the McBurnie inversion was found here — so
GW4 and GW5 are no longer untouched data. Before that revision the same comparison came out
indistinguishable on Brier at every split. **This is not a validated accuracy improvement,
and is not presented as one.** GW6 is already locked and will grade prospectively; that is
the test that counts.

What the change *does* establish, independent of sample size, is that the model no longer
asserts an impossibility 14 times in two gameweeks. That is a correctness fix, and it is the
reason to ship it. The same standard as Rule 41: fixing a defect is not an accuracy claim.

Note the honest cost: expected scorers moved from 46.7 (against 47 actual, near-perfect) to
50.3, a mild over-prediction. `THETA` is the lever if that persists over a real sample. It has
not been touched, because tuning it on two gameweeks would be exactly the mistake this file
keeps warning about.

### The 10 remaining zeros

Four of the fourteen were fixed by the prior. The other ten were never a prior problem: those
players are absent from the squad file entirely, or their FPL `web_name` is not a surname at
all (`Bruno G.`, `Enzo`, `Andrés`). Doing the join at build time removes the whole class of
failure for every future row. Historical rows keep a blank `p_score_shown` and are excluded
from that metric rather than backfilled — reconstructing a displayed number after the fact is
retrodiction, and Rule 42 exists precisely to stop that.

## Rule 49 — the evidence page was evidence for a model nobody was running

Audit finding §1. There were **two** Dixon-Coles implementations, and they had drifted.

`prem_dixon_coles.fit/predict` makes the predictions the site displays. `validate.fit_dc/
probs` — a separate copy — produced `backtest.json`, the page the site introduces as "the
evidence behind every edge" and links from every edge signal. They differed in five ways:

```
                        production          validate.py (published the evidence)
  decay_span            3.0                 4.0
  ridge                 8.0                 2.0
  AWAY_CAL              1.08                not applied at all
  cold-start prior      calibrated promoted bottom-3 mean of attack+defense
  supremacy blend       0.75 / 0.25         none — Dixon-Coles only
```

`build_backtest.py` added a third partial copy on top, reimplementing the lambda/mu
arithmetic inline.

The detail that makes this more than an oversight: production's own comment reads
*"span/ridge chosen by out-of-sample sweep in validate.py (2016-26): span3+ridge8 gave RPS
0.2056 vs the old span4+ridge2 (0.2061)"*. The sweep ran, production moved to the winner,
and validate's defaults stayed on the loser — which then kept publishing the evidence. The
sweep's own report labelled `span 4.0` and `ridge 2.0` as `<- SHIPPED` for months after they
were not.

### What the drift actually cost

Measured over 3,800 fixtures and 10 seasons, adding each divergence one at a time:

```
configuration                         RPS    Brier   logloss     acc  home bias  away bias
PUBLISHED  (validate defaults)     0.2061   0.5894   0.9904   52.1%    -0.0313    -0.0884
  + production decay_span 3.0      0.2059   0.5891   0.9903   52.5%    -0.0312    -0.0724
  + production ridge 8.0           0.2056   0.5884   0.9888   52.5%    -0.0296    -0.0955
  + production AWAY_CAL 1.08       0.2057   0.5886   0.9892   52.8%    -0.0296    -0.0008
```

On the headline the drift is worth 0.0004 RPS — nearly nothing. On **away-goal bias it is
worth a factor of 100**: the page reported −0.0884 for a model whose real bias is −0.0008.
`AWAY_CAL` exists for exactly that, and the published calibration chart was of a model that
did not have it. A reader inspecting "predicted versus actual goals" to decide whether to
trust the desk was reading a diagnostic of the wrong model.

### The fix

`forecast.py` is now the only pipeline. It holds the fit, the window/decay/ridge settings,
the away calibration, the promoted-club shrinkage, the 75/25 blend, and the probability
normalisation and rounding — everything §1 requires to be identical. Production and every
backtest import it.

* `validate.fit_dc`, `validate.probs` and `validate._pois` are **deleted**, not deprecated.
  `build_backtest.walk_with_goals` no longer computes anything; it calls `V.walk_forward`.
  `build_dashboard` no longer blends by hand or carries its own cold start — it re-exports
  forecast's, so `B.apply_cold_start is F.apply_cold_start` is literally true and tested.
* Hyperparameters are now arguments to the production `dc.fit`, defaulting to the deployed
  constants. Sweeps can still vary them; nothing can silently run a different model. The
  sweep's `<- SHIPPED` marker is computed from `dc.DECAY_SPAN`/`dc.RIDGE` instead of typed
  in, so it cannot go stale again.
* The evidence page's model label is **derived from the rows**, not hard-coded. If any
  fixture fails to blend, the label says how many rather than claiming the deployed
  forecast. Every walk-forward row carries a `blended` flag for the same reason.

### The numbers moved, and the model did not

```
metric      published before   now (deployed pipeline)
  RPS               0.2061            0.2022
  logloss           0.9904            0.9777
  Brier             0.5894            0.5814
  accuracy           52.1%             53.3%
  goals          —                    2.88 predicted vs 2.83 actual
  vs market      +0.01488 RPS         +0.00952 RPS  [+0.00659, +0.01246]
```

**Read that carefully: nothing about the forecast changed.** Not one constant, not one
weight. The deployed model was always this good; the page was under-reporting it by
measuring a worse model and calling the result evidence. Reporting these as an improvement
would be the same error in the opposite direction.

The market conclusion is unchanged and now measured against the right model: the gap
narrows from +0.01488 to +0.00952 RPS, and the 95% interval [+0.00659, +0.01246] still
excludes zero comfortably. **Still no edge.**

### What this does not fix

The audit also asks for nested chronological validation — hyperparameters chosen inside an
earlier period and evaluated on a later outer holdout. That is not done. `span3/ridge8` was
selected by a sweep over 2016-26 and the headline above is reported on those same seasons,
so the headline is mildly optimistic by an unmeasured amount. The honest reading of
`backtest.json` today is *"strictly walk-forward per season, but two hyperparameters were
chosen with knowledge of the whole window."* Stated here rather than buried, and left as the
next piece of work.

## Rule 50 — the Council must state its own sample size, every time it speaks

Audit finding §10. The Council was already display-only (Rule 38) and tested to be so: it
cannot move a probability, a reliability tier, an edge label or a prop price. That half was
already right.

What was missing is the other half of §10: *"Clearly show its sample size and ungraded
status."* The panel named four analysts, showed their individual probability splits, a
consensus score and a chairman's verdict — and nowhere said that the whole thing rests on
**three** graded forecasts. A panel that presents like an investment committee reads as
authority no matter what the disclaimer says. The only honest counterweight is the count,
printed beside the numbers, every time.

`councilRecord()` now renders above every Council panel:

```
Record: 3 graded forecasts. RPS 0.2043 against the statistical model's 0.1903 on the
same fixtures — the Council is behind, and the market's 0.1749 on the 2 of those that
were priced. This is far too small a sample to mean anything — at this size the
ordering would change on a single result.
```

It comes from `council_ledger.summary()`, which already excluded post-kickoff rows and
already averaged the market over only the fixtures that had a price — the denominator care
from Rule 33. With nothing graded it says so outright rather than rendering blank, because
an absent record and a good record look identical if you print neither.

The Council is currently **behind** the plain statistical model on all three graded
fixtures. That is not a finding either; it is three matches. Both statements are on the
page for the same reason.

### Two frozen figures removed while checking this

The "not betting advice" notice asserted the no-edge result was *"measured out-of-sample
over 1,893 matches"*, and the analyst chatbot's brief told the assistant the same number as
fact. The current comparison is 2,660 fixtures. The count had been stale through several
changes of window and provider, and the chatbot would have repeated it to anyone who asked.
Both now read `DATA.backtest.market` at render time, and the chatbot's line refuses to state
a sample size at all when no graded comparison is loaded rather than guessing.

That is the third frozen number found in this page in two days (Rule 46's `RPS 0.2061 vs
0.1953`, Rule 49's `<- SHIPPED` sweep labels, and this). The pattern is worth naming: **a
number typed into a template is a claim that nothing will ever re-check.** Anything the page
asserts about its own evidence should be read from the evidence.

## Rule 51 — "Arsenal|Chelsea" is not a key, and a forecast should say what produced it

Audit finding §2, the two requirements left over when Rule 42 closed the kickoff hole.

### The key

Ledger rows were keyed `home|away`. Arsenal play Chelsea every season, so next August the
2027/28 fixture would hash to the same key as this season's, find it already present, and be
skipped as "already locked" — silently, with no error and no new row. The ledger currently
holds exactly one season (380 rows), so **nothing has been lost yet**. This is a latent bug
fixed before it fires rather than discovered afterwards from a season of missing forecasts.

Keys are now `season|#provider_fixture_id`, falling back to `season|home|away` when the feed
gives no id. The provider id is preferred because it survives the two things the name pair
does not: a club renaming, and a fixture moving date for a TV pick.

Migration is idempotent, leaves every forecast, timestamp and grade untouched, and writes
`ledger.csv.pre-rule51.bak` once before the first pass. Verified on a copy: 380 rows in, 380
out, zero non-key fields altered, second pass a no-op.

**One trap worth recording.** The migration can only key by name, because old rows have no
`fixture_id`. The next build *does* know the id, computes `2026/27|#5795363`, misses the
migrated `2026/27|Arsenal|Coventry`, and locks a second row for every fixture in the league —
all 380 of them stamped `pred_at=now`, every one a retrodiction. The writer therefore looks
for the legacy key before it concludes a fixture is new, adopts that row and rekeys it in
place. Found by testing the migration rather than by reading it.

### The provenance

Every forecast now stores what produced it:

```
code_commit      5006b66+dirty      short git rev; +dirty when the tree has edits, because
                                    a forecast from an edited tree is not reproducible
model_config     dc:w8,b8,s3,r8,away1.08,blend0.75/0.25,cold15/40
training_cutoff  2026-09-01         the fit saw nothing on or after this date
data_version     2026-05-24:3010    last training match : matches used
```

Without this, a row locked before a settings change is indistinguishable from one locked
after, and the two get averaged into a single "forward test" as though they came from the
same model. Rule 49 is the reason this matters concretely: the evidence layer ran a
different configuration from production for months and nothing in the data said so. These
four strings are what would have said so.

They are stamped on the opening lock and only ever `setdefault`-ed afterwards, so a locked
row keeps the provenance it was born with. `+dirty` is not cosmetic — it is the difference
between "this commit reproduces this number" and "something close to this commit might".

## Rule 48a — correction: a player the minutes map does not list is not a starter

Caught by the user on the live desk, not by any test: **Brighton's most likely scorer was
published as Mark O'Mahony at 20%, and he is not in Brighton's FPL squad at all.**

He was not alone. Across GW6 the published top-three included Arsenal's Ismeal Kabia (0 PL
minutes), Man United's Ethan Wheatley (1.6 weighted minutes), Everton's Martin Sherif,
Hull's Hugh Parker, Tottenham's Veliz / Donley / Lankshear, and Sunderland's Abdullahi and
Semedo. Youth and loanees, ranked above the actual forwards.

### Two of my own changes compounding

**Rule 48 made them eligible.** Before it, a player with no Premier League goals had share
exactly 0 and could never be listed. Giving everyone a defensible prior was right — but it
made 103 squad-file players visible who had been silently invisible.

**The minutes fallback then made them starters.** `scorer_probs` read:

```python
if minutes is not None and k in minutes:
    m = minutes[k] / 90.0
elif avail:
    m = float(avail.get(k, 1.0))     # <- default 1.0
```

A player *missing* from the minutes map fell through to `avail`'s default of **1.0 — a full
ninety minutes**, the strongest weight available. FPL lists every player registered to a
club's squad, so absence from that map is evidence a player is out on loan, sold or
unregistered. The code treated it as evidence he was nailed on.

Neither change is wrong alone. Together they published a striker who is not at the club as
its likeliest scorer.

### The fix

Absence from the map now means zero expected minutes — but only when the map actually
covers that club. If a club has no entries at all (a feed hiccup, a club FPL has not
published), the map is uninformative *there* and the old `avail` path still applies, so a
partial feed degrades instead of wiping out twenty squads.

Before and after, same build:

```
Brighton   before:  Mark O'Mahony 20%, Charalampos Kostoulas 19%, Georginio Rutter 12%
           after :  Charalampos Kostoulas 35%, Diego Gómez 22%, Yasin Ayari 17%
Arsenal    before:  Saka 31%, Havertz 30%, Ismeal Kabia 19%
           after :  Saka 36%, Havertz 35%, Ødegaard 22%
Man United before:  Mbeumo 23%, Ethan Wheatley 22%, Cunha 19%
           after :  Mbeumo 34%, Cunha 28%, Bruno Fernandes 24%
```

### What it did not reach

Nothing wrong was graded. `p_score_shown` is populated on **0** ledger rows: GW6 locked on
2026-09-20, before Rule 48 existed, and Rule 5 refuses to restate a locked row. The bad
numbers were displayed and never entered the forward test. GW7 will be the first gameweek
to carry a graded displayed-scorer probability, and it carries the corrected one.

### The test that should have existed

Unit tests covered the minutes weighting and passed, because they only ever supplied maps
that contained the players being tested. The real failure mode was a player the map *did
not mention*, which no test constructed.

There is now an end-to-end invariant over the built payload: **every published scorer must
appear in a club's FPL squad** — 1,980 checked, 0 failures. That is the check that would
have caught this on the desk rather than leaving it for a reader to notice.

Worth stating plainly: this is the third time in this file that a *default* has caused the
bug. `avail.get(k, 1.0)`, `_f(v, 0.0)` reading a blank as a real zero (Rule 34), and the
broad `except` that turned an UnboundLocalError into a silently missing feature. **A default
is an assertion about the unobserved case, and it is usually the optimistic one.**

## Rule 48b — a surname is not an identifier

Caught by the user, again on the live desk: **David Datro Fofana was published as Chelsea's
second-likeliest scorer at 26%, and he has not been at the club for years.**

Rule 48a was not the cause. He passed the "is he playing" check with a real player's minutes.

### The collision

```
FPL lists at Chelsea:        Fofana            DEF   312 min
Our squad file has:          Wesley Fofana     DEF
                             David Datro Fofana FWD
```

The minutes map was keyed `(club, surname)`. Both squad entries collapse to
`("Chelsea", "fofana")`, so the forward inherited the defender's expected minutes, cleared
every guard, and was priced with the full forward prior. Hull's goalkeeper Dillon Phillips
reached Man City's Kalvin Phillips by the same route — which is why the squad file lists a
Hull keeper with `prior_pl_team = Man City`.

Four clubs have a shared surname on our side, four on FPL's. Small, and each one publishes a
player who is not there.

### The fix

`_minutes_for()` resolves position first, and accepts a bare surname **only when it is
unique on both sides**:

1. `(club, surname, position)` — exact, when the feed gives a position.
2. `(club, surname)` — present only when the surname belongs to exactly one FPL player at
   that club, *and* to exactly one player in our squad file.
3. Otherwise `None`, which Rule 48a's guard reads as "not playing".

Refusing to resolve is the safe direction. A name we cannot pin to a person should not be
published as a likely scorer.

```
Chelsea before:  Cole Palmer 27%, David Datro Fofana 24%, Morgan Rogers 20%
        after :  Cole Palmer 35%, Morgan Rogers 26%, Danny Welbeck 21%
```

### A position mismatch is NOT a namesake

The first version of the end-to-end test required a published scorer's position to match
FPL's. It flagged **165** players — Ipswich's Emersonn (our MID, FPL FWD), Sunderland's
Meunier (our MID, FPL DEF), Tottenham's Marmoush (our MID, FPL FWD). All the same people;
FPL classifies for fantasy scoring, not for the pitch. The test was wrong, not the data.

The invariant that holds is **resolvability**: every published scorer must resolve to real
expected minutes. 1,980 checked, 0 failures. That is the property the fix actually
guarantees, and it does not depend on two sources agreeing about what a midfielder is.

### The pattern, now three deep

Rule 48 said a default is an assertion about the unobserved case. This one is narrower and
worse: **a join key that is not unique is an assertion that two people are one person.**
`(club, surname)` looked like an identifier, was used as one everywhere in this pipeline,
and quietly merged a defender with a forward, a goalkeeper with a midfielder. Every join in
this repo that keys on a name should be assumed to be doing this until checked.

## Rule 52 — a player projection locked 20 days out is not a deadline forecast

Matchweek 6 review. The player layer got visibly worse and it was not the model.

```
         start Brier   minutes MAE   scorer Brier   locked
  GW5        0.0945          15.9         0.0387    4 days before kickoff
  GW6        0.1363          18.8         0.0622    20 days before kickoff
```

Start-probability calibration shows where it went:

```
  band        GW5 gap    GW6 gap
  10-25%        +1.2pp    +15.2pp
  75-90%        +2.8pp     -7.9pp
  90-101%       -3.6pp    -10.8pp
```

The 90%+ band is **10.8 points over-confident** in GW6 against 3.6 in GW5. That is exactly
what a three-week-old forecast looks like: Isak and Gakpo were nailed-on starters when the
row was written and were both ruled out before kickoff.

### Why it locked so early, and why that will recur

`record()` locks on the first build that sees a gameweek as active. GW5 finished on
2026-09-20, the desk built that evening, `active_gw` became 6 — and GW6 did not kick off
until 2026-10-10 because of an international break. **Over any break this is the normal
case, not an accident.**

The deeper problem is that the desk *displays* the latest projections and *graded* the
20-day-old ones. That is the same error as Rule 48 — graded is not displayed — in the time
dimension rather than the pipeline dimension.

### The fix

The player ledger now keeps both, exactly as `record_ledger` has always done for match
forecasts:

* `p_start` / `xmin` / `proj` / `p_score_shown` — the **opening** lock, written once and
  never restated. The strict three-weeks-out test.
* `close_*` — refreshed on every build until the gameweek's first kickoff, then frozen. The
  deadline forecast, which is what the desk actually showed.
* Graded separately: `brier_start_close`, `ae_minutes_close`, `err_points_close`, blank on
  rows written before this rule so they stay out of the averages.
* `close_at` moves only when a number moves. Re-stamping every row on every build is what
  caused the ledger churn and CI push race of Rule 29.
* `summary()` reports `lead_days` per gameweek, so the opening/closing gap can be read
  against how early the lock happened.

GW7 is the first gameweek carrying both. Until it grades, the gap is undemonstrated — the
987 graded rows all predate this and report `n_closing = 0`, which is correct.

### What MW6 did NOT justify

Three candidate tweaks were tested and all three fail:

| Candidate | Result |
|---|---|
| Draws under-predicted (25.6% predicted, 31.7% actual) | **z = +1.08.** Noise. And a draw correction was already rejected on 3,800 fixtures at t=−0.86. Sixty fixtures cannot overturn that. |
| Promoted clubs beat their prices | model −book +0.0081 on 28 such fixtures, **t = +0.55** |
| Goal totals drifting | 2.95 actual against 2.88 predicted over 60 fixtures |

The 25–50% start band is under-predicted in **both** gameweeks (+22.0pp, +13.9pp) on 67
rows. That is the one signal that is not obviously lock-timing, and it is not actioned:
n=67 across two gameweeks is not a basis for retuning a minutes model. Flagged to re-check
once GW7–GW9 have graded with closing values.

### The season-to-date number that looks better than it is

Model closing against the bookmaker over 60 fixtures: **+0.00148 RPS, 95% CI
[−0.00901, +0.01197], t = +0.28** clustered by gameweek. Indistinguishable.

It would be easy to present that as the model having caught up with the market. It is not.
Six clusters give an interval ±0.010 wide, and the 10-season walk-forward's +0.0095 gap sits
*inside* it. The honest reading is that sixty fixtures cannot detect a gap that size — the
result is consistent with the backtest, not evidence against it.

## Rule 53 — a FotMob id is not an ESPN id

When fixtures moved to FotMob (Rule 25), every fixture's `id` became a FotMob match id. Three
callers kept handing that id to ESPN's box-score endpoint, which has never heard of it:

```
espn_match_stats('5795363')    -> empty            (FotMob id)
espn_match_stats('401879301')  -> 28 stats         (ESPN id, the same match)
```

The odds overlay hit exactly this when the switch happened and was fixed by matching on date
and teams. These three were never touched, and between them they broke everything ESPN's box
score feeds:

| Consumer | Symptom |
|---|---|
| corners model fold-in | `+0 from this season` — rated on 2025-26 corners only |
| per-card actual corners | blank, so team-corners props could not settle |
| `team_stats.py` | 19 columns empty in all 138 rows of `team_match_2026_27.csv` |

Team-corners props stopped grading mid-GW4 — 56 locked across GW5–7, none settled. The README
names team corners as one of the places the model genuinely helps, and from mid-September
that claim had no new evidence behind it.

**Rule 44 did not see it.** Source health reported the box-score store as `69/69 — 100% ok`,
because it counts rows. A file whose rows are all present and whose fields are all empty
passes as complete. That blind spot is not fixed here.

### The fix

`feeds.espn_ids_for(events)` translates every finished fixture's id to ESPN's, matching on
the **ordered** (home, away) pair. Each fixture is played once at each ground in a season, so
the pair is unique, and a rescheduled game still matches even if its date moved. Each
fixture's own day is fetched first, then the day either side for anything unmatched. Past days
are cached for good — an ESPN event id is fixed when the fixture is scheduled. On the real
season: **70 of 70 mapped, 70 of 70 box scores returned with corners.**

`espn_match_stats` now refuses a missing id rather than requesting `?event=None` — and it was
worth guarding, because the endpoint caches whatever comes back for ~69 days, so every
FotMob-id call had been quietly storing an empty box score.

### The backfill

Settlement already held the stuck props as "corners not yet known — try next build", so the
first build after the fix graded them:

```
corners model         +0  ->  +70 from this season
team-corners props    36  ->  98 settled   (62 newly graded, 0 locked fields altered)
team_match_2026_27    19 empty columns  ->  140/140 on every box-score field
```

### What it did NOT show

The GW5–7 props were locked by the stale model, so grading them measures what was actually
published — and it gives a rough before/after:

```
GW2-4  model HAD this season's corners   n=42  vs Kalshi +0.00293  (t=+0.13, n=31)
GW5-7  model on LAST season only          n=56  vs Kalshi -0.02100  (t=-0.98, n=22)
all                                       n=98  expected 47.4, hit 46 (z=-0.30)
                                                vs Kalshi -0.00700  (t=-0.45, n=53)
```

**There is no evidence current-season corners made the model more accurate.** The stale
window actually scored slightly better, and neither difference is close to significant on two
dozen markets with different fixtures in each window. The fix restores a running forward test
and current inputs. It is not an accuracy claim.

### Still open

* Rule 44 checks rows, not fields — the blind spot that hid this.
* `fotmob.py` rewrites its CSV each run rather than refusing to shrink it, so a partial
  FotMob response would overwrite good rows. Git history is the only safety net today.
* The raw FotMob responses in `dashboard/.cache/` are gitignored and exist only on this
  machine.

## Rule 54 — a season simulator that knows every club's rating exactly is lying

`season_sim.py` simulates the rest of a season on the deployed model. Every remaining fixture
gets the score matrix the desk would publish — same fit, same `AWAY_CAL`, same rho correction,
same promoted-club shrinkage, verified identical to `dc.score_matrix` to 0.0 — a scoreline is
drawn, and the table is ranked on points, goal difference, then goals scored.

The standard version holds every rating fixed for the whole simulated season. That treats each
club's strength as exactly known, when it is estimated from a few dozen matches and drifts with
injuries and form. So each block of 100 simulated seasons draws its own ratings: attack and
defence each perturbed by N(0, sigma).

### sigma was chosen on old seasons and tested on new ones

For each of the last ten seasons: stop after 70 matches, fit only on what came before, simulate
the remaining 310, compare with what happened. sigma selected by CRPS on 2016-17..2020-21 only:

```
 sigma    CRPS  cov50  cov80  cov95
  0.00   4.677   0.46   0.69   0.91
  0.10   4.632   0.51   0.73   0.96   <- selected
  0.15   4.636   0.55   0.82   0.97
  0.20   4.678   0.61   0.88   0.99
```

Then, untouched, on 2021-22..2025-26:

```
                           CRPS  cov50  cov80  cov95   Brier title  top4   releg
fixed ratings (0.00)      6.181   0.39   0.57   0.80        0.0184  0.0923  0.0716
selected (0.10)           6.103   0.37   0.63   0.88        0.0195  0.0893  0.0724
target coverage                   0.50   0.80   0.95
base-rate Brier                                             0.0475  0.1600  0.1275
```

**Fixed ratings are badly overconfident.** Their 80% points range caught the real final total
57% of the time; their 95% range, 80%. Rating noise improves CRPS and coverage — and still
under-covers, because the recent seasons were more volatile than the ones sigma was chosen on.

It is not widened further by looking at the holdout. That would be tuning on the test set. The
consequence is stated instead: **read the simulator's 80% ranges as roughly two-in-three, and
its 95% ranges as roughly nine-in-ten.** The title, top-4 and relegation probabilities are
well ahead of base rates either way.

### What it does not model

* **Named player absences.** Isak and Gakpo being out reaches the ratings only through results
  already played. There is no validated mapping from a player to a club rating.
* **The 75/25 supremacy blend.** A season needs scorelines, and the blend is defined on 1X2
  probabilities only, so the simulator runs on the Dixon-Coles matrix alone — in the live run
  and in the historical check alike, so the check measures what is actually run.
* **Promoted clubs are shrunk hard** toward the promoted-club prior, so they start the simulation
  rated as typical promoted sides however their first seven games went. That shrinkage is a
  guardrail (Rule 41, t=0.83), not a validated improvement, and it is the biggest single
  assumption behind the relegation numbers.

### Two bugs found writing it

* With nothing left to play, `np.array([])` defaults to float and cannot index — the simulator
  would have crashed on the final day of the season. Fixed and tested.
* A test added the same 0.1 to every attack and every defence and expected the matrices to
  change. They cannot: the shift cancels in `attack_home − defence_away`. That is the model's
  identifiability, so the test now asserts it as a property.

## Rule 55 — a provider id is not a fixture, so a feed change must not open a second ledger

Rule 51 keyed the ledger `season|#provider_fixture_id`, and Rule 53 already recorded that a
FotMob id is not an ESPN id. The two met on **2026-12-02**: FotMob stopped answering, the
fixture feed fell back to ESPN, and every one of the 380 fixtures arrived under a new id. The
writer looked for the new key, then for the name-only legacy key, found neither, and locked a
**second row for every fixture**. The ledger went from 380 rows to 760.

### What it did, measured on the ledger as of 2026-12-25

The headline scorecard was **not** double-counted, which I had wrongly told the user it might
be. For the 121 games already played, the second row was first seen after full time, so
Rule 42 marked it `late` and every score excluded it. The real damage was elsewhere:

* **The 39 games played since Dec 2 were graded on the wrong row.** The ESPN row's "opening"
  forecast was locked on Dec 2, not in July. Its closing number, Kalshi price and grade were
  right, but the strict long-range test lost its July forecast for every one of them.
* **259 July forecasts were orphaned.** Their FotMob rows stopped updating on Dec 2 and could
  never be graded.
* **Coventry v Ipswich (Dec 1, 20:00) was never graded.** It kicked off between the FotMob
  row's last update and the switch, so the forecast sat on one row and the result on another.
  The scorecard read 159 settled games, not 160.
* **"Kalshi tracked" read 196**, because 15 fixtures had prices on both rows. It is 181.

### The fix

1. **On load, one row per fixture.** `_collapse_duplicates` groups rows on (season, home,
   away), the one identity a league fixture keeps whatever the feed calls it. Each field
   group comes from the row that holds the honest value: the opening lock from the earliest
   on-time row, closing and Kalshi from the latest pre-kickoff stamp, the result from
   whichever row recorded it, and the key and id from the newest row. The merged row is then
   graded by `_grade_row`, the writer's own formula, now shared rather than inlined. Rows that
   disagree on the result are left alone and reported. A backup, `ledger.csv.pre-rule55.bak`,
   is written once and never overwritten. In CI that file is not committed (only `*.csv` is);
   the git history holds the pre-merge ledger anyway.
2. **In the writer, adopt before you lock.** When a fixture's key is new, the writer now looks
   for the same fixture under any other id and rekeys that row in place, before concluding
   the fixture is new. The next feed change rekeys 380 rows instead of adding 380.

### Verified on a copy of the real ledger

| | before | after |
|---|---|---|
| rows | 760 | 380 (one per fixture) |
| settled (scorecard) | 159 | 160, adding Coventry v Ipswich on its pre-kickoff numbers |
| grade, result or price changed on the 159 already settled | — | **0** |
| opening locks dated July | 380 of 760 rows | 380 of 380 |
| Brier model / Kalshi | 0.6146 / 0.6207 | 0.6137 / 0.6202 |
| Kalshi tracked | 196 | 181 |

A second pass is a no-op, and two replayed builds after the merge change 0 rows.
`test_ledger_dedupe.py` (23 checks) builds the Dec 2 pattern synthetically, because the real
ledger is cleaned on its first build and a copy of it would then test nothing.

## Rule 56 — FanDuel, as percentages beside the model, on a schedule

The user bets at FanDuel, whose props (shots on target, team corners, goalscorers) Kalshi does
not list. The Games tab now has a collapsed **FanDuel check** panel for the active matchweek.

### Where the prices come from

SharpAPI's REST API (`sharpapi.py`), free tier: FanDuel and DraftKings only, 12 requests a
minute, prices delayed 60 seconds. The key is read from `SHARPAPI_KEY` and nowhere else: a
GitHub Actions secret on the bot, an `export` in your own shell on the laptop. Without it the
panel says "not connected" and the build carries on.

A pull is 1 events call plus about 10 odds pages, spaced 5.5 s apart. It is skipped while the
cached pull (in `.cache/`, carried between bot runs by actions/cache) is under 6 hours old, so
even Saturday's nine scheduled builds cost at most four pulls. A 429 is honoured once
(Retry-After, capped at 65 s); 24 requests is a hard cap per pull.

### What it computes (`fanduel.py`)

For each price: FanDuel % (1 / decimal), the fair % with the margin removed where both sides
are quoted (result, totals, BTTS, team corners), the model %, and EV = model × decimal − 1.

| market | model |
|---|---|
| result, goals totals, BTTS | the Dixon-Coles score matrix, the same one behind every other panel |
| team corners | `prem_corners`, the existing team-corners model |
| goalscorer | `prem_scorer`, **recalibrated by position** on the graded player ledger: DEF ×0.33, MID ×0.62, FWD ×0.89 |
| shots on target | new, `player_props.py`, from ESPN per-player SOT + FPL minutes + the minutes model |

The shots-on-target model was validated walk-forward on GW8–16 before it was used (1+ SOT:
n = 2,745, predicted 21.9% vs actual 22.8%, Brier 0.145 vs 0.176 base rate). It has not yet
been tested against prices.

### Three short lists, not a price board

* **Best singles:** EV ≥ 3% and model ≥ 30%, at most two per match.
* **Most probable:** model ≥ 65% and not overpriced.
* **Best combos:** 2–3 legs from different matches paying 3x–5x. FanDuel multiplies
  cross-game legs, so the price is exact. Same-game parlays are repriced by FanDuel and are
  left out.

Shown with a flag but never ranked:
* a player rate built on under 700 minutes;
* anything more than 15 points from FanDuel's fair price, where the market usually knows
  something the model does not;
* an underdog the model rates more than 5 points above the market, because the model
  underrates favourites (over five seasons, 70%+ favourites won 78.5%; the model said 70.3%).

### Verified

An end-to-end build ran in a throwaway copy of the repo against real FanDuel prices pulled on
2026-12-26. All 99 rows were matched and priced, and the real ledgers were untouched.
`test_fanduel.py` has 40 offline checks covering no key, the cache, pacing, 429 handling, the
margin maths, flags and the page. The renderer was also executed in JavaScriptCore for all
three states.

## Rule 57 — your real free transfers, and the XI and captain for the squad you own

Found on GW17 deadline day, from the user's own screenshot of the FPL app.

* **The planner assumed 1 free transfer every week.** The user had 2 (no move in GW16), so the
  desk's best two-move plan (Enzo → Belloumi, Calafiori → Gabriel, +3.3 over three weeks) was
  shown at −0.7 after a −4 hit it would never have cost. `fpl_transfers.free_transfers` now
  replays the entry's FPL history: +1 a week, banked up to 5, none spent in a Wildcard or Free
  Hit week, minus any transfers already made for the coming week.
* **The Fantasy section never said who to start or captain in your own squad.** It listed
  transfers only. `fpl_transfers.lineup` now picks the XI (any legal shape), captain, vice and
  bench order for the squad after the recommended moves.
* **Captaincy uses projections with the scorer bias removed:** (1 − position factor) × P(score)
  × goal points, using the same position factors as the FanDuel panel. The raw projections put
  De Cuyper's armband on an inflated goal chance. Over GW1–16 the correction cut the points
  error from 1.456 to 1.406 per player-week. A further per-position rescale of total points was
  tested walk-forward and **rejected**: it put the error back up to 1.456.
* The bot had also been planning for the model's own snapshot squad, because the
  `FPL_ENTRY_ID` secret was never set. That is configuration, not code; the workflow already
  reads it.

Tests: `test_fpl_lineup.py` (17 checks, including the user's real GW1–16 history, which gives 2).
