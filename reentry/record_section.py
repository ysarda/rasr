import json, sys
import numpy as np
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from obspy import UTCDateTime, read
from reentry.seismic import config_for, station_xyz
from reentry.seismic_fetch import DATA
from reentry.seismic_picks import envelope

def plot(name="sz15", out="record_section.png", az=64.45, y0=2.3):
    cfg = config_for(name); ref = UTCDateTime(cfg.t_ref)
    rows = json.loads((DATA / name / "stations.json").read_text())
    X = station_xyz(rows, cfg)
    a = np.radians(az); y = X[:, 0] * -np.cos(a) + X[:, 1] * np.sin(a) - y0
    fig, ax = plt.subplots(figsize=(16, 11))
    for r, yy in zip(rows, y):
        if abs(yy) > 115: continue
        st = read(str(DATA / name / "raw" / f"{r['id']}.mseed")).merge(fill_value=0)
        tr = st[0].copy(); tr.trim(ref - 10, ref + 310)
        tr.detrend("demean"); tr.filter("bandpass", freqmin=2, freqmax=20, zerophase=True)
        d = tr.data / (np.percentile(np.abs(tr.data), 99.5) + 1e-9)
        t = np.arange(len(d)) / tr.stats.sampling_rate + (tr.stats.starttime - ref)
        ax.plot(t, yy + 1.2 * np.clip(d, -1, 1), lw=0.3, color="#2a72d6")
        if r["status"] == "detect":
            ax.plot(UTCDateTime(r["t_lo"]) - ref + 0.25, yy, "o", color="#e8642c", ms=5)
            ax.text(305, yy, r["station"], fontsize=6)
    ax.axhline(0, ls="--", color="k", lw=1)
    ax.set_xlim(-10, 310); ax.set_xlabel("seconds after 08:46:00 UTC"); ax.set_ylabel("km from TLE track (approx)")
    fig.savefig(out, dpi=80, bbox_inches="tight")

if __name__ == "__main__":
    plot(*sys.argv[1:2])
