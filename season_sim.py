"""
season_sim.py — Monte Carlo of the rest of a Premier League season on the deployed model.

Every remaining fixture gets the score matrix the desk itself would publish (same fit, same
AWAY_CAL, same rho correction, same promoted-club shrinkage), a scoreline is drawn from it,
and the season is tallied and ranked on points, goal difference, then goals scored. Repeat.

RULE 54. A simulator like this is overconfident if every simulated season uses the SAME
ratings, because that treats each club's strength as exactly known. It is not known -- it is
estimated from a few dozen matches and it drifts through a season with injuries and form. So
each block of simulated seasons draws its own ratings: every club's attack and defence are
perturbed by N(0, sigma). sigma is NOT chosen by taste. It is selected on 2016-17..2020-21 and
tested on 2021-22..2025-26 (see `calibrate`), the same nested split the rest of this repo uses.

What it does NOT model: named player absences. Isak and Gakpo being out reaches the ratings
only through results already played. There is no validated mapping from a player's absence to
a club's attack or defence rating, and inventing one here would be a feature nobody tested.

    ./.venv/bin/python season_sim.py                 # simulate the rest of 2026-27
    ./.venv/bin/python season_sim.py --calibrate     # the historical check that sets sigma
"""
import argparse
import os
import sys
from math import lgamma

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import prem_dixon_coles as dc          # noqa: E402
import forecast as F                   # noqa: E402

G = dc.MAXG + 1
_LG = np.array([lgamma(k + 1) for k in range(G)])
_KS = np.arange(G)
CHUNK = 100                            # seasons per rating draw


def matrices(model, fixtures, noise=None):
    """(n_fixtures, G, G) score matrices. Identical to dc.score_matrix per fixture when
    `noise` is None -- verified in test_season_sim.py. `noise` is (n_model_teams, 2):
    additive perturbations to attack and defence."""
    idx = {t: i for i, t in enumerate(model["teams"])}
    a = np.asarray(model["attack"], float)
    d = np.asarray(model["defense"], float)
    if noise is not None:
        a = a + noise[:, 0]
        d = d + noise[:, 1]
    # dtype matters: an empty list makes a FLOAT array, which cannot index -- that is the
    # final-day case, with nothing left to play
    hi = np.array([idx[h] for h, _ in fixtures], dtype=int)
    ai = np.array([idx[x] for _, x in fixtures], dtype=int)
    lam = np.exp(a[hi] - d[ai] + model["home_adv"])
    mu = np.exp(a[ai] - d[hi]) * dc.AWAY_CAL
    P = np.exp(-lam[:, None] + _KS[None, :] * np.log(lam[:, None]) - _LG[None, :])
    Q = np.exp(-mu[:, None] + _KS[None, :] * np.log(mu[:, None]) - _LG[None, :])
    M = P[:, :, None] * Q[:, None, :]
    rho = model["rho"]
    M[:, 0, 0] *= 1.0 - lam * mu * rho
    M[:, 0, 1] *= 1.0 + lam * rho
    M[:, 1, 0] *= 1.0 + mu * rho
    M[:, 1, 1] *= 1.0 - rho
    M = np.clip(M, 0, None)
    M /= M.sum(axis=(1, 2), keepdims=True)
    return M


