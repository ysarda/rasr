"""
Automatic boom picker (REBUILT 2026-12-18 from the documented rules; the original
seismic_picks.py was not recoverable). Rules, as written in reentry_poc.html slide 3
and the project notes:

  for each station:
    signal = loudness of ground motion, 2-20 Hz
    window = every boom time Space-Track + physics allow there (arrival_window)
    noise  = its typical loudness in the 5 min before that window
    skip any time a catalogued earthquake is shaking it (vp_max 8, vs_min 2, coda 30 s)
  1. candidate = loudest moment in window >= 5x noise and >= 1.5x biggest earlier noise burst
  2. seed      = candidate >= 8x noise and >= 2x biggest noise burst
     drop a seed (greedy, worst first) if against its nearby seeds it is
       too far off in time for sound to cover the distance (|dt| > d/0.28 + 4 s, majority),
       or > 5 s LATER than the plane through them (only when inside their hull),
       or has fewer than 3 seeds within 40 km
  3. grow: other stations search only within +-d/0.28 s of nearby seeds,
     accept the loudest arrival there if >= 4x local noise; strong ones become seeds
  4. window = [onset - 0.25 s, first big swing + 0.25 s]; drop if wider than 2 s

    python -m reentry.seismic_picks sz15
"""
from __future__ import annotations

import json
import sys

import numpy as np
from obspy import UTCDateTime, read
from scipy.signal import hilbert

from reentry.seismic import SeismicConfig, arrival_window, config_for, station_xyz
from reentry.seismic_fetch import DATA

P = dict(f1=2.0, f2=20.0, smooth=0.25, noise_s=300.0,
         cand_k=5.0, cand_burst=1.5, seed_k=8.0, seed_burst=2.0, grow_k=4.0,
         c_min=0.28, causal_pad=4.0, late_s=5.0, hull_km=40.0, min_nb=3,
         onset_k=3.0, swing_frac=0.5, pad=0.25, max_w=2.0,
         vp_max=8.0, local_s=30.0, vs_min=2.0, coda=30.0)


def envelope(tr, p=P):
    tr = tr.copy()
    tr.detrend("demean"); tr.taper(0.01)
    tr.filter("bandpass", freqmin=p["f1"], freqmax=p["f2"], corners=4, zerophase=True)
    sr = tr.stats.sampling_rate
    e = np.abs(hilbert(tr.data.astype(float)))
    n = max(1, int(p["smooth"] * sr))
    e = np.convolve(e, np.ones(n) / n, mode="same")
    t = np.arange(len(e)) / sr + (tr.stats.starttime - UTCDateTime(0))
    return t, e, sr


def quake_mask(t_abs, sta, quakes, p=P):
    """True where a catalogued earthquake may be shaking this station."""
    m = np.zeros(len(t_abs), bool)
    for q in quakes:
        import pymap3d as pm
        _, _, r = pm.geodetic2aer(sta["lat"], sta["lon"], 0, q["lat"], q["lon"], -q["depth"] * 1000)
        D = r / 1000.0
        a = q["t"] + D / p["vp_max"]; b = q["t"] + D / p["vs_min"] + p["coda"]
        m |= (t_abs >= a) & (t_abs <= b)
    return m


def load_quakes(day="2024/04/02", path=None):
    path = path or DATA / "sz15" / "meta" / "2024.catalog"
    out = []
    for l in open(path):
        if not l.startswith(day):
            continue
        f = l.split()
        t = UTCDateTime(f[0].replace("/", "-") + "T" + f[1]) - UTCDateTime(0)
        out.append(dict(t=t, mag=float(f[4]), lat=float(f[6]), lon=float(f[7]), depth=float(f[8])))
    return out


def onset_swing(t, e, i_pk, noise, p=P):
    """onset = last time before the peak the envelope was below onset_k x noise;
    first big swing = first time after onset the envelope reaches swing_frac x peak."""
    j = i_pk
    while j > 0 and e[j] > p["onset_k"] * noise:
        j -= 1
    k = j
    while k < i_pk and e[k] < p["swing_frac"] * e[i_pk]:
        k += 1
    return t[j], t[k]


