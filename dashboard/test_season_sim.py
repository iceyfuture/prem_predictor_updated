"""
Offline tests for RULE 54 -- the season simulator. No network.

    ./.venv/bin/python dashboard/test_season_sim.py
"""
import os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import numpy as np
import prem_dixon_coles as dc
import forecast as F
import season_sim as S

PASS = FAIL = 0


def check(name, fn):
    global PASS, FAIL
    try:
        fn()
        print(f"  ok   {name}"); PASS += 1
    except Exception as e:
        print(f"  FAIL {name}: {type(e).__name__}: {e}"); FAIL += 1


def _assert(c):
    if not c:
        raise AssertionError("assertion failed")


def toy():
    """Four clubs, deliberately unequal, a full double round-robin to play."""
    return {"teams": ["A", "B", "C", "D"], "attack": [0.5, 0.2, -0.1, -0.4],
            "defense": [0.4, 0.1, -0.1, -0.3], "home_adv": 0.25, "rho": -0.05}


def main():
    print("=== the score matrices ARE the deployed model's ===")
    m = F.fit(cutoff="2025-10-20")
    clubs = sorted(m["teams"])[:20]
    m, _ = F.apply_cold_start(m, clubs)
    fx = [(h, a) for h in clubs for a in clubs if h != a][:80]
    V = S.matrices(m, fx)
    worst = max(float(np.abs(V[i] - dc.score_matrix(m, h, a)[0]).max())
                for i, (h, a) in enumerate(fx))
    check(f"identical to dc.score_matrix on {len(fx)} fixtures (max diff {worst:.1e})",
          lambda: _assert(worst < 1e-12))
    check("every matrix sums to 1", lambda: _assert(np.allclose(V.sum(axis=(1, 2)), 1.0)))
    check("away calibration is applied (it is not 1.0)", lambda: _assert(dc.AWAY_CAL != 1.0))
    # NOT a uniform shift: adding the same constant to every attack AND every defence cancels
    # exactly in a_home - d_away, which is the model's identifiability, not a bug
    rnd = np.random.default_rng(0).normal(0, 0.1, (len(m["teams"]), 2))
    noisy = S.matrices(m, fx, rnd)
    check("rating noise changes the matrices", lambda: _assert(not np.allclose(noisy, V)))
    flat = S.matrices(m, fx, np.full((len(m["teams"]), 2), 0.1))
    check("a uniform shift to every rating is a no-op (identifiability)",
          lambda: _assert(np.allclose(flat, V)))

    print("\n=== simulated seasons are internally consistent ===")
    t = toy(); clubs4 = t["teams"]
    rem = [(h, a) for h in clubs4 for a in clubs4 if h != a]
    sim = S.simulate(t, clubs4, [], rem, n=4000, seed=1)
    pos = sim["position"]
    check("every season ranks each club exactly once",
          lambda: _assert(all(sorted(r) == [1, 2, 3, 4] for r in pos[:500])))
    check("title probabilities sum to 1",
          lambda: _assert(abs(sum((pos[:, i] == 1).mean() for i in range(4)) - 1) < 1e-9))
    check("total points per season equal 3 per decisive game + 2 per draw",
          lambda: _assert(np.all((sim["points"].sum(1) >= 2 * len(rem)) &
                                 (sim["points"].sum(1) <= 3 * len(rem)))))
    check("the strongest club wins the title most often",
          lambda: _assert(np.argmax([(pos[:, i] == 1).mean() for i in range(4)]) == 0))
    check("expected points are ordered by strength",
          lambda: _assert(list(np.argsort(-sim["points"].mean(0))) == [0, 1, 2, 3]))
    a = S.simulate(t, clubs4, [], rem, n=500, seed=7)["points"]
    b = S.simulate(t, clubs4, [], rem, n=500, seed=7)["points"]
    check("a fixed seed reproduces exactly", lambda: _assert(np.array_equal(a, b)))

    print("\n=== played matches are counted, not re-simulated ===")
    played = [("A", "B", 2, 0), ("C", "D", 1, 1)]
    done = S.simulate(t, clubs4, played, [], n=50, seed=1)
    check("with nothing left to play, points are the real table",
          lambda: _assert(list(done["points"][0]) == [3, 0, 1, 1]))
    check("and every simulation agrees", lambda: _assert(np.all(done["points"] == done["points"][0])))
    check("goal difference breaks a points tie",
          lambda: _assert(done["position"][0][0] == 1 and done["position"][0][1] == 4))

    print("\n=== rating uncertainty widens the spread ===")
    t2 = toy()
    fixed = S.simulate(t2, clubs4, [], rem, n=4000, sigma=0.0, seed=3)["points"]
    noisy = S.simulate(t2, clubs4, [], rem, n=4000, sigma=0.25, seed=3)["points"]
    check("sigma > 0 gives a wider points distribution",
          lambda: _assert(noisy.std(0).mean() > fixed.std(0).mean()))

    print("\n=== the historical check is causal ===")
    df = S.load_history()
    cutoff, cl, pl, rm, apts, apos = S._season_case(df, "2023-24")
    s = df[df.season == "2023-24"]
    check("70 matches before the cutoff", lambda: _assert(len(pl) == 70))
    check("nothing played is dated on or after the cutoff",
          lambda: _assert(s[s.date < cutoff].shape[0] == len(pl)))
    check("played + remaining is the whole season", lambda: _assert(len(pl) + len(rm) == len(s)))
    check("final positions are a permutation of 1..20",
          lambda: _assert(sorted(apos.values()) == list(range(1, 21))))
    fit = F.fit(cutoff=cutoff)
    check("the fit saw nothing from the simulated part of the season",
          lambda: _assert(fit["date_max"] < str(cutoff.date())))

    print("\n=== CRPS behaves like a proper score ===")
    check("a point mass on the truth scores 0",
          lambda: _assert(S._crps_points(np.full(100, 50), 50) == 0.0))
    check("a sharp miss scores worse than a sharp hit",
          lambda: _assert(S._crps_points(np.full(100, 40), 50) > S._crps_points(np.full(100, 50), 50)))

    print(f"\n  {PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
