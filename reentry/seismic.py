"""
Seismic (sonic-boom) evidence for a hypersonic reentry pass, as set membership.

    python -m reentry.seismic sz15

STATE  one straight descending pass over the network:
  az     ground-track azimuth (deg from north)
  y0     cross-track offset of the ground line from the frame origin (km, + = left of travel)
  h0     altitude above ground where the line passes the origin's perpendicular (km)
  gam    descent angle (deg); altitude h(s) = h0 - s tan(gam), s = along-track km
  c      effective (path-averaged) sound speed, m/s: unknown, so it is a STATE
  V      Earth-relative speed (km/s)
  tau0   time the object passes s = 0: eliminated exactly (see below)

PREDICTION  first boom arrival at a station = earliest sound from any point
  of the path (the Mach cone). For a straight path at Mach M this is
      t = tau0 + s_sta / V + d * sqrt(1 - 1/M^2) / c
  d = 3-D distance from the station (with its elevation, on a curved Earth) to
  the path at the station's along-track position. Deceleration a in [0, a_max]
  adds a delay in [0, a_max s^2 / (2 V^3)].

EVIDENCE (stations.json from seismic_picks.py)
  pick   arrival somewhere in [t_lo, t_hi] (from the waveform), widened by the
         model tolerance kappa * d / c (winds, layered atmosphere: straight
         rays at one speed are only good to a few percent)
  quiet  the boom did NOT reach this station. Rules out paths whose ground
         track passes within R_quiet km of it, while the object was still
         booming (upstream of the 3rd most downrange pick: robust to k = 2).

SURE GRID  the state space is cut into boxes (branch and bound). A box is
  discarded only if EVERY state in it breaks more than k constraints: the
  predicted times are widened by how much they can change inside the box
  (first-order bound x safety factor). tau0 is free, so per box we find the
  tau0 that satisfies the most picks (interval stabbing), inside the orbital
  prior's tau0 range.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass, field

import numpy as np
import pymap3d as pm
from obspy import UTCDateTime

from reentry.seismic_fetch import DATA

R_E = 6371.0
DIMS = ("az", "y0", "h0", "gam", "c", "V")


@dataclass
class SeismicConfig:
    event: str = "sz15"          # data folder holding the orbital-prior cache
    lat0: float = 34.8
    lon0: float = -118.8
    t_ref: str = "2024-04-02T08:46:00"
    norad: int = 56873
    gp_range: tuple = ("2024-03-26", "2024-04-03")   # TLE history pulled from Space-Track
    box_lat: tuple = (32.5, 37.5)                    # station box
    box_lon: tuple = (-121.5, -114.0)
    lons: tuple = (-120.4, -119.5, -119.0, -118.5, -117.5, -116.5)   # where the band width is reported
    kappa: float = 0.01          # model tolerance, fraction of acoustic travel time
    c_ref: float = 0.30          # km/s, converts kappa*d to seconds
    a_max: float = 0.02          # km/s^2 max deceleration
    R_quiet: float = 25.0        # km
    use_quiet: bool = True
    safety: float = 1.25
    # prior box (orbital prior supplies az / y0 / tau0; physics bounds the rest)
    lo: dict = field(default_factory=lambda: dict(az=50.0, y0=-100.0, h0=60.0, gam=0.0, c=260.0, V=5.5))
    hi: dict = field(default_factory=lambda: dict(az=80.0, y0=100.0, h0=160.0, gam=5.0, c=350.0, V=8.0))
    res: dict = field(default_factory=lambda: dict(az=0.25, y0=1.0, h0=2.0, gam=0.25, c=5.0, V=0.05))
    tau0: tuple = (-np.inf, np.inf)
    max_boxes: int = 3_000_000
    # measured atmosphere (reentry.atmos.load); None = the original no-wind model, unchanged
    atm: object = None
    w_up: float = 0.0            # m/s, uniform crosswind above the reanalysis top (+ = track's left)


# Per-event settings. Everything else (physics bounds, tolerances, picker) is shared.
# The frame origin and station box carry no information about the answer: the box
# is the boom screen's station box (other_events/SCREEN_RULES.md), the origin its centre.
EVENT_CFG = {
    "sz15": dict(),
    "f9pnw2021": dict(event="f9pnw2021", lat0=45.4, lon0=-121.8, t_ref="2021-03-26T04:00:00",
                      norad=47782, gp_range=("2021-03-20", "2021-03-27"),
                      box_lat=(43.0, 47.8), box_lon=(-125.5, -118.0),
                      lons=(-124.0, -123.0, -122.0, -121.0, -120.0, -119.0)),
}


def config_for(name: str, **kw) -> "SeismicConfig":
    """Config for an event folder name; shifted quiet-day folders ("<event>null_<day>") use their event's."""
    base = next((k for k in sorted(EVENT_CFG, key=len, reverse=True) if name.startswith(k)), None)
    if base is None:
        raise KeyError(f"no seismic config for {name!r}")
    return SeismicConfig(**{**EVENT_CFG[base], **kw})