def simulate(model, clubs, played, remaining, n=20000, sigma=0.0, seed=0):
    """Simulate `n` completions of a season.

    played    [(home, away, home_goals, away_goals), ...] already finished
    remaining [(home, away), ...] still to play
    Returns {"clubs", "points" (n, T), "position" (n, T, 1-based)}.
    """
    rng = np.random.default_rng(seed)
    T = len(clubs)
    ci = {c: i for i, c in enumerate(clubs)}
    pts0 = np.zeros(T); gf0 = np.zeros(T); ga0 = np.zeros(T)
    for h, a, hs, as_ in played:
        gf0[ci[h]] += hs; ga0[ci[h]] += as_; gf0[ci[a]] += as_; ga0[ci[a]] += hs
        pts0[ci[h]] += 3 if hs > as_ else (1 if hs == as_ else 0)
        pts0[ci[a]] += 3 if as_ > hs else (1 if hs == as_ else 0)
    hi = np.array([ci[h] for h, _ in remaining], dtype=int)
    ai = np.array([ci[a] for _, a in remaining], dtype=int)
    nm = len(model["teams"])
    if not remaining:
        # season over: nothing to draw, the table is the real one in every "simulation"
        key = pts0 * 1e6 + (gf0 - ga0 + 1000) * 1e3 + gf0
        order = np.argsort(-key, kind="stable")
        pos = np.empty(T, dtype=int); pos[order] = np.arange(1, T + 1)
        return {"clubs": clubs, "points": np.tile(pts0, (n, 1)), "position": np.tile(pos, (n, 1)),
                "current": pts0, "gd": gf0 - ga0, "played": len(played)}
    fixed = None if sigma > 0 else matrices(model, remaining).reshape(len(remaining), -1)

    pts_out, pos_out = [], []
    done = 0
    while done < n:
        m = min(CHUNK, n - done)
        if sigma > 0:
            M = matrices(model, remaining, rng.normal(0.0, sigma, (nm, 2)))
            M = M.reshape(len(remaining), -1)
        else:
            M = fixed
        cdf = np.cumsum(M, axis=1)
        cdf[:, -1] = 1.0
        u = rng.random((m, len(remaining)))
        k = (u[:, :, None] > cdf[None, :, :]).sum(axis=2)
        hg, ag = k // G, k % G
        hp = np.where(hg > ag, 3, np.where(hg == ag, 1, 0))
        ap = np.where(ag > hg, 3, np.where(hg == ag, 1, 0))
        pts = np.tile(pts0, (m, 1)); gf = np.tile(gf0, (m, 1)); ga = np.tile(ga0, (m, 1))
        rows = np.arange(m)[:, None]
        np.add.at(pts, (rows, hi[None, :]), hp); np.add.at(pts, (rows, ai[None, :]), ap)
        np.add.at(gf, (rows, hi[None, :]), hg);  np.add.at(gf, (rows, ai[None, :]), ag)
        np.add.at(ga, (rows, hi[None, :]), ag);  np.add.at(ga, (rows, ai[None, :]), hg)
        # Premier League order: points, goal difference, goals scored; a coin for the rest
        key = pts * 1e6 + (gf - ga + 1000) * 1e3 + gf + rng.random((m, T)) * 0.5
        order = np.argsort(-key, axis=1)
        pos = np.empty_like(order)
        np.put_along_axis(pos, order, np.arange(1, T + 1)[None, :].repeat(m, 0), axis=1)
        pts_out.append(pts); pos_out.append(pos)
        done += m
    return {"clubs": clubs, "points": np.vstack(pts_out), "position": np.vstack(pos_out),
            "current": pts0, "gd": gf0 - ga0, "played": len(played)}


def summarise(sim):
    P, X = sim["points"], sim["position"]
    rows = []
    for i, c in enumerate(sim["clubs"]):
        pos = X[:, i]
        rows.append({"club": c, "pts_now": int(sim["current"][i]), "gd_now": int(sim["gd"][i]),
                     "xpts": round(float(P[:, i].mean()), 1),
                     "pts_p10": int(np.percentile(P[:, i], 10)),
                     "pts_p90": int(np.percentile(P[:, i], 90)),
                     "p_title": float((pos == 1).mean()),
                     "p_top4": float((pos <= 4).mean()),
                     "p_top6": float((pos <= 6).mean()),
                     "p_releg": float((pos >= 18).mean()),
                     "pos_mode": int(np.bincount(pos).argmax()),
                     "pos_p10": int(np.percentile(pos, 10)),
                     "pos_p90": int(np.percentile(pos, 90))})
    return pd.DataFrame(rows).sort_values("xpts", ascending=False).reset_index(drop=True)


# ----------------------------------------------------------------------------------------
# historical check
# ----------------------------------------------------------------------------------------
def _crps_points(samples, y):
    """CRPS of an integer-valued sample against outcome y -- proper, lower is better."""
    hi = int(max(samples.max(), y)) + 1
    cdf = np.cumsum(np.bincount(samples.astype(int), minlength=hi)) / len(samples)
    step = (np.arange(hi) >= y).astype(float)
    return float(((cdf - step) ** 2).sum())


def _season_case(df, season, after=70):
    """(cutoff, clubs, played, remaining, actual_points, actual_position) for one past season,
    simulated from the point where `after` matches had been played -- strictly causal: the fit
    sees only matches dated before the cutoff."""
    s = df[df.season == season].sort_values("date").reset_index(drop=True)
    cutoff = s.date.iloc[after]
    clubs = sorted(set(s.home_team) | set(s.away_team))
    pl = s[s.date < cutoff]; rem = s[s.date >= cutoff]
    played = list(zip(pl.home_team, pl.away_team, pl.home_score.astype(int), pl.away_score.astype(int)))
    remaining = list(zip(rem.home_team, rem.away_team))
    pts = {c: 0 for c in clubs}; gd = {c: 0 for c in clubs}; gf = {c: 0 for c in clubs}
    for h, a, hs, as_ in zip(s.home_team, s.away_team, s.home_score.astype(int), s.away_score.astype(int)):
        pts[h] += 3 if hs > as_ else (1 if hs == as_ else 0)
        pts[a] += 3 if as_ > hs else (1 if hs == as_ else 0)
        gd[h] += hs - as_; gd[a] += as_ - hs; gf[h] += hs; gf[a] += as_
    order = sorted(clubs, key=lambda c: (-pts[c], -gd[c], -gf[c]))
    pos = {c: i + 1 for i, c in enumerate(order)}
    return cutoff, clubs, played, remaining, pts, pos


