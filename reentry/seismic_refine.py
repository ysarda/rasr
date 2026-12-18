"""
Fast seismic search, two stages, parallel.

  stage 1  coarse cells in (az, y0): most of the prior is PROVED out quickly
  stage 2  every cell not proved out is cut into fine cells (az 0.05 deg,
           y0 0.5 km) and re-run with a larger per-cell budget, in parallel
           batches. Fine cells shrink the widening, so proofs succeed.

    python -m reentry.seismic_refine sz15 --k 5
"""
from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from reentry.seismic import (DIMS, config_for, global_starts, line_lat, load_evidence,
                             orbital_prior, solve_projected)
from reentry.seismic_fetch import DATA


def setup(name, kappa=0.01, shuffle=None):
    cfg = config_for(name, kappa=kappa)
    pr, info = orbital_prior(cfg)
    cfg.lo.update(az=pr["az"][0], y0=pr["y0"][0]); cfg.hi.update(az=pr["az"][1], y0=pr["y0"][1])
    cfg.tau0 = pr["tau0"]
    ev = load_evidence(name, cfg)
    if shuffle is not None:                       # control: boom times dealt to the wrong stations
        p = np.random.default_rng(shuffle).permutation(len(ev["picks"]))
        ev = dict(ev, t_lo=ev["t_lo"][p], t_hi=ev["t_hi"][p])
    return cfg, info, ev


def _batch(a):
    name, k, kappa, centres, res, starts, budget, shuffle = a
    cfg, _, ev = setup(name, kappa, shuffle)
    r = solve_projected(ev, cfg, k, cells=dict(centres=centres, res=res), starts=starts,
                        cell_budget=budget, verbose=False, witness_at=(4, 9, 14))
    return r["status"], r["witness"]


def refine(name="sz15", k=5, kappa=0.01, coarse=dict(az=0.25, y0=4.0), fine=dict(az=0.05, y0=0.5),
           budget=65536, workers=6, batch=24, shuffle=None):
    t0 = time.time()
    cfg, info, ev = setup(name, kappa, shuffle)
    tag = f"refined_k{k}_kappa{kappa}" + (f"_shuffled{shuffle}" if shuffle is not None else "")
    print(f"{tag}: {len(ev['picks'])} picks", flush=True)
    starts = global_starts(ev, cfg)[:2]
    s1 = solve_projected(ev, cfg, k, outer_res=coarse, starts=starts, verbose=False)
    st1 = s1["status"].ravel()
    keep = st1 >= 1
    print(f"stage 1: {keep.sum()} of {st1.size} coarse cells not proved out ({time.time() - t0:.0f} s)", flush=True)
    # fine cells inside each surviving coarse cell
    na, ny = int(round(s1["res"]["az"] / fine["az"])), int(round(s1["res"]["y0"] / fine["y0"]))
    fa = (np.arange(na) + 0.5) / na - 0.5; fy = (np.arange(ny) + 0.5) / ny - 0.5
    sub = []
    for c in s1["centres"][keep]:
        for a in fa:
            for y in fy:
                sub.append((c[0] + a * s1["res"]["az"], c[1] + y * s1["res"]["y0"]))
    sub = np.array(sub)
    fres = dict(az=s1["res"]["az"] / na, y0=s1["res"]["y0"] / ny)
    jobs = [(name, k, kappa, sub[i:i + batch], fres, starts, budget, shuffle) for i in range(0, len(sub), batch)]
    print(f"stage 2: {len(sub)} fine cells in {len(jobs)} batches", flush=True)
    status = np.zeros(len(sub), int); wit = np.full((len(sub), len(DIMS)), np.nan)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for i, (s, w) in enumerate(ex.map(_batch, jobs)):
            status[i * batch:i * batch + len(s)] = s; wit[i * batch:i * batch + len(s)] = w
            if (i + 1) % 10 == 0:
                print(f"  {i + 1}/{len(jobs)} batches ({time.time() - t0:.0f} s)", flush=True)
    out = DATA / name / "seismic_out"; out.mkdir(exist_ok=True)
    np.savez(out / f"{tag}.npz", centres=sub, status=status, witness=wit,
             res=[fres["az"], fres["y0"]])
    s = summarize(cfg, info, sub, status, wit, fres)
    s.update(k=k, kappa=kappa, shuffle=shuffle, n_picks=len(ev["picks"]), secs=time.time() - t0)
    (out / f"{tag}.json").write_text(json.dumps(s, indent=1, default=float))
    print(json.dumps(s, indent=1, default=float))
    return s


def summarize(cfg, info, cent, status, wit, fres, lons=None):
    lons = lons or cfg.lons
    tab = np.array(info["table"]); r0 = tab[np.argmin(np.abs(tab[:, 0]))]
    out = dict(cells_in=int((status == 1).sum()), cells_unresolved=int((status == 2).sum()),
               cells_out=int((status == -1).sum()))
    for code, tag in ((1, "certain"), (2, "certain_or_unresolved")):
        m = status >= code if code == 2 else status == 1
        m = (status == 1) | ((status == 2) if code == 2 else False)
        if not m.any():
            out[tag] = None; continue
        band = {}
        for lon in lons:
            la = [line_lat(a + sa * fres["az"] / 2, y + sy * fres["y0"] / 2, lon, cfg)
                  for a, y in cent[m] for sa in (-1, 1) for sy in (-1, 1)]
            band[lon] = (min(la), max(la), (max(la) - min(la)) * 111.2)
        out[tag] = dict(az=(cent[m, 0].min() - fres["az"] / 2, cent[m, 0].max() + fres["az"] / 2),
                        y0=(cent[m, 1].min() - fres["y0"] / 2, cent[m, 1].max() + fres["y0"] / 2), band=band)
    w = wit[status == 1]
    out["witness_ranges"] = {d: (float(np.nanmin(w[:, i])), float(np.nanmax(w[:, i]))) for i, d in enumerate(DIMS)} if len(w) else None
    out["tle_lat"] = {lon: line_lat(r0[1], r0[2], lon, cfg) for lon in lons}
    return out


def _be_nice():
    """Below-normal CPU priority (inherited by worker processes), so other jobs on this machine come first."""
    import os
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p        # 64-bit handle, or the call silently fails
        k.SetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), 0x4000)   # BELOW_NORMAL_PRIORITY_CLASS
    else:
        os.nice(10)


if __name__ == "__main__":
    _be_nice()
    ap = argparse.ArgumentParser()
    ap.add_argument("name"); ap.add_argument("--k", type=int, default=8); ap.add_argument("--kappa", type=float, default=0.01)
    ap.add_argument("--workers", type=int, default=6); ap.add_argument("--shuffle", type=int, default=None)
    a = ap.parse_args()
    refine(a.name, k=a.k, kappa=a.kappa, workers=a.workers, shuffle=a.shuffle)
