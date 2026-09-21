"""
Temporal-persistence experiment (label-free biota discriminator).

Hypothesis: a debris fall is TRANSIENT -- it shows up in ~1-3 consecutive volumes
(5-15 min) and is gone. Biota (birds/bats/insects) is PERSISTENT -- the same
airspace stays lit for hours around dusk/dawn. If true, "how many neighbouring
volumes also have a detection at this spot" separates falls from the biota flood
with zero new labels and no ML.

We test it INSIDE each event's own consecutive-volume series (data/positive/<ST>),
which already contains both classes:
  - the fall   = the detection cluster nearest the ARES truth   (label 1)
  - the biota  = every other detection cluster in the same scan  (label 0)
Same station, same night, same volumes -> a controlled comparison, no downloads.

Method per event (station+date with >= MIN_VOL volumes and a truth fix):
  1. detect_file() every volume (cached); keep dets with alt >= 300 m.
  2. Reference volume = the one whose nearest detection to truth is closest
     (<= REF_MAX_KM). Its truth-nearest det defines the fall cluster centroid.
  3. Grid the reference volume's dets into CELL_KM cells -> biota cluster centroids.
  4. persistence(centroid) = fraction of the OTHER volumes that contain a
     detection within MATCH_KM horizontally (advection-tolerant).
  5. Fall score = 1 - persistence.  Pool all clusters across events and measure
     how well the score ranks the fall above biota (ROC-AUC), plus per-event
     "does the fall have the lowest persistence in its scan" rate.

Usage:
  python scripts/temporal_persistence.py                 # all eligible events
  python scripts/temporal_persistence.py --match_km 8    # looser advection match
"""
import argparse
import json
import math
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import yaml

sys.path.append(str(Path(__file__).parent))
from signature_detector import detect_file, haversine_km  # noqa: E402

import warnings
warnings.filterwarnings('ignore')

FN_RE = re.compile(r"(\w{4})(\d{8})_(\d{6})")
CACHE_DIR = Path(os.environ.get('TEMP', '/tmp')) / 'rasr_persist_cache'
CACHE_DIR.mkdir(parents=True, exist_ok=True)


def load_events(path):
    ev = yaml.safe_load(open(path))
    out = {}
    for e in ev['events']:
        loc = e.get('location', {})
        if loc.get('latitude') is None:
            continue
        d = e['date'].replace('-', '')
        for st in e.get('radar_stations', []):
            out[(st, d)] = (e['name'], loc['latitude'], loc['longitude'])
    return out


def volume_time(fn):
    m = FN_RE.search(fn)
    return m.group(3) if m else None


def cached_dets(path):
    """detect_file with alt>=300 m, cached to JSON keyed by filename+mtime."""
    p = Path(path)
    key = f"{p.name}_{int(p.stat().st_mtime)}.json"
    cf = CACHE_DIR / key
    if cf.exists():
        return json.loads(cf.read_text())
    dets = [d for d in detect_file(str(path), max_targets=100000)
            if d['alt_m'] >= 300.0]
    slim = [{'lat': d['lat'], 'lon': d['lon'], 'refl': d['reflectivity'],
             'rho': d['rhohv']} for d in dets]
    cf.write_text(json.dumps(slim))
    return slim


def grid_centroids(dets, cell_km):
    """Collapse dets to cell centroids; returns list of (lat, lon, n)."""
    if not dets:
        return []
    lat0 = np.mean([d['lat'] for d in dets])
    kx = 111.32 * math.cos(lat0 * math.pi / 180.0)
    cells = defaultdict(list)
    for d in dets:
        cx = int(round(d['lon'] * kx / cell_km))
        cy = int(round(d['lat'] * 111.32 / cell_km))
        cells[(cx, cy)].append(d)
    out = []
    for members in cells.values():
        out.append((np.mean([m['lat'] for m in members]),
                    np.mean([m['lon'] for m in members]), len(members)))
    return out


