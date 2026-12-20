"""
Measured-wind rerun, fast parts (rules: data/sz15/atmos/RULES.md, steps 1-3).

  1. checks   no-atmosphere miss counts equal the earlier paper_check numbers; an all-zero
              atmosphere changes nothing; a track planted with the measured winds is kept
  2. t4       fewest misses for the published line and the Space-Track line, per w_up
  3. scan     grid-minimum misses on (az, y0) lines, per w_up (certainly-kept part of the band)
     scan_nowind  the same scan with the no-wind model, for a like-for-like comparison

A grid minimum is an upper bound on the true minimum: <= k means kept (exact witness);
> k means not found on the grid (only the full branch-and-bound search proves it out).

    python -m reentry.wind_check sz15 checks|t4|scan [--workers 1]
"""
from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from reentry import atmos
from reentry.paper_check import paper_lines
from reentry.seismic import config_for, load_evidence, max_stab, orbital_prior, predict
from reentry.seismic_fetch import DATA

W_UP = (-40.0, -20.0, 0.0, 20.0, 40.0)
KS = (8, 11, 15)
GRID = dict(h0=np.arange(60, 160.1, 5), gam=np.arange(0, 5.01, 0.5), c=np.arange(260, 350.1, 10),
            V=np.arange(5.6, 8.01, 0.2))
STEP = dict(h0=5, gam=0.5, c=10, V=0.2)
BOUNDS = dict(h0=(60, 160), gam=(0, 5), c=(260, 350), V=(5.5, 8.0))


def setup(name="sz15"):
    cfg = config_for(name)
    pr, info = orbital_prior(cfg)
    cfg.tau0 = tuple(pr["tau0"])
    ev = load_evidence(name, cfg)
    return cfg, pr, info, ev


def misses(az, y0, G, ev, cfg, atm, w_up):
    """exact miss count (picks + quiet) at each state in G, same rule as the solver."""
    B = len(G["h0"])
    P = dict(az=np.full(B, az), y0=np.full(B, y0), **G)
    if atm is None:
        T, s, _, d = predict(P, ev["Xp"]); Hh = 0.0
    else:
        T, s, _, d, Hh = predict(P, ev["Xp"], atm=atm, w_up=w_up, half=True)
    V = P["V"][:, None]
    acc = cfg.a_max * np.abs(s) ** 2 / (2 * V ** 3)
    mt = cfg.kappa * d / cfg.c_ref
    L = np.maximum(ev["t_lo"][None] - T - mt - acc - Hh, cfg.tau0[0])
    U = np.minimum(ev["t_hi"][None] - T + mt + Hh, cfg.tau0[1])
    vp = ev["Xp"].shape[0] - max_stab(L, U)
    vq = np.zeros(B, int)
    if cfg.use_quiet and ev["Xq"].shape[0]:
        _, sq, yq, _ = predict(P, ev["Xq"])
        s_end = np.sort(s, axis=1)[:, -3]
        vq = ((np.abs(yq) < cfg.R_quiet) & (sq < s_end[:, None])).sum(axis=1)
    return vp + vq


def best(az, y0, ev, cfg, atm, w_up):
    mesh = np.meshgrid(*[GRID[d] for d in ("h0", "gam", "c", "V")], indexing="ij")
    flat = {d: x.ravel() for d, x in zip(("h0", "gam", "c", "V"), mesh)}
    v = np.concatenate([misses(az, y0, {d: flat[d][i:i + 8000] for d in flat}, ev, cfg, atm, w_up)
                        for i in range(0, len(flat["h0"]), 8000)])
    top = np.argsort(v, kind="stable")[:10]
    vbest, xbest = int(v[top[0]]), {d: float(flat[d][top[0]]) for d in flat}
    for i in top:
        sub = [np.clip(flat[d][i] + STEP[d] * np.linspace(-0.5, 0.5, 5), *BOUNDS[d]) for d in flat]
        G = {d: x.ravel() for d, x in zip(flat, np.meshgrid(*sub, indexing="ij"))}
        vs = misses(az, y0, G, ev, cfg, atm, w_up)
        j = int(np.argmin(vs))
        if vs[j] < vbest:
            vbest, xbest = int(vs[j]), {d: float(G[d][j]) for d in G}
    return vbest, xbest