def evaluate(df, seasons, sigmas, n=4000, after=70, verbose=True):
    """Per sigma: mean CRPS on final points, 50/80/95% interval coverage, and Brier on
    title / top-4 / relegation -- over every team-season in `seasons`."""
    cases = []
    for s in seasons:
        cutoff, clubs, played, rem, apts, apos = _season_case(df, s, after)
        model = F.fit(cutoff=cutoff, verbose=False)
        model, _ = F.apply_cold_start(model, clubs)
        cases.append((s, clubs, played, rem, apts, apos, model))
        if verbose:
            print(f"  fitted {s}: cutoff {cutoff.date()}, {len(played)} played, {len(rem)} to simulate")
    out = {}
    for sig in sigmas:
        crps, cov, br = [], {50: [], 80: [], 95: []}, {"title": [], "top4": [], "releg": []}
        for s, clubs, played, rem, apts, apos, model in cases:
            sim = simulate(model, clubs, played, rem, n=n, sigma=sig, seed=hash(s) % 2**31)
            for i, c in enumerate(clubs):
                x = sim["points"][:, i]; y = apts[c]
                crps.append(_crps_points(x, y))
                for w in cov:
                    lo, hi = np.percentile(x, [50 - w / 2, 50 + w / 2])
                    cov[w].append(lo <= y <= hi)
                p = sim["position"][:, i]
                br["title"].append(((p == 1).mean() - (apos[c] == 1)) ** 2)
                br["top4"].append(((p <= 4).mean() - (apos[c] <= 4)) ** 2)
                br["releg"].append(((p >= 18).mean() - (apos[c] >= 18)) ** 2)
        out[sig] = {"crps": float(np.mean(crps)), "n": len(crps),
                    **{f"cov{w}": float(np.mean(v)) for w, v in cov.items()},
                    **{f"brier_{k}": float(np.mean(v)) for k, v in br.items()}}
    return out


def load_history():
    df = pd.read_csv(dc.DATA)
    df = df[df.home_score.notna() & df.away_score.notna()].copy()
    df["date"] = pd.to_datetime(df.date)
    return df


def calibrate(n=4000):
    """Choose sigma on 2016-17..2020-21; report it untouched on 2021-22..2025-26."""
    df = load_history()
    seasons = sorted(df.season.unique())
    train = [s for s in seasons if "2016-17" <= s <= "2020-21"]
    test = [s for s in seasons if "2021-22" <= s <= "2025-26"]
    grid = [0.0, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30]
    print("SELECTION seasons:", ", ".join(train))
    sel = evaluate(df, train, grid, n=n)
    best = min(grid, key=lambda g: sel[g]["crps"])
    print(f"\n  {'sigma':>6}{'CRPS':>8}{'cov50':>7}{'cov80':>7}{'cov95':>7}")
    for g in grid:
        r = sel[g]
        print(f"  {g:>6.2f}{r['crps']:>8.3f}{r['cov50']:>7.2f}{r['cov80']:>7.2f}{r['cov95']:>7.2f}"
              + ("   <- selected" if g == best else ""))
    print("\nHOLDOUT seasons (never used to choose sigma):", ", ".join(test))
    hold = evaluate(df, test, [0.0, best], n=n)
    return best, sel, hold


def live(sigma, n=20000):
    sys.path.insert(0, os.path.join(HERE, "dashboard"))
    import feeds
    import build_dashboard as B
    ev = feeds.espn_events()
    model, clubs, _ = B.live_model(ev)
    played = [(e["home"], e["away"], int(e["hs"]), int(e["as"])) for e in ev
              if e["finished"] and e["hs"] is not None]
    remaining = [(e["home"], e["away"]) for e in ev if not e["finished"]]
    sim = simulate(model, clubs, played, remaining, n=n, sigma=sigma, seed=2026)
    return summarise(sim), sim


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--calibrate", action="store_true")
    ap.add_argument("--sigma", type=float, default=None)
    ap.add_argument("-n", type=int, default=20000)
    a = ap.parse_args()
    if a.calibrate:
        calibrate()
    else:
        tab, _ = live(a.sigma if a.sigma is not None else 0.0, n=a.n)
        print(tab.to_string(index=False))