def first_pass(name="sz15", cfg=None, p=P):
    cfg = cfg or config_for(name)
    ref = UTCDateTime(cfg.t_ref) - UTCDateTime(0)
    chans = json.loads((DATA / name / "meta" / "channels.json").read_text())
    X = station_xyz(chans, cfg)
    early, late = arrival_window(X, cfg)
    quakes = load_quakes()
    out = []
    for j, ch in enumerate(chans):
        f = DATA / name / "raw" / f"{ch['id']}.mseed"
        if not f.exists():
            continue
        st = read(str(f)).merge(fill_value=0)
        t, e, sr = envelope(st[0], p)
        t = t - ref                                           # s after t_ref
        qm = quake_mask(t + ref, ch, quakes, p)
        w0, w1 = early[j], late[j]
        nz = (t >= w0 - p["noise_s"]) & (t < w0) & ~qm
        win = (t >= w0) & (t <= w1) & ~qm
        if nz.sum() < 10 * sr or win.sum() == 0:
            continue
        noise = float(np.median(e[nz])); burst = float(e[nz].max())
        out.append(dict(ch, j=j, t=t, e=e, qm=qm, noise=noise, burst=burst, w=(w0, w1), X=X[j]))
    return out, cfg


def best_in(s, a, b, p=P):
    m = (s["t"] >= a) & (s["t"] <= b) & ~s["qm"]
    if not m.any():
        return None
    idx = np.nonzero(m)[0]
    i = idx[np.argmax(s["e"][idx])]
    on, sw = onset_swing(s["t"], s["e"], i, s["noise"], p)
    return dict(i=i, peak=float(s["e"][i]), snr=float(s["e"][i] / s["noise"]),
                burst_ratio=float(s["e"][i] / s["burst"]), t_on=float(on), t_sw=float(sw))


def plane_resid(x, t, xi, ti):
    """time of station i minus the plane through (x, t), and whether i is inside their hull."""
    A = np.column_stack([x[:, 0], x[:, 1], np.ones(len(x))])
    c, *_ = np.linalg.lstsq(A, t, rcond=None)
    pred = c[0] * xi[0] + c[1] * xi[1] + c[2]
    inside = False
    try:
        from scipy.spatial import Delaunay
        inside = Delaunay(x[:, :2]).find_simplex(xi[:2]) >= 0
    except Exception:
        pass
    return ti - pred, inside