def station_xyz(rows, cfg):
    e, n, u = pm.geodetic2enu(np.array([r["lat"] for r in rows]), np.array([r["lon"] for r in rows]),
                              np.array([r["elev"] for r in rows]), cfg.lat0, cfg.lon0, 0.0)
    return np.column_stack([e, n, u]) / 1000.0


def predict(P, X, need_y=False, atm=None, w_up=0.0, half=False):
    """P: dict of [B] arrays. X: [J,3] km. -> T [B,J] seconds after tau0, plus s, y, d
    (and the path height hz above each station's along-track position, if need_y).
    With atm (pick stations only), T includes the measured-wind delay; half=True also
    returns the per-station half-width of the wind interval (sources disagreeing)."""
    if atm is not None:
        from reentry.atmos import wind_delay
        T, s, y, d, hz = predict(P, X, need_y=True)
        dT, hw = wind_delay(P, X, s, y, d, hz, atm, w_up)
        return (T + dT, s, y, d, hw) if half else (T + dT, s, y, d)
    az = np.radians(P["az"])[:, None]
    ue, un = np.sin(az), np.cos(az)                  # along-track unit
    ne, nn = -un, ue                                 # left normal
    xe, xn, xz = X[None, :, 0], X[None, :, 1], X[None, :, 2]
    s = xe * ue + xn * un
    y = xe * ne + xn * nn - P["y0"][:, None]         # station's offset from the ground line
    # path point at along-track s, on the ground line (cross = y0)
    pe = s * ue + P["y0"][:, None] * ne
    pn = s * un + P["y0"][:, None] * nn
    rho2 = pe ** 2 + pn ** 2
    hz = P["h0"][:, None] - s * np.tan(np.radians(P["gam"]))[:, None] - rho2 / (2 * R_E)
    d = np.sqrt((xe - pe) ** 2 + (xn - pn) ** 2 + (hz - xz) ** 2)
    c = P["c"][:, None] / 1000.0
    V = P["V"][:, None]
    T = s / V + d * np.sqrt(np.clip(1 - (c / V) ** 2, 0, 1)) / c
    return (T, s, y, d, hz) if need_y else (T, s, y, d)


def _widen(P, hw, X, cfg, atm=None):
    """centre prediction + first-order bound on how far T, s, |y| move inside the box.
    With atm, also the wind-interval half-width (largest over the probed corners)."""
    if atm is None:
        T, s, y, d = predict(P, X); Hh = np.zeros_like(T)
    else:
        T, s, y, d, Hh = predict(P, X, atm=atm, w_up=cfg.w_up, half=True)
    WT, Ws, Wy = np.zeros_like(T), np.zeros_like(T), np.zeros_like(T)
    if all(not np.any(hw[k]) for k in DIMS):          # a single point: nothing to widen
        return T, s, y, d, WT, Ws, Wy, Hh
    for k in DIMS:
        for sg in (-1, 1):
            Q = dict(P); Q[k] = P[k] + sg * hw[k]
            if atm is None:
                T2, s2, y2, _ = predict(Q, X)
            else:
                T2, s2, y2, _, H2 = predict(Q, X, atm=atm, w_up=cfg.w_up, half=True)
                Hh = np.maximum(Hh, H2)
            WT += 0.5 * np.abs(T2 - T)
            Ws += 0.5 * np.abs(s2 - s)
            Wy += 0.5 * np.abs(y2 - y)
    f = cfg.safety
    return T, s, y, d, f * WT, f * Ws, f * Wy, Hh


