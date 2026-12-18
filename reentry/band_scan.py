"""Witness scan: for each ground track (az, y0) on a 0.05 deg x 0.5 km grid, the fewest picks any
inner state (h0, gam, c, V, pass time) must miss (grid + polish, as paper_check.best).
A track with <= k misses certainly fits (exact witness). Fast check of the band; the full
branch-and-bound proof (seismic_refine) is what bounds the OUTER edge."""
import json, sys, math
import numpy as np
from concurrent.futures import ProcessPoolExecutor
from reentry.seismic import SeismicConfig, orbital_prior, line_lat
from reentry import paper_check as pc
from reentry.seismic_fetch import DATA

def _row(args):
    az, ys = args
    cfg = SeismicConfig(); pr, _ = orbital_prior(cfg)
    ev = pc.evidence("stations.json", cfg)
    return [pc.best(az, y, ev, pc.BOUNDS["default"], kappa=0.01, a_max=0.02, tau0=tuple(pr["tau0"]), use_quiet=True)[0] for y in ys]

def main(workers=4):
    cfg = SeismicConfig(); pr, info = orbital_prior(cfg)
    azs = np.round(np.arange(pr["az"][0] + 0.025, pr["az"][1], 0.05), 3)
    ys = np.arange(-40.25, 10.0, 0.5)
    with ProcessPoolExecutor(workers) as ex:
        M = np.array(list(ex.map(_row, [(a, ys) for a in azs])))
    np.savez(DATA / "sz15" / "band_scan.npz", az=azs, y0=ys, misses=M)
    n = json.loads((DATA / "sz15" / "stations.json").read_text()).__len__()
    out = {}
    for frac in (0.10, 0.15, 0.20):
        k = math.ceil(frac * n); m = M <= k
        if not m.any(): out[k] = None; continue
        ia, iy = np.nonzero(m)
        la = [line_lat(azs[i] + sa * 0.025, ys[j] + sy * 0.25, -119.0, cfg) for i, j in zip(ia, iy) for sa in (-1, 1) for sy in (-1, 1)]
        out[k] = dict(cells=int(m.sum()), az=(float(azs[ia].min()), float(azs[ia].max())), y0=(float(ys[iy].min() - .25), float(ys[iy].max() + .25)),
                      lat119=(min(la), max(la)), width_km=(max(la) - min(la)) * 111.2)
        print(k, out[k], flush=True)
    print("fewest misses anywhere:", int(M.min()))
    return out

if __name__ == "__main__":
    main()
