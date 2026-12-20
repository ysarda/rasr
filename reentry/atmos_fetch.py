"""
Fetch the shared atmosphere for a seismic event: ERA5 and HRRR wind and temperature
profiles over the station box, for the hours either side of the pass.

Sources (public, no account):
  ERA5  NSF NCAR copy on AWS, s3://nsf-ncar-era5/e5.oper.an.pl/  (ds633.0): 37 pressure
        levels 1000-1 hPa (top ~48 km), 0.25 deg, hourly analysis. Variables U, V (m/s,
        earth-relative), T (K), Z (geopotential, m^2/s^2).
  HRRR  s3://hrrrzarr/prs/  (University of Utah zarr copy of the NOAA HRRR analysis):
        pressure levels 1013-50 hPa (top ~20 km), 3 km Lambert grid. UGRD/VGRD are
        GRID-relative and are rotated to earth-relative here. HGT is geopotential height (m).

Needs zarr/numcodecs, which the project environment doesn't carry: run with a separate
environment (zarr<3, numcodecs, s3fs, xarray, h5netcdf, numpy):

    <env>/python -m reentry.atmos_fetch sz15

Writes data/<event>/atmos/{era5,hrrr}_<HH>.npz with arrays
  lat [ny,nx], lon [ny,nx], z [nl,ny,nx] geometric height m, u, v [nl,ny,nx] m/s, T [nl,ny,nx] K
and appends a provenance line per file to atmos/PROVENANCE.md.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import numpy as np

from reentry.seismic_fetch import DATA  # was data/reentry in the original layout
EVENTS = {"sz15": dict(day="2024-04-02", hours=(8, 9), lat=(31.5, 38.5), lon=(-122.5, -113.0))}
R_E = 6371008.8
G0 = 9.80665


def geometric(zgeo):
    """geopotential height (m) -> geometric height (m)."""
    return R_E * zgeo / (R_E - zgeo)


def era5(ev, hour, out):
    import h5netcdf
    import s3fs
    fs = s3fs.S3FileSystem(anon=True, client_kwargs={"region_name": "us-west-2"})
    d = ev["day"].replace("-", "")
    base = f"nsf-ncar-era5/e5.oper.an.pl/{d[:6]}/e5.oper.an.pl."
    files = dict(U=f"128_131_u.ll025uv", V=f"128_132_v.ll025uv", T=f"128_130_t.ll025sc", Z=f"128_129_z.ll025sc")
    res = {}
    for var, code in files.items():
        url = f"{base}{code}.{d}00_{d}23.nc"
        with fs.open(url, "rb", block_size=8 * 2 ** 20) as f, h5netcdf.File(f, "r") as nc:
            lat = nc.variables["latitude"][:]; lon = nc.variables["longitude"][:]
            lev = nc.variables["level"][:]
            iy = np.where((lat >= ev["lat"][0]) & (lat <= ev["lat"][1]))[0]
            lon180 = np.where(lon > 180, lon - 360, lon)
            ix = np.where((lon180 >= ev["lon"][0]) & (lon180 <= ev["lon"][1]))[0]
            a = nc.variables[var][hour, :, iy[0]:iy[-1] + 1, ix[0]:ix[-1] + 1].astype(float)
            res[var] = a
            res["lat1"], res["lon1"], res["lev"] = lat[iy], lon180[ix], lev
        prov(out, f"ERA5 {var} {ev['day']} {hour:02d}Z", f"s3://{url}", f"subset lat {ev['lat']} lon {ev['lon']}, all {len(lev)} levels")
    LON, LAT = np.meshgrid(res["lon1"], res["lat1"])
    z = geometric(res["Z"] / G0)
    np.savez_compressed(out / f"era5_{hour:02d}.npz", lat=LAT, lon=LON, z=z, u=res["U"], v=res["V"], T=res["T"],
                        p_hpa=res["lev"].astype(float))


def hrrr_grid():
    """HRRR Lambert conformal grid lat/lon (1059 x 1799), from the published projection."""
    from pyproj import Proj
    p = Proj(proj="lcc", lat_1=38.5, lat_2=38.5, lat_0=38.5, lon_0=-97.5, a=6371229, b=6371229)
    x0, y0 = p(-122.719528, 21.138123)
    x = x0 + 3000.0 * np.arange(1799); y = y0 + 3000.0 * np.arange(1059)
    X, Y = np.meshgrid(x, y)
    lon, lat = p(X, Y, inverse=True)
    return lat, lon


def hrrr(ev, hour, out):
    import s3fs
    import zarr
    fs = s3fs.S3FileSystem(anon=True, client_kwargs={"region_name": "us-west-1"})
    d = ev["day"].replace("-", "")
    root = f"hrrrzarr/prs/{d}/{d}_{hour:02d}z_anl.zarr"
    lat, lon = hrrr_grid()
    m = (lat >= ev["lat"][0]) & (lat <= ev["lat"][1]) & (lon >= ev["lon"][0]) & (lon <= ev["lon"][1])
    jy, jx = np.where(m)
    sy, sx = slice(jy.min(), jy.max() + 1), slice(jx.min(), jx.max() + 1)
    levels = sorted({p.split("/")[-1] for p in fs.ls(root) if p.split("/")[-1].endswith("mb")
                     and p.split("/")[-1][:-2].replace(".", "").isdigit()}, key=lambda s: -float(s[:-2]))
    arr = {k: [] for k in ("UGRD", "VGRD", "TMP", "HGT")}
    used = []
    for lv in levels:
        try:
            got = {}
            for var in arr:
                store = s3fs.S3Map(f"{root}/{lv}/{var}/{lv}", s3=fs)
                got[var] = np.asarray(zarr.open(store, mode="r")[var][sy, sx], dtype=float)
        except Exception:
            continue                                    # a level without all four variables is skipped
        for var in arr:
            arr[var].append(got[var])
        used.append(float(lv[:-2]))
    a = {k: np.array(v) for k, v in arr.items()}
    LAT, LON = lat[sy, sx], lon[sy, sx]
    # grid-relative -> earth-relative winds (Lambert conformal, cone constant n = sin 38.5)
    ang = np.sin(np.radians(38.5)) * np.radians(LON + 97.5)
    u = np.cos(ang) * a["UGRD"] + np.sin(ang) * a["VGRD"]
    v = -np.sin(ang) * a["UGRD"] + np.cos(ang) * a["VGRD"]
    np.savez_compressed(out / f"hrrr_{hour:02d}.npz", lat=LAT, lon=LON, z=geometric(a["HGT"]), u=u, v=v, T=a["TMP"],
                        p_hpa=np.array(used))
    prov(out, f"HRRR {ev['day']} {hour:02d}Z", f"s3://{root}", f"{len(used)} pressure levels "
         f"{max(used):.0f}-{min(used):.0f} hPa, UGRD/VGRD rotated grid->earth, subset rows {sy} cols {sx}")


def prov(out, what, src, note):
    with open(out / "PROVENANCE.md", "a", encoding="utf-8") as f:
        f.write(f"- {what}: source {src}; accessed {dt.date.today()}; {note}\n")


def main(name):
    ev = EVENTS[name]
    out = DATA / name / "atmos"
    out.mkdir(parents=True, exist_ok=True)
    for h in ev["hours"]:
        era5(ev, h, out)
        print("ERA5", h, "done", flush=True)
        hrrr(ev, h, out)
        print("HRRR", h, "done", flush=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "sz15")
