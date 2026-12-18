"""
Recover the ORIGINAL 72-pick set from the record-section figure in reentry_poc.html
(orange dots = boom times used in the search; y = km from the TLE track, x = s after 08:46).
Each dot is matched to the station at that distance whose waveform has a boom onset at that
time; the pick window is then re-measured from the waveform with the picker's own rule.
"""
import json, sys
import numpy as np
from obspy import UTCDateTime, read
from reentry.seismic import config_for, station_xyz
from reentry.seismic_fetch import DATA
from reentry.seismic_picks import P, envelope, onset_swing

AZ, YL = 64.38, 2.0          # figure's TLE line, fitted to station distances

def run(name="sz15", tol_km=0.4, verbose=True):
    cfg = config_for(name); ref = UTCDateTime(cfg.t_ref)
    dots = json.loads((DATA / name / "meta" / "orig_dots.json").read_text())
    ch = json.loads((DATA / name / "meta" / "channels.json").read_text())
    X = station_xyz(ch, cfg); a = np.radians(AZ)
    yst = X[:, 0] * -np.cos(a) + X[:, 1] * np.sin(a) - YL
    env = {}
    rows, unmatched, used = [], [], set()
    for t, y in sorted(dots, key=lambda d: d[0]):
        cand = np.nonzero(np.abs(yst - y) < tol_km)[0]
        best = None
        for j in cand:
            if ch[j]["id"] in used: continue
            f = DATA / name / "raw" / f"{ch[j]['id']}.mseed"
            if not f.exists(): continue
            if j not in env:
                st = read(str(f)).merge(fill_value=0); tt, e, sr = envelope(st[0]); env[j] = (tt - (ref - UTCDateTime(0)), e)
            tt, e = env[j]
            nz = (tt > t - 330) & (tt < t - 30); noise = np.median(e[nz])
            w = (tt >= t - 1.5) & (tt <= t + 2.5)
            if not w.any(): continue
            i = np.nonzero(w)[0][np.argmax(e[w])]
            snr = e[i] / noise
            if best is None or snr > best[1]: best = (j, snr, i, noise)
        if best is None or best[1] < 3:
            unmatched.append((round(t, 1), round(y, 1), [ch[j]["station"] for j in cand])); continue
        j, snr, i, noise = best; used.add(ch[j]["id"])
        tt, e = env[j]
        on, sw = onset_swing(tt, e, i, noise)
        lo, hi = on - P["pad"], sw + P["pad"]
        rows.append(dict(id=ch[j]["id"], station=ch[j]["station"], lat=ch[j]["lat"], lon=ch[j]["lon"], elev=ch[j]["elev"],
                         status="detect", src="orig_fig", snr=float(snr), dot_t=t, dot_y=y, y_sta=float(yst[j]),
                         t_lo=str(ref + lo), t_hi=str(ref + hi)))
    if verbose:
        print(f"{len(rows)} of {len(dots)} dots matched; unmatched: {len(unmatched)}")
        for u in unmatched: print("  ", u)
        d = [r["dot_t"] - (UTCDateTime(r["t_lo"]) - ref) for r in rows]
        print("dot t minus our t_lo: median %.2f s, p10 %.2f, p90 %.2f" % tuple(np.percentile(d, [50, 10, 90])))
    return rows, unmatched

if __name__ == "__main__":
    rows, un = run()
    (DATA / "sz15" / "stations_orig.json").write_text(json.dumps(rows, indent=1))