def pick(name="sz15", p=P, verbose=True):
    S, cfg = first_pass(name, p=p)
    for s in S:
        s["c"] = best_in(s, *s["w"], p)
    cand = [s for s in S if s["c"] and s["c"]["snr"] >= p["cand_k"] and s["c"]["burst_ratio"] >= p["cand_burst"]]
    seeds = [s for s in cand if s["c"]["snr"] >= p["seed_k"] and s["c"]["burst_ratio"] >= p["seed_burst"]]
    if verbose:
        print(f"{len(S)} stations, {len(cand)} candidates, {len(seeds)} raw seeds")

    def bad_score(i, sd):
        X = np.array([s["X"] for s in sd]); T = np.array([s["c"]["t_on"] for s in sd])
        dk = np.linalg.norm(X[:, :2] - X[i, :2], axis=1)
        nb = np.nonzero((dk <= p["hull_km"]) & (dk > 0))[0]
        if len(nb) < p["min_nb"]:
            return 1e9, "isolated"
        caus = np.abs(T[nb] - T[i]) > dk[nb] / p["c_min"] + p["causal_pad"]
        if caus.mean() > 0.5:
            return 1e6 + caus.sum(), "causal"
        if len(nb) >= 3:
            r, inside = plane_resid(X[nb], T[nb], X[i], T[i])
            if inside and r > p["late_s"]:
                return 1e3 + r, "late"
        return 0.0, ""

    sd = list(seeds)
    while True:
        sc = [bad_score(i, sd) for i in range(len(sd))]
        w = int(np.argmax([x[0] for x in sc])) if sd else -1
        if not sd or sc[w][0] <= 0:
            break
        if verbose:
            print(f"  drop seed {sd[w]['station']}: {sc[w][1]}")
        sd.pop(w)
    seed_ids = {s["id"] for s in sd}
    picked = {s["id"]: dict(src="seed", **s["c"]) for s in sd}
    # grow outward
    for it in range(20):
        new = 0
        # only SEEDS anchor the search (weak grown picks never do)
        Xs = np.array([s["X"] for s in S if s["id"] in seed_ids]); Ts = np.array([picked[s["id"]]["t_on"] for s in S if s["id"] in seed_ids])
        for s in S:
            if s["id"] in picked:
                continue
            dk = np.linalg.norm(Xs[:, :2] - s["X"][:2], axis=1)
            nb = np.argsort(dk)[:p["min_nb"]]
            nb = nb[dk[nb] <= p["hull_km"]]
            if len(nb) == 0:
                continue
            a = max(Ts[nb] - dk[nb] / p["c_min"]); b = min(Ts[nb] + dk[nb] / p["c_min"])
            a, b = max(a, s["w"][0]), min(b, s["w"][1])
            if b <= a:
                continue
            c = best_in(s, a, b, p)
            if c is not None:
                # LOCAL noise: the envelope in the local_s before this search interval
                lm = (s["t"] >= a - p["local_s"]) & (s["t"] < a) & ~s["qm"]
                if lm.sum() > 10:
                    c["local_noise"] = float(np.median(s["e"][lm]))
                    c["peak_local"] = c["peak"] / c["local_noise"]
                else:
                    c = None
            nb40 = np.nonzero(dk <= p["hull_km"])[0]
            if c and c["peak"] >= p["grow_k"] * max(s["noise"], c["local_noise"]) and len(nb40) >= 3:
                # same one-sided convexity test as the seeds: not > late_s LATER than
                # the plane through its nearby seeds (when inside their hull)
                r_late, inside = plane_resid(Xs[nb40], Ts[nb40], s["X"], c["t_on"])
                if inside and r_late > p["late_s"]:
                    continue
            if c and c["peak"] >= p["grow_k"] * max(s["noise"], c["local_noise"]):
                picked[s["id"]] = dict(src="grown", **c); new += 1
                if c["snr"] >= p["seed_k"] and c["burst_ratio"] >= p["seed_burst"]:
                    seed_ids.add(s["id"])          # strong new picks become seeds
        if verbose:
            print(f"  grow pass {it}: +{new}")
        if not new:
            break
    rows = []
    ref = UTCDateTime(cfg.t_ref)
    for s in S:
        r = dict(id=s["id"], station=s["station"], lat=s["lat"], lon=s["lon"], elev=s["elev"])
        if s["id"] in picked:
            c = picked[s["id"]]
            lo, hi = c["t_on"] - p["pad"], c["t_sw"] + p["pad"]
            if hi - lo > p["max_w"]:
                r.update(status="ambiguous", why=f"window {hi - lo:.2f} s > {p['max_w']}")
            else:
                r.update(status="detect", src=c["src"], snr=c["snr"], t_lo=str(ref + lo), t_hi=str(ref + hi),
                         t_on_rel=lo + p["pad"])
        else:
            r.update(status="ambiguous", why="no pick")
        rows.append(r)
    (DATA / name / "stations.json").write_text(json.dumps(rows, indent=1))
    nd = sum(r["status"] == "detect" for r in rows)
    if verbose:
        w = [UTCDateTime(r["t_hi"]) - UTCDateTime(r["t_lo"]) for r in rows if r["status"] == "detect"]
        print(f"{nd} picks; window width median {np.median(w):.2f} s, range {min(w):.2f}-{max(w):.2f}")
    return rows


if __name__ == "__main__":
    pick(sys.argv[1] if len(sys.argv) > 1 else "sz15")