def max_stab(L, U):
    """L, U [B,J]: max number of intervals sharing a point, per row."""
    B, J = L.shape
    ok = U >= L
    pts = np.concatenate([np.where(ok, L, np.inf), np.where(ok, U, np.inf)], axis=1)
    w = ok.astype(float)                             # an empty interval counts for nothing (it used to
    val = np.concatenate([w, -w], axis=1)            # "agree" with every other empty one at +inf)
    # starts before ends at ties
    key = pts * 2 + np.concatenate([np.zeros((B, J)), np.ones((B, J))], axis=1) * 1e-9
    o = np.argsort(key, axis=1, kind="stable")
    run = np.cumsum(np.take_along_axis(val, o, axis=1), axis=1)
    return run.max(axis=1).astype(int)


def violations(P, hw, ev, cfg):
    Xp, Xq = ev["Xp"], ev["Xq"]
    T, s, y, d, WT, Ws, Wy, Hh = _widen(P, hw, Xp, cfg, atm=cfg.atm)
    V = P["V"][:, None]
    acc = cfg.a_max * (np.abs(s) + Ws) ** 2 / (2 * (V - hw["V"][:, None]) ** 3)
    mt = cfg.kappa * d / cfg.c_ref          # fixed reference speed: tolerance must not reward slow c
    L = ev["t_lo"][None] - T - WT - mt - acc - Hh     # Hh: wind sources disagreeing (0 with no atm)
    U = ev["t_hi"][None] - T + WT + mt + Hh
    L = np.maximum(L, cfg.tau0[0]); U = np.minimum(U, cfg.tau0[1])
    v_pick = Xp.shape[0] - max_stab(L, U)
    if not cfg.use_quiet or Xq.shape[0] == 0:
        return v_pick
    _, sq, yq, _, _, Wsq, Wyq, _ = _widen(P, hw, Xq, cfg)
    s_end = np.sort(s - Ws, axis=1)[:, -3]            # 3rd most downrange pick: certainly booming here
    sure_close = (np.abs(yq) + Wyq < cfg.R_quiet) & (sq + Wsq < s_end[:, None])
    return v_pick + sure_close.sum(axis=1)



# ---------------------------------------------------------------------------
# RECONSTRUCTED (2026-12-18): the original lines 173-375 were not in the recovered
# transcript. Signatures and return shapes follow every call site that was recovered.
# ---------------------------------------------------------------------------

def load_evidence(name, cfg):
    rows = json.loads((DATA / name / "stations.json").read_text())
    ref = UTCDateTime(cfg.t_ref)
    picks = [r for r in rows if r["status"] == "detect"]
    quiet = [r for r in rows if r["status"] == "quiet"]
    return dict(picks=picks, quiet=quiet,
                Xp=station_xyz(picks, cfg), Xq=station_xyz(quiet, cfg) if quiet else np.zeros((0, 3)),
                t_lo=np.array([UTCDateTime(r["t_lo"]) - ref for r in picks]),
                t_hi=np.array([UTCDateTime(r["t_hi"]) - ref for r in picks]))


def line_lat(az, y0, lon, cfg):
    """Latitude where the ground line (az, y0) in the local frame crosses longitude lon."""
    a = np.radians(az)
    ue, un = np.sin(a), np.cos(a); ne, nn = -un, ue
    def lon_at(s):
        la, lo, _ = pm.enu2geodetic((s * ue + y0 * ne) * 1000, (s * un + y0 * nn) * 1000, 0, cfg.lat0, cfg.lon0, 0)
        return la, lo
    lo_s, hi_s = -1500.0, 1500.0
    for _ in range(60):
        m = 0.5 * (lo_s + hi_s)
        if lon_at(m)[1] < lon: lo_s = m
        else: hi_s = m
    return float(lon_at(0.5 * (lo_s + hi_s))[0])


