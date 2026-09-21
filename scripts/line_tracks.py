"""
Line-hypothesis descent stage (RANSAC/Hough-style), an alternative to the
grid-hash clustering in descent_coherence.py.

A falling object crossing the elevation beams of one volume traces an
approximately straight 3D path (steep descent, wind drift). This stage finds
that path by hypothesis-and-verify:

  1. Convert every candidate gate to a TRUE 3D position (east, north, up in km)
     via the beam geometry. This is the essential step: the sweeps are nested
     CONES at increasing elevation, not stacked planes, so a gate's altitude and
     horizontal position are coupled through its beam angle. Fitting in (az,
     range, elev) index space would be wrong; fitting in physical ENU is correct
     and makes the angled layers vanish -- each point is simply where it is.
  2. Per beam ("layer"), collapse gates to a few centroid seeds.
  3. For every pair of seeds from different layers, form a 3D line and score it
     by SUPPORT: how many other layers have a seed near the line (inlier tube).
     Nearby clutter/biota that doesn't lie along the line contributes nothing --
     this is what dissolves the biota mega-clusters that horizontal clustering
     fuses the object into.
  4. Keep the top lines (membership NMS), re-collect the RAW gates within the
     tube as the track's members (so the object is re-fused, not left fragmented
     per beam), and fit the members' principal axis for geometry features:
     inclination (steep=fall, flat=aircraft), horizontal run per beam, RMS
     straightness. Inclination is a FEATURE, never a gate -- shallow debris
     re-entries are legitimately non-steep; the classifier decides.

Emits the same track structure as descent_coherence.detect_tracks (score,
features, members_latlon, profile) plus line_* geometry features, so
extract_tracks / train_classifier / eval work unchanged.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np

import sys
sys.path.append(str(Path(__file__).parent))
from signature_detector import detect_file
from descent_coherence import score_track

import warnings
warnings.filterwarnings('ignore')

DEG = math.pi / 180.0


def _enu_km(dets):
    """True 3D position (east, north, up) in km for each detection, from its
    beam angle -- accounts for the nested-cone geometry of the sweeps."""
    az = np.array([d['az'] for d in dets]) * DEG
    el = np.array([d['elev'] for d in dets]) * DEG
    rng = np.array([d['range_km'] for d in dets])
    ground = rng * np.cos(el)                       # horizontal ground range
    east = ground * np.sin(az)
    north = ground * np.cos(az)
    up = np.array([d['alt_m'] for d in dets]) / 1000.0
    return np.column_stack([east, north, up])


def _layer_ids(dets, tol=0.1):
    """Map each detection to a beam index, layers sorted by elevation."""
    key = np.array([round(d['elev'] / tol) for d in dets])
    uniq = sorted(set(key.tolist()))
    remap = {k: i for i, k in enumerate(uniq)}
    return np.array([remap[k] for k in key]), len(uniq)


def _layer_centroids(P, layer, n_layers, seed_km, max_per_layer):
    """Collapse each layer's points to grid-cell centroids (hypothesis seeds).
    Returns centroid positions, their layer index, and the raw det indices that
    make up each centroid's compact clump (so a supporting layer contributes only
    its nearest clump to a line, never the whole horizontal sheet)."""
    C, Clay, Cmem = [], [], []
    for L in range(n_layers):
        idx = np.where(layer == L)[0]
        if idx.size == 0:
            continue
        pts = P[idx]
        cell = np.floor(pts[:, :2] / seed_km).astype(np.int64)
        groups = {}
        for k, c in enumerate(map(tuple, cell)):
            groups.setdefault(c, []).append(k)
        cents = [(pts[m].mean(axis=0), idx[m]) for m in groups.values()]
        cents.sort(key=lambda x: -len(x[1]))         # largest components first
        for pos, mem in cents[:max_per_layer]:
            C.append(pos); Clay.append(L); Cmem.append(mem)
    if not C:
        return np.empty((0, 3)), np.empty(0, int), []
    return np.array(C), np.array(Clay), Cmem


def _point_line_dist(Q, a, b):
    """Perpendicular distance of each row of Q to the line through a, b."""
    d = b - a
    n = np.linalg.norm(d)
    if n < 1e-9:
        return np.full(len(Q), 1e9)
    d = d / n
    w = Q - a
    proj = w @ d
    perp = w - proj[:, None] * d
    return np.linalg.norm(perp, axis=1)


def _line_support(a, b, C, Clay, n_layers, tube_km):
    """For a line through a,b: which centroid (if any) supports it in each layer.
    Returns (n_support_layers, tightness_sum, list of supporting centroid idx)."""
    dist = _point_line_dist(C, a, b)
    n_support, tight, support_idx = 0, 0.0, []
    for L in range(n_layers):
        m = np.where(Clay == L)[0]
        if m.size == 0:
            continue
        k = m[np.argmin(dist[m])]
        if dist[k] < tube_km:
            n_support += 1
            tight += 1.0 - dist[k] / tube_km
            support_idx.append(int(k))
    return n_support, tight, support_idx


def _principal_geometry(M_enu, n_layers_present):
    """PCA principal axis of member points -> inclination, extents, straightness."""
    mu = M_enu.mean(axis=0)
    X = M_enu - mu
    if len(M_enu) < 2:
        return dict(line_incl_deg=0.0, line_rms_km=0.0,
                    line_horiz_extent_km=0.0, line_vert_extent_km=0.0,
                    line_horiz_run_per_beam_km=0.0)
    _, _, Vt = np.linalg.svd(X, full_matrices=False)
    dirn = Vt[0]
    proj = X @ dirn
    extent = float(proj.max() - proj.min())
    perp = X - proj[:, None] * dirn
    rms = float(np.sqrt((perp ** 2).sum(axis=1).mean()))
    incl = math.degrees(math.asin(min(1.0, abs(dirn[2]))))   # 90=vertical, 0=flat
    horiz = math.sqrt(max(0.0, 1.0 - dirn[2] ** 2)) * extent
    vert = abs(dirn[2]) * extent
    return dict(line_incl_deg=incl, line_rms_km=rms,
                line_horiz_extent_km=horiz, line_vert_extent_km=vert,
                line_horiz_run_per_beam_km=horiz / max(n_layers_present, 1))


def detect_tracks(path, seed_km=2.0, tube_km=2.5, min_alt_m=300.0,
                  max_centroids_per_layer=15, top_hyp=60, min_layers=2,
                  nms_jaccard=0.5, **filter_kw):
    filter_kw.setdefault('max_targets', 100000)
    dets = detect_file(path, **filter_kw)
    dets = [d for d in dets if d['alt_m'] >= min_alt_m]
    if len(dets) < 2:
        return []

    P = _enu_km(dets)
    layer, n_layers = _layer_ids(dets)
    if n_layers < min_layers:
        return []
    C, Clay, Cmem = _layer_centroids(P, layer, n_layers, seed_km, max_centroids_per_layer)
    if len(C) < 2:
        return []

    # hypotheses: every centroid pair from different layers (the "line from a
    # point to all points in the layers below", for every starting layer).
    # Members are the supporting clumps (one per layer), NOT every gate in a fat
    # tube -- so a line skimming a biota sheet doesn't inherit the whole sheet.
    hyps = []
    for i in range(len(C)):
        for j in range(i + 1, len(C)):
            if Clay[i] == Clay[j]:
                continue
            ns, tight, sup = _line_support(C[i], C[j], C, Clay, n_layers, tube_km)
            if ns >= min_layers:
                hyps.append((ns, tight, i, j, sup))
    if not hyps:
        return []
    hyps.sort(key=lambda h: (h[0], h[1]), reverse=True)

    # dedupe the best hypotheses by supporting-clump membership overlap
    accepted = []          # (n_support, members frozenset, a, b)
    for ns, tight, i, j, sup in hyps[:top_hyp]:
        members = frozenset(int(k) for s in sup for k in Cmem[s])
        if len({layer[m] for m in members}) < min_layers:
            continue
        dup = False
        for _, prev, _, _ in accepted:
            inter = len(members & prev)
            union = len(members | prev)
            if union and inter / union > nms_jaccard:
                dup = True
                break
        if not dup:
            accepted.append((ns, members, C[i], C[j]))

    tracks = []
    for ns, members, a, b in accepted:
        mlist = [dets[k] for k in members]
        t = score_track(mlist)                       # shared physical features
        M_enu = P[list(members)]
        present = len({layer[k] for k in members})
        geo = _principal_geometry(M_enu, present)
        t['features'].update(geo)
        t['features']['line_support_layers'] = present
        t['features']['line_support_frac'] = present / n_layers
        # line coherence score (soft, for ranking + as a feature): support +
        # straightness + non-met. NOT steepness -- shallow debris is legitimate.
        f = t['features']
        straight = max(0.0, 1.0 - f['line_rms_km'] / tube_km)
        supp = (present - 1) / max(n_layers - 1, 1)
        score = 0.5 * supp + 0.3 * straight + 0.2 * f['non_met']
        t['score'] = float(score)
        t['features']['coherence_score'] = float(score)
        t['viz'] = {'a': a.tolist(), 'b': b.tolist(),
                    'members_enu': M_enu.tolist()}
        tracks.append(t)

    tracks.sort(key=lambda t: t['score'], reverse=True)
    return tracks


def main():
    ap = argparse.ArgumentParser(description='Line-hypothesis descent detector (single file)')
    ap.add_argument('path')
    ap.add_argument('--seed-km', type=float, default=2.0)
    ap.add_argument('--tube-km', type=float, default=2.5)
    ap.add_argument('--min-alt-m', type=float, default=300.0)
    ap.add_argument('--top', type=int, default=5)
    args = ap.parse_args()

    tracks = detect_tracks(args.path, seed_km=args.seed_km, tube_km=args.tube_km,
                           min_alt_m=args.min_alt_m)
    print(f"{len(tracks)} line tracks in {Path(args.path).name}\n")
    for t in tracks[:args.top]:
        f = t['features']
        print(f"score={t['score']:.3f}  beams={f['n_elev']}  gates={f['n_gates']}  "
              f"incl={f['line_incl_deg']:.0f}deg  rms={f['line_rms_km']:.2f}km  "
              f"horiz/beam={f['line_horiz_run_per_beam_km']:.2f}km  "
              f"non_met={f['non_met']:.2f}  alt_span={f['alt_span_m']:.0f}m")


if __name__ == '__main__':
    main()