def checks(name):
    cfg, pr, info, ev = setup(name)
    atm = atmos.load(name, ev)
    lines = paper_lines(cfg, np.array(info["table"]))
    out = {}
    # (a) no atmosphere: must match paper_check.json (current picks, kappa .01, a_max .02, Space-Track, quiet, default)
    ref = json.loads((DATA / name / "seismic_out" / "paper_check.json").read_text())
    want = {o["az"]: o["min_misses"] for o in ref["rows"] if o["picks"].startswith("current") and o["kappa"] == 0.01
            and o["a_max"] == 0.02 and o["tau0"] == "Space-Track" and o["quiet"] and o["bounds"] == "default"}
    got = {az: best(az, y0, ev, cfg, None, 0.0)[0] for az, y0 in lines.items()}
    out["no_atm_vs_paper_check"] = dict(now=got, before=want)
    # (b) all-zero atmosphere = no atmosphere, state by state
    z = dict(atm, Im=np.zeros_like(atm["Im"]), dev=np.zeros_like(atm["dev"]), w_up_max=0.0)
    rng = np.random.default_rng(1)
    G = dict(h0=rng.uniform(60, 160, 3000), gam=rng.uniform(0, 5, 3000), c=rng.uniform(260, 350, 3000),
             V=rng.uniform(5.5, 8, 3000))
    a = misses(64.4, -11.0, G, ev, cfg, None, 0.0); b = misses(64.4, -11.0, G, ev, cfg, z, 0.0)
    out["zero_atm_identical"] = bool(np.array_equal(a, b))
    # (c) size of the correction and of the interval at a typical state
    P = {k: np.array([v]) for k, v in dict(az=64.4, y0=-11.0, h0=85.0, gam=1.5, c=300.0, V=7.2).items()}
    T0, *_ = predict(P, ev["Xp"])
    for w in W_UP:
        T1, _, y, _, H = predict(P, ev["Xp"], atm=atm, w_up=w, half=True)
        dT = (T1 - T0)[0]
        out[f"delay_at_typical_state_w_up{w:+.0f}"] = dict(min=float(dT.min()), max=float(dT.max()),
                                                           spread=float(dT.max() - dT.min()),
                                                           interval_half_median=float(np.median(H)),
                                                           interval_half_max=float(H.max()))
    # (d) planted track: arrivals made WITH the measured winds; kept by the wind solver? found without it?
    truth = dict(az=64.4, y0=-11.0, h0=85.0, gam=1.5, c=300.0, V=7.2)
    Pt = {k: np.array([v]) for k, v in truth.items()}
    Tt, *_ = predict(Pt, ev["Xp"], atm=atm, w_up=0.0)
    w = ev["t_hi"] - ev["t_lo"]
    rng = np.random.default_rng(0)
    on = -215.0 + Tt[0]
    lo = on - rng.uniform(0, 1, len(on)) * w
    evs = dict(ev, t_lo=lo, t_hi=lo + w)
    with_w = best(truth["az"], truth["y0"], evs, cfg, atm, 0.0)[0]
    scan = {}
    for y0 in np.arange(-25, 5.1, 1.0):
        scan[float(y0)] = best(truth["az"], y0, evs, cfg, None, 0.0)[0]
    out["planted"] = dict(truth=truth, misses_with_wind_model=with_w, no_wind_model_misses_by_y0=scan)
    return out


_CACHE = {}


def _line(a):
    name, az, y0, w = a
    if name not in _CACHE:                       # once per worker process
        cfg, _, _, ev = setup(name)
        _CACHE[name] = (cfg, ev, atmos.load(name, ev))
    cfg, ev, atm = _CACHE[name]
    v, x = best(az, y0, ev, cfg, None if w is None else atm, w or 0.0)   # w None: no-wind model
    return az, y0, w, v, x


def t4(name, workers=1):
    cfg, pr, info, ev = setup(name)
    lines = paper_lines(cfg, np.array(info["table"]))
    tab = np.array(info["table"]); r0 = tab[np.argmin(np.abs(tab[:, 0]))]
    jobs = [(name, az, y0, w) for w in W_UP for az, y0 in lines.items()] + \
           [(name, float(r0[1]), float(r0[2]), w) for w in W_UP]
    with ProcessPoolExecutor(workers) as ex:
        res = list(ex.map(_line, jobs))
    out = [dict(line="published" if i < 3 * len(W_UP) else "space-track", az=az, y0=y0, w_up=w, min_misses=v, at=x,
                kept={k: v <= k for k in KS}) for i, (az, y0, w, v, x) in enumerate(res)]
    return out


def scan(name, workers=1, w_ups=W_UP):
    cfg, pr, info, ev = setup(name)
    azs = np.arange(np.ceil(pr["az"][0] / 0.25) * 0.25, pr["az"][1], 0.25)
    y0s = np.arange(-60, 30.1, 1.0)
    jobs = [(name, float(a), float(y), w) for w in w_ups for a in azs for y in y0s]
    t0 = time.time(); out = []
    with ProcessPoolExecutor(workers) as ex:
        for i, r in enumerate(ex.map(_line, jobs, chunksize=8)):
            out.append(r[:4])
            if i % 500 == 0:
                print(f"  {i}/{len(jobs)} lines ({time.time() - t0:.0f} s)", flush=True)
    return dict(az=azs.tolist(), y0=y0s.tolist(), rows=out)


if __name__ == "__main__":
    from reentry.seismic_refine import _be_nice
    ap = argparse.ArgumentParser()
    ap.add_argument("name"); ap.add_argument("what", choices=("checks", "t4", "scan", "scan_nowind"))
    ap.add_argument("--workers", type=int, default=1)
    a = ap.parse_args()
    _be_nice()
    t0 = time.time()
    res = (checks(a.name) if a.what == "checks" else t4(a.name, a.workers) if a.what == "t4"
           else scan(a.name, a.workers) if a.what == "scan" else scan(a.name, a.workers, w_ups=(None,)))
    p = DATA / a.name / "atmos" / f"wind_{a.what}.json"
    p.write_text(json.dumps(dict(result=res, secs=time.time() - t0), indent=1, default=float))
    print("saved", p, f"({time.time() - t0:.0f} s)")
