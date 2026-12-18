"""
Can any setting of our hand-set knobs keep the published (Fernando & Charalambous) track?

The paper's line is held fixed (az 64 deg through the point 28 km south of the TLE track
at 119W; also az 63 and 65 rotated about that point). For each knob setting we search
every inner state (h0, gam, c, V, pass time) on a grid, then polish locally, and record
the FEWEST picks that line must miss. Our rule keeps a line if it misses <= ceil(10% of picks).

Grid minimum is an upper bound on the true minimum: if it is <= k the line is kept
(that point is an exact witness); if not, the line is out unless a narrow state between
grid points exists (the full branch-and-bound search already proved that for the default knobs).

    python -m reentry.paper_check
"""
from __future__ import annotations

import itertools
import json
import math
import time

import numpy as np
import pymap3d as pm
from obspy import UTCDateTime

from reentry.seismic import DIMS, SeismicConfig, line_lat, max_stab, orbital_prior, predict, station_xyz
from reentry.seismic_fetch import DATA

PICK_SETS = {"v1 (50 picks, paper window)": "v1_plane_check/stations.json",
             "v2 (90 picks, paper window)": "v2_paper_window/stations.json",
             "current (72 picks, Space-Track window + quake veto)": "stations.json"}
BOUNDS = {"default": dict(h0=(60, 160), gam=(0, 5), c=(260, 350), V=(5.5, 8.0)),
          "wide": dict(h0=(40, 200), gam=(0, 10), c=(200, 400), V=(4.0, 8.0))}
GRID = dict(h0=np.arange(40, 200.1, 5), gam=np.arange(0, 10.01, 0.5), c=np.arange(200, 400.1, 10),
            V=np.arange(4.0, 8.01, 0.2))
STEP = dict(h0=5, gam=0.5, c=10, V=0.2)


def evidence(path, cfg):
    rows = json.loads((DATA / "sz15" / path).read_text())
    ref = UTCDateTime(cfg.t_ref)
    picks = [r for r in rows if r["status"] == "detect"]
    quiet = [r for r in rows if r["status"] == "quiet"]
    return dict(Xp=station_xyz(picks, cfg), Xq=station_xyz(quiet, cfg) if quiet else np.zeros((0, 3)),
                t_lo=np.array([UTCDateTime(r["t_lo"]) - ref for r in picks]),
                t_hi=np.array([UTCDateTime(r["t_hi"]) - ref for r in picks]), n=len(picks))


def paper_lines(cfg, tab):
    r0 = tab[np.argmin(np.abs(tab[:, 0]))]
    lat119 = line_lat(r0[1], r0[2], -119.0, cfg) - 28 / 111.2
    e, n, _ = pm.geodetic2enu(lat119, -119.0, 0, cfg.lat0, cfg.lon0, 0)
    out = {}
    for az in (63.0, 64.0, 65.0):
        a = np.radians(az)
        out[az] = (e * -np.cos(a) + n * np.sin(a)) / 1000
    return out


def misses(az, y0, G, ev, kappa, a_max, tau0, use_quiet, c_ref=0.30, R_quiet=25.0):
    """exact miss count at each state in G (dict of equal-length arrays): picks, quiet."""
    B = len(G["h0"])
    P = dict(az=np.full(B, az), y0=np.full(B, y0), **G)
    T, s, _, d = predict(P, ev["Xp"])
    V = P["V"][:, None]
    acc = a_max * np.abs(s) ** 2 / (2 * V ** 3)
    mt = kappa * d / c_ref
    L = ev["t_lo"][None] - T - mt - acc
    U = ev["t_hi"][None] - T + mt
    if tau0 is not None:
        L = np.maximum(L, tau0[0]); U = np.minimum(U, tau0[1])
    vp = ev["Xp"].shape[0] - max_stab(L, U)
    vq = np.zeros(B, int)
    if use_quiet and ev["Xq"].shape[0]:
        _, sq, yq, _ = predict(P, ev["Xq"])
        s_end = np.sort(s, axis=1)[:, -3]
        vq = ((np.abs(yq) < R_quiet) & (sq < s_end[:, None])).sum(axis=1)
    return vp + vq


def best(az, y0, ev, bounds, **kw):
    m = {d: (GRID[d] >= bounds[d][0] - 1e-9) & (GRID[d] <= bounds[d][1] + 1e-9) for d in GRID}
    axes = [GRID[d][m[d]] for d in ("h0", "gam", "c", "V")]
    mesh = np.meshgrid(*axes, indexing="ij")
    flat = {d: x.ravel() for d, x in zip(("h0", "gam", "c", "V"), mesh)}
    v = np.concatenate([misses(az, y0, {d: flat[d][i:i + 20000] for d in flat}, ev, **kw)
                        for i in range(0, len(flat["h0"]), 20000)])
    # local polish around the 10 best grid points: 5 sub-steps a dimension, clipped to bounds
    top = np.argsort(v, kind="stable")[:10]
    vbest, xbest = int(v[top[0]]), {d: float(flat[d][top[0]]) for d in flat}
    for i in top:
        sub = [np.clip(flat[d][i] + STEP[d] * np.linspace(-0.5, 0.5, 5), *bounds[d]) for d in flat]
        sm = np.meshgrid(*sub, indexing="ij")
        G = {d: x.ravel() for d, x in zip(flat, sm)}
        vs = misses(az, y0, G, ev, **kw)
        j = int(np.argmin(vs))
        if vs[j] < vbest:
            vbest, xbest = int(vs[j]), {d: float(G[d][j]) for d in G}
    return vbest, xbest


def main():
    t0 = time.time()
    cfg = SeismicConfig()
    pr, info = orbital_prior(cfg)
    lines = paper_lines(cfg, np.array(info["table"]))
    st_tau = tuple(pr["tau0"])
    out = []
    for (pname, path), kappa, a_max, tau_name, quiet in itertools.product(
            PICK_SETS.items(), (0.005, 0.01, 0.02, 0.05), (0.0, 0.02, 0.1), ("Space-Track", "free"), (True, False)):
        ev = evidence(path, cfg)
        k = math.ceil(0.10 * ev["n"])
        for bname, bounds in BOUNDS.items():
            for az, y0 in lines.items():
                v, x = best(az, y0, ev, bounds, kappa=kappa, a_max=a_max,
                            tau0=st_tau if tau_name == "Space-Track" else None, use_quiet=quiet)
                out.append(dict(picks=pname, n=ev["n"], k10=k, kappa=kappa, a_max=a_max, tau0=tau_name,
                                quiet=quiet, bounds=bname, az=az, y0=y0, min_misses=v, kept=v <= k, at=x))
        r = [o for o in out if o["picks"] == pname and o["kappa"] == kappa and o["a_max"] == a_max
             and o["tau0"] == tau_name and o["quiet"] == quiet]
        print(f"{pname[:8]:8s} kappa {kappa:<5} a_max {a_max:<4} tau0 {tau_name:11s} quiet {quiet!s:5s}: "
              f"fewest misses {min(o['min_misses'] for o in r)} (k10={k})  ({time.time() - t0:.0f} s)", flush=True)
    path = DATA / "sz15" / "seismic_out" / "paper_check.json"
    path.write_text(json.dumps(dict(paper_y0=lines, rows=out), indent=1, default=float))
    print("saved", path)


if __name__ == "__main__":
    from reentry.seismic_refine import _be_nice
    _be_nice()
    main()