def _track_line(lat, lon, t, cfg):
    """Fit a straight ground line (az, y0) and the time it passes s = 0 to ground-track samples."""
    e, n, _ = pm.geodetic2enu(lat, lon, 0, cfg.lat0, cfg.lon0, 0)
    e, n = e / 1000, n / 1000
    A = np.polyfit(e, n, 1)                          # n = A0 e + A1 (track runs ENE, not N-S)
    az = float(np.degrees(np.arctan2(1.0, A[0])))    # heading of increasing e
    a = np.radians(az); ue, un = np.sin(a), np.cos(a); ne, nn = -un, ue
    y0 = float(np.median(e * ne + n * nn))
    s = e * ue + n * un
    tau0 = float(np.interp(0.0, s, t))
    return az, y0, tau0


def orbital_prior(cfg: SeismicConfig, norad=None, delta_max=360.0, c_max=10.0, t_lag_max=240.0):
    """(az, y0, tau0) ranges the orbital data can't rule out.

    The last pre-event TLE is propagated with a timing error delta in [-delta_max, delta_max] s
    (along-track error; Earth turns underneath, so the ground line moves sideways). Each delta
    gives one ground line (az, y0) and pass time tau0. tau0 is widened by 20 s, plus t_lag_max
    s late (deceleration), and clipped to the TIP window.

    Needs data/<event>/orbit/tle.txt (2 lines) and tip.json {decay, window_min}. Without them
    it falls back to an APPROXIMATE corridor rebuilt from numbers in the notes
    (only for picker windows; NOT for final results)."""
    from datetime import datetime, timedelta, timezone
    odir = DATA / cfg.event / "orbit"
    tle = odir / "tle.txt"; tipf = odir / "tip.json"
    ref = UTCDateTime(cfg.t_ref)
    frozen = odir / "prior_frozen.json"
    if frozen.exists() and not tle.exists():
        # EXACT values printed by the original orbital_prior() (real TLE + TIP), recovered from
        # the session transcript. The table is a stand-in carrying the same ranges and the
        # delta = 0 line (only used for reporting: TLE latitude, published line).
        f = json.loads(frozen.read_text())
        t0 = (f["tau0"][0] + 20, f["tau0"][1] - 20 - t_lag_max)       # undo the widening
        L = f["tle_line"]
        a = np.array([[-delta_max, f["az"][0], f["y0"][0], t0[0]],
                      [0.0, L["az"], L["y0"], 0.5 * (t0[0] + t0[1])],
                      [delta_max, f["az"][1], f["y0"][1], t0[1]]])
        info = dict(source="frozen", table=a.tolist(), az=tuple(f["az"]), y0=tuple(f["y0"]), tau0=t0)
        return dict(az=tuple(f["az"]), y0=tuple(f["y0"]), tau0=tuple(f["tau0"])), info
    if tle.exists():
        from sgp4.api import Satrec, jday
        from sgp4.propagation import gstime
        l1, l2 = [l for l in tle.read_text().splitlines() if l.strip()][:2]
        sat = Satrec.twoline2rv(l1, l2)
        rows = []
        for delta in np.arange(-delta_max, delta_max + 1e-9, 10.0):
            ts = np.arange(-400, 400.1, 5.0)          # s around t_ref
            lat, lon = [], []
            for dt in ts:
                tt = (ref + dt + delta).datetime
                jd, fr = jday(tt.year, tt.month, tt.day, tt.hour, tt.minute, tt.second + tt.microsecond / 1e6)
                err, r, v = sat.sgp4(jd, fr)
                th = gstime(jd + fr)
                x = r[0] * np.cos(th) + r[1] * np.sin(th); y = -r[0] * np.sin(th) + r[1] * np.cos(th); z = r[2]
                la, lo_, _ = pm.ecef2geodetic(x * 1000, y * 1000, z * 1000)
                lat.append(la); lon.append(lo_)
            lat, lon = np.array(lat), np.array(lon)
            m = (lon > cfg.box_lon[0] - 3) & (lon < cfg.box_lon[1] + 3)
            az, y0, tau0 = _track_line(lat[m], lon[m], ts[m], cfg)
            rows.append([delta, az, y0, tau0])
        a = np.array(rows)
        info = dict(source="tle", tle=[l1, l2], table=a.tolist())
    else:
        # APPROXIMATE fallback: delta = 0 line from the notes (published track y0 ~ -23 km lies
        # 28 km south of it at 119W; TLE pass ~08:43:40 at the origin; 78 s timing <-> 13 km sideways)
        d = np.arange(-delta_max, delta_max + 1e-9, 10.0)
        a = np.column_stack([d, 64.38 + d * (1.95 / 360), 2.0 + d * (70.0 / 360), -136.0 + d])
        info = dict(source="APPROX", table=a.tolist())
    tau = (a[:, 3].min(), a[:, 3].max())
    if tipf.exists():
        tip = json.loads(tipf.read_text())
        tip_t = UTCDateTime(tip["decay"]) - ref; W = float(tip["window_min"]) * 60
    else:
        tip_t, W = UTCDateTime("2024-04-02T09:06:00") - ref, 39 * 60.0   # TIP 07:35: 09:06 +- 39 min
    info.update(az=(a[:, 1].min(), a[:, 1].max()), y0=(a[:, 2].min(), a[:, 2].max()), tau0=tau)
    pr = dict(az=(a[:, 1].min(), a[:, 1].max()), y0=(a[:, 2].min(), a[:, 2].max()),
              tau0=(max(tau[0] - 20, tip_t - W), min(tau[1] + 20 + t_lag_max, tip_t + W)))
    return pr, info


