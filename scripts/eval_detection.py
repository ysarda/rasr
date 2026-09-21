"""
Detection-framed evaluation (per-scan / per-event confidence).

The localization question ("which track is the fall") is hard: the fall must
outrank every biota thread and aircraft in the scan. The DETECTION question
("does this scan / event contain a fall") is easier and is the deployable
product -- one good candidate anywhere carries the decision. This eval measures
the latter.

Method:
  1. Grouped-CV out-of-fold GBT probability per candidate track (held-out events,
     same model/config as train_classifier -- the honest per-track fall score).
  2. Pool tracks -> a confidence per unit by MAX (does ANY candidate look like a
     fall):
       - per NULL SCAN  = max prob over that null file's tracks   (false alarms)
       - per EVENT      = max prob over the event's near-truth tracks (any scan)
  3. Report detection ROC/PR (rank events above null scans) and a sweep of
     EVENT RECALL vs per-null-scan FALSE-ALARM RATE (-> alarms per 1000 scans).

Events whose filter yields no near-truth candidate are undetectable by
construction and are listed separately (they cap recall).
"""

import argparse
import csv
import os
from collections import defaultdict

import numpy as np
import yaml
from sklearn.model_selection import GroupKFold
from sklearn.metrics import roc_auc_score, average_precision_score
from sklearn.utils.class_weight import compute_sample_weight

import sys
from pathlib import Path
sys.path.append(str(Path(__file__).parent))
from train_classifier import make_model

META = {'label', 'group', 'station', 'file', 'dist_km'}


def load_rows(path, holdout_file, max_pos_dist, drop):
    with open(path, newline='') as f:
        rows = list(csv.DictReader(f))
    feat_names = [c for c in rows[0] if c not in META and c not in drop]

    held = set()
    if holdout_file and os.path.exists(holdout_file):
        h = yaml.safe_load(open(holdout_file))
        held = {n for lst in h['strata'].values() for n in lst}

    X, y, groups, files, dist = [], [], [], [], []
    for r in rows:
        lab = int(r['label'])
        grp = r['group']
        if grp in held:                     # holdout event -> excluded
            continue
        d = float(r['dist_km']) if r['dist_km'] else np.nan
        if lab == 1 and max_pos_dist is not None and d > max_pos_dist:
            continue
        X.append([float(r[c]) for c in feat_names])
        y.append(lab); groups.append(grp); files.append(r['file']); dist.append(d)
    return (np.array(X), np.array(y), np.array(groups), np.array(files),
            np.array(dist), feat_names, held)


def oof_probs(X, y, groups, folds=5):
    n_splits = min(folds, len(set(groups[y == 1])))
    gkf = GroupKFold(n_splits=n_splits)
    oof = np.full(len(y), np.nan)
    for tr, te in gkf.split(X, y, groups):
        m = make_model()
        m.fit(X[tr], y[tr], sample_weight=compute_sample_weight('balanced', y[tr]))
        oof[te] = m.predict_proba(X[te])[:, 1]
    return oof


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default='data/tracks.csv')
    ap.add_argument('--events', default='falls_events.yaml')
    ap.add_argument('--holdout', default='holdout_events.yaml')
    ap.add_argument('--max_pos_dist', type=float, default=5.0)
    ap.add_argument('--drop', default='alt_max_m,alt_min_m')
    ap.add_argument('--folds', type=int, default=5)
    args = ap.parse_args()

    drop = tuple(s for s in args.drop.split(',') if s)
    X, y, groups, files, dist, feats, held = load_rows(
        args.data, args.holdout, args.max_pos_dist, drop)

    oof = oof_probs(X, y, groups, args.folds)

    # pool to confidences
    event_conf = defaultdict(float)
    for i in np.where(y == 1)[0]:
        event_conf[groups[i]] = max(event_conf[groups[i]], oof[i])
    null_conf = defaultdict(float)
    for i in np.where(y == 0)[0]:
        null_conf[files[i]] = max(null_conf[files[i]], oof[i])

    # catalog events (minus holdout) and which have >=1 near-truth candidate
    ev = yaml.safe_load(open(args.events))
    catalog = [e['name'] for e in ev['events']
               if e.get('location', {}).get('latitude') is not None
               and e['name'] not in held]
    detectable = set(event_conf)
    no_cand = [n for n in catalog if n not in detectable]

    ec = np.array([event_conf[n] for n in detectable])
    nc = np.array(list(null_conf.values()))

    # detection AUC: rank events (positive) above null scans (negative)
    labels = np.r_[np.ones(len(ec)), np.zeros(len(nc))]
    scores = np.r_[ec, nc]
    roc = roc_auc_score(labels, scores)
    pr = average_precision_score(labels, scores)

    print("=" * 68)
    print("DETECTION EVAL (per-scan / per-event confidence, GBT OOF probs)")
    print(f"  dev events with candidates : {len(detectable)}/{len(catalog)}  "
          f"(holdout {len(held)} excluded)")
    print(f"  null scans (false-alarm set): {len(nc)}")
    print(f"  detection ROC-AUC (events vs null scans): {roc:.3f}")
    print(f"  detection PR-AUC : {pr:.3f}   (baseline {labels.mean():.3f})")
    print("=" * 68)

    N = len(catalog)                                  # recall over ALL dev events
    print(f"{'thresh':>7}{'event_recall':>14}{'(of cand)':>12}"
          f"{'null_FA_rate':>14}{'alarms/1000':>13}")
    for T in [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]:
        hit_all = int((ec >= T).sum())
        rec_all = hit_all / N
        rec_cand = hit_all / max(len(ec), 1)
        fa = (nc >= T).mean()
        print(f"{T:>7.2f}{rec_all:>10.2f} {hit_all:>2}/{N:<3}{rec_cand:>11.2f}"
              f"{fa:>14.3f}{fa*1000:>13.0f}")
    print("=" * 68)
    if no_cand:
        print(f"Undetectable (0 near-truth candidates from the filter), "
              f"capping recall at {len(detectable)}/{N}:")
        print("  " + ", ".join(no_cand))


if __name__ == '__main__':
    main()
