"""
Measured winds in the seismic arrival model (ERA5, with HRRR as a check).

WHAT WIND DOES  Sound is carried by the air. While the boom falls from the path to a
  station it drifts with the wind, so the whole arrival pattern is displaced downwind.
  To first order, the arrival time at a station x with wind is the no-wind arrival time
  at x - D, where D is the drift of the sound that reaches x:

      D = (d / dh) * integral from the station's elevation up to the path height of
          (wind / sound speed) dz

  d   = distance from the station to the path (km)
  dh  = height of the path above the station (km); d / dh = 1 / sin(ray elevation)
  The arrival-time change is then

      dT = -( dT/ds * D_along + dT/dy * D_cross )
      dT/ds = 1/V - k tan(gam) dh / d        (moving a station along the track)
      dT/dy = k y / d                         (moving it away from the track)
      k     = sqrt(1 - c^2/V^2) / c           (c, V: the state's sound speed and speed)

  This is the same first-order model the planted-trajectory test (seismic_synth) uses
  to break the solver; there, a uniform crosswind moved the solution sideways by about
  0.37 km per m/s.

SOURCES  ERA5 at 08 and 09 UTC, HRRR at 08 and 09 UTC (HRRR stops near 20 km; above
  that its column is continued with ERA5 of the same hour). Each station uses the
  column at the station's own location (nearest grid point). The correction uses the
  MEAN of the four (source, hour) columns; the spread between them is carried as an
  interval: per station, the largest |dT(source) - dT(mean)|, added to the tolerance.

ABOVE THE REANALYSIS TOP  ERA5 pressure levels stop at 1 hPa (~48 km). Above that
  there is no measurement. The wind there is a single unknown crosswind w_up (m/s,
  + = toward the track's left), held fixed in one run and swept across runs. The
  along-track part of that unknown wind is carried as an interval of +-|w_up_max|.

Sound speed for the drift integral: c = 20.05 sqrt(T) m/s (dry air). The solver's own
sound-speed state c is untouched (it is the path-averaged speed it always was).
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from reentry.seismic_fetch import DATA  # was data/reentry in the original layout
SOURCES = ("era5_08", "era5_09", "hrrr_08", "hrrr_09")
DZ = 0.1                      # km, integration grid
ZMAX = 200.0                  # km


def _column(f, lat, lon):
    """nearest-grid-point column: z (km, ascending), u, v (m/s), T (K)."""
    i = np.unravel_index(np.argmin((f["lat"] - lat) ** 2 + ((f["lon"] - lon) * np.cos(np.radians(lat))) ** 2),
                         f["lat"].shape)
    z = f["z"][(slice(None),) + i] / 1000.0
    o = np.argsort(z)
    return z[o], f["u"][(slice(None),) + i][o], f["v"][(slice(None),) + i][o], f["T"][(slice(None),) + i][o]


def _profiles(lat, lon, files, top_from=None):
    """u, v, T on the DZ grid, for one source; above its top, continued from top_from (or
    left undefined: NaN) - the caller decides."""
    zg = np.arange(0, ZMAX + DZ / 2, DZ)
    z, u, v, T = _column(files, lat, lon)
    out = {k: np.interp(zg, z, a, left=a[0], right=np.nan) for k, a in (("u", u), ("v", v), ("T", T))}
    for k in out:
        out[k][zg > z[-1]] = np.nan
    if top_from is not None:
        above = np.isnan(out["u"])
        for k in out:
            out[k][above] = top_from[k][above]
    return zg, out, z[-1]


def build(name, picks):
    """Per-station cumulative drift integrals for the pick stations (in picks order)."""
    d = DATA / name / "atmos"
    F = {s: dict(np.load(d / f"{s}.npz")) for s in SOURCES}
    J = len(picks)
    zg = np.arange(0, ZMAX + DZ / 2, DZ); nz = len(zg)
    I = np.zeros((len(SOURCES), J, nz, 2)); Iup = np.zeros((J, nz)); top = np.zeros(J)
    for j, r in enumerate(picks):
        cols = {}
        for hh in ("08", "09"):
            zg, e, etop = _profiles(r["lat"], r["lon"], F[f"era5_{hh}"])
            cols[f"era5_{hh}"] = e
            _, h, _ = _profiles(r["lat"], r["lon"], F[f"hrrr_{hh}"], top_from=e)
            cols[f"hrrr_{hh}"] = h
        top[j] = etop
        zs = r["elev"] / 1000.0
        above_sta = zg >= zs
        Tm = np.nanmean([cols[s]["T"] for s in SOURCES], axis=0)
        Tm = np.where(np.isnan(Tm), Tm[~np.isnan(Tm)][-1], Tm)          # above the top: top temperature
        cm = 20.05 * np.sqrt(Tm) / 1000.0                                # km/s
        for si, s in enumerate(SOURCES):
            c = cols[s]
            T = np.where(np.isnan(c["T"]), Tm, c["T"])
            ck = 20.05 * np.sqrt(T) / 1000.0
            for ci, comp in enumerate(("u", "v")):
                w = np.nan_to_num(c[comp], nan=0.0) / 1000.0              # km/s; no wind above the top
                f = np.where(above_sta, w / ck, 0.0)
                I[si, j, :, ci] = np.concatenate([[0], np.cumsum(0.5 * (f[1:] + f[:-1]) * DZ)])
        g = np.where(zg >= etop, 1.0 / cm, 0.0)
        Iup[j] = np.concatenate([[0], np.cumsum(0.5 * (g[1:] + g[:-1]) * DZ)])
    Im = I.mean(axis=0)
    return dict(zg=zg, Im=Im, dev=I - Im[None], Iup=Iup, top=top, elev=np.array([r["elev"] / 1000.0 for r in picks]),
                w_up_max=40.0)


def _at(A, jj, i0, f):
    return A[jj, i0] * (1 - f) + A[jj, i0 + 1] * f


def wind_delay(P, X, s, y, d, hz, atm, w_up=0.0):
    """-> (dT [B,J] s, half-width [B,J] s) for pick stations X (in atm's station order)."""
    J = X.shape[0]
    assert J == atm["Im"].shape[0], "atmosphere was built for a different station list"
    gam = np.radians(P["gam"])[:, None]
    htrue = P["h0"][:, None] - s * np.tan(gam)                 # path altitude above sea level, km
    dh = np.maximum(htrue - atm["elev"][None], 1.0)
    ratio = d / dh
    fi = np.clip(htrue / DZ, 0, len(atm["zg"]) - 1.001)
    i0 = np.floor(fi).astype(int); f = fi - i0
    jj = np.broadcast_to(np.arange(J)[None], i0.shape)
    De = ratio * _at(atm["Im"][..., 0], jj, i0, f)
    Dn = ratio * _at(atm["Im"][..., 1], jj, i0, f)
    up = ratio * _at(atm["Iup"], jj, i0, f)                    # drift per (km/s) of wind above the top
    az = np.radians(P["az"])[:, None]
    se, sn, ne, nn = np.sin(az), np.cos(az), -np.cos(az), np.sin(az)
    Ds = De * se + Dn * sn
    Dc = De * ne + Dn * nn + up * (w_up / 1000.0)
    c = P["c"][:, None] / 1000.0; V = P["V"][:, None]
    k = np.sqrt(np.clip(1 - (c / V) ** 2, 0, 1)) / c
    dTds = 1.0 / V - k * np.tan(gam) * dh / d
    dTdy = k * y / d
    dT = -(dTds * Ds + dTdy * Dc)
    half = np.abs(dTds) * up * (atm["w_up_max"] / 1000.0)    # unknown along-track wind above the top
    dev = 0.0
    for si in range(atm["dev"].shape[0]):
        e = ratio * _at(atm["dev"][si, ..., 0], jj, i0, f); n = ratio * _at(atm["dev"][si, ..., 1], jj, i0, f)
        dev = np.maximum(dev, np.abs(dTds * (e * se + n * sn) + dTdy * (e * ne + n * nn)))
    return dT, half + dev


def load(name, ev):
    """atmosphere for the evidence's pick stations (cached per station list)."""
    return build(name, ev["picks"])