def prior_box(cfg: SeismicConfig):
    """Space-Track prior (az, y0, tau0) + physics bounds (h0, gam, c, V)."""
    pr, _ = orbital_prior(cfg)
    lo, hi = dict(cfg.lo), dict(cfg.hi)
    lo.update(az=pr["az"][0], y0=pr["y0"][0]); hi.update(az=pr["az"][1], y0=pr["y0"][1])
    return lo, hi, pr["tau0"]


def arrival_window(X, cfg: SeismicConfig, n=20000, seed=0, frac=0.02, pad=5.0):
    """Earliest / latest possible boom arrival (s after cfg.t_ref) at each point X [J,3] km,
    over everything the Space-Track prior and physics allow. Sampled (all 64 corners + n
    random states), then widened by frac of the travel time + pad s for what sampling
    misses and for the model slack. Uses nothing about the observed boom."""
    import itertools
    lo, hi, tau0 = prior_box(cfg)
    rng = np.random.default_rng(seed)
    corn = np.array(list(itertools.product(*[(lo[d], hi[d]) for d in DIMS])))
    P = {d: np.concatenate([rng.uniform(lo[d], hi[d], n), corn[:, i]]) for i, d in enumerate(DIMS)}
    early, late = np.full(len(X), np.inf), np.full(len(X), -np.inf)
    for j in range(0, len(X), 50):
        T, *_ = predict(P, X[j:j + 50])
        early[j:j + 50] = T.min(0); late[j:j + 50] = T.max(0)
    return tau0[0] + early * (1 - frac) - pad, tau0[1] + late * (1 + frac) + pad



# --- recovered verbatim (original lines 376-543) ---
def _point_viol(x, ev, cfg):
    P = {d: np.array([x[i]]) for i, d in enumerate(DIMS)}
    return int(violations(P, {d: np.zeros(1) for d in DIMS}, ev, cfg)[0])


