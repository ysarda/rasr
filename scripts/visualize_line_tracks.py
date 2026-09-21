"""
Interactive 3D view of the line-hypothesis descent stage (line_tracks.py).

Renders, in true physical space (east, north, altitude km relative to the radar):
  - all candidate gates as faint dots, colored by elevation beam ("layer")
  - the top-K line-track candidates: each hypothesis line (dashed) plus its
    supporting member gates (solid, one color per candidate)
  - the ARES truth location as a vertical reference line
  - the radar at the origin

This is the picture to check the "line from a point through the layers below"
idea against reality: rotate it to see whether the winning lines are compact
steep descents or long shallow threads through biota. Writes a self-contained
HTML file (plotly) you can open in a browser.
"""

import argparse
import math
import os
import re
from pathlib import Path

import numpy as np
import plotly.graph_objects as go
import yaml

import sys
sys.path.append(str(Path(__file__).parent))
from signature_detector import detect_file, haversine_km
from line_tracks import detect_tracks, _enu_km, _layer_ids

import warnings
warnings.filterwarnings('ignore')

DEG = math.pi / 180.0
FN_RE = re.compile(r"(\w{4})(\d{8})_(\d{6})")

PALETTE = ['#e6194B', '#3cb44b', '#4363d8', '#f58231', '#911eb4', '#42d4f4',
           '#f032e6', '#bfef45', '#fabed4', '#469990']


def truth_enu(radar_lat, radar_lon, tlat, tlon):
    n = (tlat - radar_lat) * 111.32
    e = (tlon - radar_lon) * 111.32 * math.cos(radar_lat * DEG)
    return e, n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('path')
    ap.add_argument('--top', type=int, default=6, help='line candidates to draw')
    ap.add_argument('--events', default='falls_events.yaml')
    ap.add_argument('--out', default=None)
    ap.add_argument('--max-bg', type=int, default=8000, help='max background gates plotted')
    args = ap.parse_args()

    import pyart
    radar = pyart.io.read(args.path)
    rlat = float(radar.latitude['data'][0])
    rlon = float(radar.longitude['data'][0])

    dets = [d for d in detect_file(args.path, max_targets=100000) if d['alt_m'] >= 300.0]
    P = _enu_km(dets)
    layer, n_layers = _layer_ids(dets)
    elevs = sorted(set(round(d['elev'], 1) for d in dets))

    tracks = detect_tracks(args.path)

    fig = go.Figure()

    # background candidate gates, colored by beam
    if len(P) > args.max_bg:
        sel = np.random.default_rng(0).choice(len(P), args.max_bg, replace=False)
    else:
        sel = np.arange(len(P))
    fig.add_trace(go.Scatter3d(
        x=P[sel, 0], y=P[sel, 1], z=P[sel, 2], mode='markers',
        marker=dict(size=1.5, color=layer[sel], colorscale='Greys', opacity=0.35,
                    colorbar=dict(title='beam', x=1.02)),
        name='candidate gates', hoverinfo='skip'))

    # top line candidates
    for rank, t in enumerate(tracks[:args.top]):
        c = PALETTE[rank % len(PALETTE)]
        v = t['viz']
        a, b = np.array(v['a']), np.array(v['b'])
        d = b - a
        seg = np.array([a - 1.5 * d, b + 1.5 * d])       # extend the line a bit
        f = t['features']
        label = (f"#{rank+1} score {t['score']:.2f} | {f['n_elev']}beam "
                 f"incl {f['line_incl_deg']:.0f}° rms {f['line_rms_km']:.1f} "
                 f"h/beam {f['line_horiz_run_per_beam_km']:.1f}km")
        fig.add_trace(go.Scatter3d(
            x=seg[:, 0], y=seg[:, 1], z=seg[:, 2], mode='lines',
            line=dict(color=c, width=4, dash='dash'), name=label))
        M = np.array(v['members_enu'])
        fig.add_trace(go.Scatter3d(
            x=M[:, 0], y=M[:, 1], z=M[:, 2], mode='markers',
            marker=dict(size=3, color=c), showlegend=False, hoverinfo='skip'))

    # radar origin
    fig.add_trace(go.Scatter3d(x=[0], y=[0], z=[0], mode='markers',
                               marker=dict(size=5, color='black', symbol='diamond'),
                               name='radar'))

    # truth location (vertical reference)
    st, date = FN_RE.search(os.path.basename(args.path)).group(1, 2)
    ev = yaml.safe_load(open(args.events))
    truth = None
    for e in ev['events']:
        loc = e.get('location', {})
        if loc.get('latitude') is None:
            continue
        if date == e['date'].replace('-', '') and st in e.get('radar_stations', []):
            truth = (e['name'], loc['latitude'], loc['longitude'])
            break
    if truth:
        te, tn = truth_enu(rlat, rlon, truth[1], truth[2])
        zmax = float(P[:, 2].max()) if len(P) else 10
        fig.add_trace(go.Scatter3d(
            x=[te, te], y=[tn, tn], z=[0, zmax], mode='lines',
            line=dict(color='red', width=6), name=f'ARES truth: {truth[0]}'))

    title = f"Line tracks | {os.path.basename(args.path)} | {n_layers} beams {elevs[:6]}"
    fig.update_layout(
        title=title,
        scene=dict(xaxis_title='East (km)', yaxis_title='North (km)',
                   zaxis_title='Altitude (km)', aspectmode='data'),
        legend=dict(x=0, y=1, font=dict(size=10)))

    out = args.out or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), '..',
        f"line_tracks_{st}_{date}.html")
    fig.write_html(out)
    print(f"Wrote {out}  ({len(dets)} gates, {len(tracks)} line candidates)")
    for rank, t in enumerate(tracks[:args.top], 1):
        f = t['features']
        dmin = (min(haversine_km(truth[1], truth[2], la, lo)
                    for la, lo in t['members_latlon']) if truth else float('nan'))
        print(f"  #{rank} score {t['score']:.3f}  {f['n_elev']}beam  "
              f"incl {f['line_incl_deg']:.0f}deg  rms {f['line_rms_km']:.2f}km  "
              f"h/beam {f['line_horiz_run_per_beam_km']:.1f}km  dist_truth {dmin:.1f}km")


if __name__ == '__main__':
    main()
