"""3D GIF of the line-hypothesis descent stage (line_tracks.py).

Fixed viewpoint; each candidate line is highlighted in turn (one per hold of
frames) against the faint background of all candidate gates, with the ARES truth
as a red vertical line and the radar at the origin. Use --mode rotate for a
spinning view of all candidates at once instead.
"""
import argparse
import math
import os
import re
from pathlib import Path

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import animation

import sys
sys.path.append(str(Path(__file__).parent))
from signature_detector import detect_file
from line_tracks import detect_tracks, _enu_km, _layer_ids

import warnings
warnings.filterwarnings('ignore')

DEG = math.pi / 180.0
FN_RE = re.compile(r"(\w{4})(\d{8})_(\d{6})")
PALETTE = ['#e6194B', '#3cb44b', '#4363d8', '#f58231', '#911eb4', '#42d4f4']


def main():
    import yaml
    ap = argparse.ArgumentParser()
    ap.add_argument('path')
    ap.add_argument('--top', type=int, default=6)
    ap.add_argument('--events', default='falls_events.yaml')
    ap.add_argument('--out', default=None)
    ap.add_argument('--max-bg', type=int, default=4000)
    ap.add_argument('--mode', choices=['cycle', 'rotate'], default='cycle')
    ap.add_argument('--hold', type=int, default=10, help='frames per candidate (cycle)')
    ap.add_argument('--frames', type=int, default=60, help='total frames (rotate)')
    args = ap.parse_args()

    import pyart
    radar = pyart.io.read(args.path)
    rlat = float(radar.latitude['data'][0]); rlon = float(radar.longitude['data'][0])
    dets = [d for d in detect_file(args.path, max_targets=100000) if d['alt_m'] >= 300.0]
    P = _enu_km(dets)
    layer, n_layers = _layer_ids(dets)
    tracks = detect_tracks(args.path)

    st, date = FN_RE.search(os.path.basename(args.path)).group(1, 2)
    ev = yaml.safe_load(open(args.events))
    truth_xyz = None
    for e in ev['events']:
        loc = e.get('location', {})
        if loc.get('latitude') and date == e['date'].replace('-', '') and st in e.get('radar_stations', []):
            tn = (loc['latitude'] - rlat) * 111.32
            te = (loc['longitude'] - rlon) * 111.32 * math.cos(rlat * DEG)
            truth_xyz = (te, tn, e['name'])
            break

    rng = np.random.default_rng(0)
    sel = rng.choice(len(P), min(args.max_bg, len(P)), replace=False)
    zmax = float(P[:, 2].max())
    xlim = (P[:, 0].min(), P[:, 0].max())
    ylim = (P[:, 1].min(), P[:, 1].max())
    shown = tracks[:args.top]

    fig = plt.figure(figsize=(9, 7))
    ax = fig.add_subplot(111, projection='3d')

    def draw_base():
        ax.clear()
        ax.scatter(P[sel, 0], P[sel, 1], P[sel, 2], c=layer[sel], cmap='Greys',
                   s=2, alpha=0.18)
        ax.scatter([0], [0], [0], c='k', marker='D', s=40)
        if truth_xyz:
            te, tn, name = truth_xyz
            ax.plot([te, te], [tn, tn], [0, zmax], color='red', lw=3,
                    label=f"truth: {name}")
        ax.set_xlim(*xlim); ax.set_ylim(*ylim); ax.set_zlim(0, zmax)
        ax.set_xlabel('East (km)'); ax.set_ylabel('North (km)'); ax.set_zlabel('Alt (km)')

    def update(i):
        rank = i // args.hold
        t = shown[rank]
        c = PALETTE[rank % len(PALETTE)]
        f = t['features']
        draw_base()
        a, b = np.array(t['viz']['a']), np.array(t['viz']['b'])
        d = b - a
        seg = np.array([a - 1.5 * d, b + 1.5 * d])
        ax.plot(seg[:, 0], seg[:, 1], seg[:, 2], color=c, lw=2.5, ls='--')
        M = np.array(t['viz']['members_enu'])
        ax.scatter(M[:, 0], M[:, 1], M[:, 2], color=c, s=14)
        ax.view_init(elev=16, azim=-72)
        ax.set_title(f"{os.path.basename(args.path)}  |  candidate #{rank+1}/"
                     f"{len(shown)}  score {t['score']:.2f}\n{f['n_elev']} beams  "
                     f"incl {f['line_incl_deg']:.0f}°  rms {f['line_rms_km']:.1f}km  "
                     f"h/beam {f['line_horiz_run_per_beam_km']:.0f}km", fontsize=10)
        ax.legend(loc='upper left', fontsize=8)
        return []

    if args.mode == 'rotate':
        draw_base()
        for rank, t in enumerate(shown):
            c = PALETTE[rank % len(PALETTE)]
            a, b = np.array(t['viz']['a']), np.array(t['viz']['b'])
            dd = b - a
            seg = np.array([a - 1.5 * dd, b + 1.5 * dd])
            ax.plot(seg[:, 0], seg[:, 1], seg[:, 2], color=c, lw=2, ls='--')
            M = np.array(t['viz']['members_enu'])
            ax.scatter(M[:, 0], M[:, 1], M[:, 2], color=c, s=10)
        ax.legend(loc='upper left', fontsize=8)
        rot = lambda i: (ax.view_init(elev=18, azim=i * 360 / args.frames), [])[1]
        anim = animation.FuncAnimation(fig, rot, frames=args.frames, blit=False)
    else:
        anim = animation.FuncAnimation(fig, update, frames=args.hold * len(shown),
                                       blit=False)
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..',
                                   f"line_tracks_{st}_{date}.gif")
    anim.save(out, writer=animation.PillowWriter(fps=15))
    plt.close()
    print(f"Wrote {out}  ({len(dets)} gates, {len(tracks)} candidates)")


if __name__ == '__main__':
    main()