def find_witness(ev, cfg, k, blo, bhi, starts):
    """Robust least-squares search for one state in box [blo, bhi] breaking <= k
    constraints. Any point it returns is checked exactly; failure proves nothing."""
    from scipy.optimize import least_squares
    tm = 0.5 * (ev["t_lo"] + ev["t_hi"]); half = 0.5 * (ev["t_hi"] - ev["t_lo"])
    def res(p):
        # distance OUTSIDE each station's allowed window (0 inside): finds
        # states that satisfy windows, not ones that best fit mid-points
        P = {d: np.array([p[i]]) for i, d in enumerate(DIMS)}
        T, _, _, dd = predict(P, ev["Xp"], atm=cfg.atm, w_up=cfg.w_up)
        tol = 0.9 * (half + cfg.kappa * dd[0] / cfg.c_ref)
        r = T[0] + p[6] - tm
        return np.sign(r) * np.maximum(np.abs(r) - tol, 0) + 1e-3 * r
    lo7 = np.append(blo, -1e4); hi7 = np.append(bhi, 1e4)
    flat = bhi - blo < 1e-9
    hi7[:6][flat] = lo7[:6][flat] + 1e-9
    for x0 in starts:
        x0 = np.clip(x0, lo7 + 1e-12, hi7 - 1e-12)
        try:
            r = least_squares(res, x0, bounds=(lo7, hi7), loss="soft_l1", f_scale=0.2, max_nfev=300)
        except ValueError:
            continue
        if _point_viol(r.x[:6], ev, cfg) <= k:
            return r.x[:6]
    return None