def persistence(clat, clon, others, match_km):
    """Fraction of other volumes with a detection within match_km of (clat,clon)."""
    if not others:
        return float('nan')
    hits = 0
    for dets in others:
        if any(haversine_km(clat, clon, d['lat'], d['lon']) <= match_km
               for d in dets):
            hits += 1
    return hits / len(others)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pos_dir', default='data/positive')
    ap.add_argument('--events', default='falls_events.yaml')
    ap.add_argument('--min_vol', type=int, default=5)
    ap.add_argument('--cell_km', type=float, default=5.0)
    ap.add_argument('--match_km', type=float, default=6.0)
    ap.add_argument('--ref_max_km', type=float, default=20.0,
                    help='max truth distance for a volume to count as the fall scan')
    args = ap.parse_args()

    truth = load_events(args.events)

    # group downloaded volumes by (station, date)
    groups = defaultdict(list)
    for st_dir in sorted(Path(args.pos_dir).iterdir()):
        if not st_dir.is_dir():
            continue
        for f in st_dir.iterdir():
            if not FN_RE.search(f.name) or f.name.endswith('_MDM'):
                continue
            m = FN_RE.search(f.name)
            groups[(m.group(1), m.group(2))].append(f)

    p_truth, p_biota_all, rows = [], [], []
    per_event = []
    skipped = []

    for (st, date), files in sorted(groups.items()):
        key = (st, date)
        if key not in truth:
            continue
        if len(files) < args.min_vol:
            skipped.append((st, date, f"{len(files)} vols < {args.min_vol}"))
            continue
        name, tlat, tlon = truth[key]
        files = sorted(files, key=lambda f: volume_time(f.name))

        vols = [cached_dets(f) for f in files]

        # reference volume: closest approach to truth across the series
        best = (float('inf'), -1, None)
        for i, dets in enumerate(vols):
            if not dets:
                continue
            dmin = min(haversine_km(tlat, tlon, d['lat'], d['lon']) for d in dets)
            if dmin < best[0]:
                nearest = min(dets, key=lambda d: haversine_km(tlat, tlon,
                                                               d['lat'], d['lon']))
                best = (dmin, i, nearest)
        dmin, ref_i, fall_det = best
        if ref_i < 0 or dmin > args.ref_max_km:
            skipped.append((st, date, f"no near-truth cand (min {dmin:.0f} km)"))
            continue

        others = [v for j, v in enumerate(vols) if j != ref_i]
        # fall cluster persistence
        pf = persistence(fall_det['lat'], fall_det['lon'], others, args.match_km)
        # biota cluster persistences (all other cells in the reference volume)
        cents = grid_centroids(vols[ref_i], args.cell_km)
        pb = []
        for clat, clon, n in cents:
            if haversine_km(clat, clon, fall_det['lat'], fall_det['lon']) < args.cell_km:
                continue  # skip the fall's own cell
            pv = persistence(clat, clon, others, args.match_km)
            if not math.isnan(pv):
                pb.append(pv)
                p_biota_all.append(pv)
                rows.append((0, 1 - pv))
        p_truth.append(pf)
        rows.append((1, 1 - pf))
        rank = int(np.sum(np.array(pb) < pf))  # biota strictly more transient
        per_event.append((name, st, len(files), dmin, pf,
                          np.median(pb) if pb else float('nan'), len(pb), rank))

    # ---------------- report ----------------
    print("=" * 92)
    print("TEMPORAL PERSISTENCE  (fall = transient?  biota = persistent?)")
    print(f"  match radius {args.match_km} km   cell {args.cell_km} km   "
          f"min volumes {args.min_vol}")
    print("=" * 92)
    hdr = (f"{'event':30}{'ST':>5}{'nvol':>5}{'d_truth':>8}"
           f"{'p_fall':>8}{'p_biota~':>9}{'nbiota':>7}{'#biota<fall':>12}")
    print(hdr)
    print("-" * 92)
    for name, st, nv, dmin, pf, pbm, nb, rank in sorted(per_event, key=lambda r: r[4]):
        print(f"{name[:29]:30}{st:>5}{nv:>5}{dmin:>8.1f}{pf:>8.2f}"
              f"{pbm:>9.2f}{nb:>7}{rank:>12}")
    print("-" * 92)

    p_truth = np.array(p_truth)
    p_biota_all = np.array(p_biota_all)
    print(f"events used            : {len(p_truth)}")
    print(f"fall persistence       : median {np.nanmedian(p_truth):.2f}  "
          f"mean {np.nanmean(p_truth):.2f}  "
          f"(fraction of neighbour volumes that also light up at the fall spot)")
    print(f"biota persistence      : median {np.nanmedian(p_biota_all):.2f}  "
          f"mean {np.nanmean(p_biota_all):.2f}  (n={len(p_biota_all)} clusters)")

    # pooled separation: does (1 - persistence) rank the fall above biota?
    try:
        from sklearn.metrics import roc_auc_score
        y = np.array([r[0] for r in rows])
        s = np.array([r[1] for r in rows])
        ok = ~np.isnan(s)
        auc = roc_auc_score(y[ok], s[ok])
        print(f"pooled ROC-AUC (persistence alone, fall vs biota): {auc:.3f}")
    except Exception as e:
        print("AUC skipped:", e)

    # per-event: is the fall the most transient thing in its scan?
    ranks = [r[7] for r in per_event]
    nb = [r[6] for r in per_event]
    strict_win = sum(1 for r, n in zip(ranks, nb) if r == 0)
    print(f"fall is the MOST transient cluster in its scan: "
          f"{strict_win}/{len(per_event)} events")
    if skipped:
        print(f"\nskipped {len(skipped)} groups (few volumes / no near-truth cand):")
        for st, d, why in skipped[:20]:
            print(f"  {st} {d}: {why}")


if __name__ == '__main__':
    main()