def solve_projected(ev, cfg: SeismicConfig, k: int, outer=("az", "y0"), outer_res=None,
                    cell_budget=16384, chunk=20000, verbose=True, cells=None, starts=None,
                    witness_at=(8, 13)):
    outer_res = outer_res or {d: cfg.res[d] for d in outer}
    oi = [DIMS.index(d) for d in outer]
    lo = np.array([cfg.lo[d] for d in DIMS], float); hi = np.array([cfg.hi[d] for d in DIMS], float)
    res = np.array([cfg.res[d] for d in DIMS], float)
    # outer cells
    axes = []
    for d, i in zip(outer, oi):
        n = int(np.ceil((hi[i] - lo[i]) / outer_res[d]))
        w = (hi[i] - lo[i]) / n
        axes.append(lo[i] + w * (np.arange(n) + 0.5))
        res[i] = w                                   # outer dims are never split further
    if cells is None:
        mesh = np.meshgrid(*axes, indexing="ij")
        centres = np.column_stack([m.ravel() for m in mesh])
        shape = mesh[0].shape
    else:
        centres = np.asarray(cells["centres"]); shape = (len(centres),)
        for d, i in zip(outer, oi):
            res[i] = cells["res"][d]
    ncell = len(centres)
    C = np.tile((lo + hi) / 2, (ncell, 1)); H = np.tile((hi - lo) / 2, (ncell, 1))
    for j, i in enumerate(oi):
        C[:, i] = centres[:, j]; H[:, i] = res[i] / 2
    cell = np.arange(ncell)
    status = np.zeros(ncell, int)                    # 0 running, 1 witness, -1 proved out, 2 budget (kept)
    witness = np.full((ncell, len(DIMS)), np.nan)
    res_inner = res.copy()
    cell_lo, cell_hi = C - H, C + H

    def witness_pass(starts):
        # robust least-squares witness hunt in cells the bound couldn't settle
        # (only ever ADDS certainty: every witness is checked exactly)
        nonlocal C, H, cell
        t0 = __import__("time").time()
        run = np.nonzero(status == 0)[0]
        found = np.nonzero(status == 1)[0]
        for j in run:
            st_j = list(starts)
            if found.size:                           # nearest known witness first
                dj = np.abs(centres[found] - centres[j]).sum(axis=1)
                st_j = [np.append(witness[found[np.argmin(dj)]], st_j[0][6])] + st_j
            w = find_witness(ev, cfg, k, cell_lo[j], cell_hi[j], st_j[:2])
            if w is not None:
                status[j] = 1; witness[j] = w; found = np.append(found, j)
        keep = status[cell] == 0
        C, H, cell = C[keep], H[keep], cell[keep]
        if verbose:
            print(f"  witness pass on {run.size} cells: {int((status == 1).sum())} in "
                  f"({__import__('time').time() - t0:.0f} s)", flush=True)

    def ev_boxes(C, H, point=False):
        v = np.empty(len(C), int)
        for b0 in range(0, len(C), chunk):
            c, h = C[b0:b0 + chunk], H[b0:b0 + chunk]
            P = {d: c[:, i] for i, d in enumerate(DIMS)}
            hw = {d: (np.zeros(len(c)) if point else h[:, i]) for i, d in enumerate(DIMS)}
            v[b0:b0 + chunk] = violations(P, hw, ev, cfg)
        return v

    for it in range(80):
        if len(C) == 0:
            break
        if starts is not None and it in witness_at:
            witness_pass(starts)
            if len(C) == 0:
                break
        # 1. witnesses at box centres
        vp = ev_boxes(C, H, point=True)
        hit = vp <= k
        if hit.any():
            cs, first = np.unique(cell[hit], return_index=True)
            status[cs] = 1
            witness[cs] = C[hit][first]
            keep = status[cell] == 0
            C, H, cell = C[keep], H[keep], cell[keep]
        if len(C) == 0:
            break
        # 2. prune boxes that are certainly out
        vb = ev_boxes(C, H)
        keep = vb <= k
        C, H, cell = C[keep], H[keep], cell[keep]
        alive = np.zeros(ncell, bool); alive[cell] = True
        status[(status == 0) & ~alive] = -1
        # 3. budget
        cnt = np.bincount(cell, minlength=ncell)
        over = cnt * 2 > cell_budget
        if over.any():
            status[over & (status == 0)] = 2
            keep = ~over[cell]
            C, H, cell = C[keep], H[keep], cell[keep]
        # 4. split along the widest inner dimension (relative to its resolution)
        rel = H / (res_inner / 2)
        rel[:, oi] = 0
        can = rel > 1 + 1e-9
        stuck = ~can.any(axis=1)
        if stuck.any():                              # at resolution and not proved out: keep the cell
            st_cells = np.unique(cell[stuck])
            status[st_cells[status[st_cells] == 0]] = 2
            keep = status[cell] == 0
            C, H, cell, rel = C[keep], H[keep], cell[keep], rel[keep]
        if verbose:
            print(f"  level {it}: {len(C):,} boxes; cells in {int((status == 1).sum())}, "
                  f"out {int((status == -1).sum())}, kept-unresolved {int((status == 2).sum())}, "
                  f"running {int((status == 0).sum())}", flush=True)
        if len(C) == 0:
            break
        dim = rel.argmax(axis=1)
        r = np.arange(len(C))
        H2 = H.copy(); H2[r, dim] /= 2
        off = np.zeros_like(H2); off[r, dim] = H2[r, dim]
        C = np.concatenate([C - off, C + off]); H = np.concatenate([H2, H2]); cell = np.concatenate([cell, cell])
    status[status == 0] = 2
    return dict(outer=outer, axes=axes, centres=centres, res={d: res[i] for d, i in zip(outer, oi)},
                status=status.reshape(shape), witness=witness.reshape(*shape, len(DIMS)))


def global_starts(ev, cfg):
    """A few robust whole-network fits, used to warm-start witness searches."""
    from scipy.optimize import least_squares
    tm = 0.5 * (ev["t_lo"] + ev["t_hi"])
    def res(p):
        P = {d: np.array([p[i]]) for i, d in enumerate(DIMS)}
        T, *_ = predict(P, ev["Xp"], atm=cfg.atm, w_up=cfg.w_up); return T[0] + p[6] - tm
    lo = np.array([cfg.lo[d] for d in DIMS] + [-1e4]); hi = np.array([cfg.hi[d] for d in DIMS] + [1e4])
    out = []
    for h0 in (70, 100, 140):
        for c in (275, 310, 345):
            for V in (6.0, 7.5):
                x0 = np.array([(cfg.lo["az"] + cfg.hi["az"]) / 2, (cfg.lo["y0"] + cfg.hi["y0"]) / 2, h0, 1.5, c, V, -200])
                out.append(least_squares(res, np.clip(x0, lo + 1e-9, hi - 1e-9), bounds=(lo, hi),
                                         loss="soft_l1", f_scale=0.5).x)
    out.sort(key=lambda x: float(np.sum(np.abs(res(x)) ** 0.5)))
    return out
