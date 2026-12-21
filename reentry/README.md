# reentry/ (rebuilt 2026-12-18)

Rebuild of the Shenzhou-15 seismic set-membership module. The original lives only on
Yash's workstation (`C:\Users\ysarda\Projects\rasr`, uncommitted). This copy was put
together in a cloud session from (a) source code recovered from that session's transcript,
(b) the project notes, and (c) the record-section figure in `reentry_poc.html`.

## Where each part came from

| File | Status |
|---|---|
| `reentry/seismic.py` lines 1-172 (config, `predict`, `_widen`, `max_stab`, `violations`) | **verbatim** from transcript |
| `reentry/seismic.py` tail (`find_witness`, `solve_projected`, `global_starts`) | **verbatim** |
| `reentry/seismic.py` `arrival_window`, `prior_box` | **verbatim** |
| `reentry/seismic.py` `load_evidence` | verbatim for the lines shown, rest obvious |
| `reentry/seismic.py` `line_lat`, `orbital_prior` | **rebuilt**. `orbital_prior` reads `data/sz15/orbit/prior_frozen.json`: the EXACT corridor the original printed from the real TLE + TIP (az 62.4755-66.3554, y0 -68.58..70.28 km, tau0 -527.7..506.3 s), recovered from the transcript. `line_lat` reproduces the original's numbers exactly (y0 -23/-10/-2 -> 34.491/34.621/34.701 N at 119 W). `orbital_prior` uses a TLE if `data/sz15/orbit/tle.txt` exists; otherwise an APPROXIMATE corridor (delta=0 line az 64.38, y0 +2.0, recovered from the figure) |
| `reentry/seismic_refine.py` | **verbatim** (+ argparse entry point) |
| `reentry/paper_check.py` | **verbatim** |
| `reentry/seismic_picks.py` | **rebuilt** from the documented rules (slide 3 of reentry_poc.html + notes). Not identical to the original picker |
| `reentry/orig_picks.py` | **new**: recovers the ORIGINAL 72 picks from the record-section figure (dot -> station by distance from the track, then onset at that time in the waveform; window re-measured with the picker rule) |
| `reentry/atmos_fetch.py`, `reentry/atmos.py`, `reentry/wind_check.py` + wind edits to `seismic.py` | **verbatim** from transcript (replayed Write/Edit ops in order); only change: data path `data/reentry/` -> `data/` |
| `reentry/band_scan.py` | **new**: fast witness scan of the band (fine grid of tracks; certain fits only) |

## Data (all public)

Committed despite `data/*` being gitignored (force-added, small): `data/sz15/stations*.json`,
`data/sz15/meta/{channels.json,orig_dots.json}`, `data/sz15/band_scan.npz`, `data/sz15/seismic_out/`.


- Waveforms: SCEDC, CI network, 2024-04-02 08:25-09:40 UTC. 200 stations from the open
  S3 bucket `scedc-pds` + 130 from the SCEDC FDSN service (332 total; original had 286).
- Station metadata: SCEDC StationXML. Earthquake catalog for the veto: SCEDC 2024 catalog.
- `data/sz15/stations.json` = the recovered original 72 picks (`stations_orig.json`);
  `stations_picker.json` = the rebuilt picker's own output.

## Run

    python -m venv .venv && .venv/bin/pip install obspy pymap3d sgp4 scipy numpy matplotlib
    # from the repo root (data/ is gitignored; raw waveforms are re-downloaded, ~190 MB)
    PYTHONPATH=. python reentry/list_s3.py && python reentry/fetch_meta.py && python reentry/fetch_wave.py && python reentry/fetch_fdsn.py
    PYTHONPATH=. python -m reentry.orig_picks        # recovered original picks
    PYTHONPATH=. python -m reentry.band_scan         # fast band check
    PYTHONPATH=. python -m reentry.seismic_refine sz15 --k 8 --workers 4   # full proof (~1 day)

## Results reproduced (no wind, approximate corridor)

| Check | Original | Rebuilt |
|---|---|---|
| Best-fit track | az 64.5, y0 -11 km | 64.48, -10.99 |
| Bad picks | GOU PDE SHU WMF WNM | same + CLO, PASC |
| Published line min misses (az 63/64/65) | 32/31/31 | 32/31/31 |
| Certain-fit fine cells k=8/11/15 | 206/383/588 | 218/384/583 |
| Shuffled control k=8 | empty | empty |

Full refine, k=8, exact Space-Track prior (`seismic_out/refined_k8_kappa0.01.*`, 94 min on 4 cores):

| | Original | Rebuilt |
|---|---|---|
| Fine cells in / unresolved / out | 206 / 1179 / 2215 | 249 / 1172 / 2179 |
| Certain band width (km, -120.4..-116.5 W) | 4-11 | 4.3-11.2 |
| Outer bound (certain + unresolved) | 11-27 km | 11.5-25.5 km |
| Certain y0 range | about -12..-10 | -12.5..-9.1 |

## Wind rerun (ERA5 + HRRR, 08/09 UTC) vs the original

Rules: `data/sz15/atmos/RULES.md` (verbatim). Fetch: `PYTHONPATH=. python -m reentry.atmos_fetch sz15`
(needs `zarr<3 numcodecs s3fs xarray h5netcdf h5py pyproj`; HRRR npz files are 65 MB each and not committed).

| Check | Original | Rebuilt |
|---|---|---|
| No-atm counts = paper_check | 32/31/31 | 32/31/31 |
| All-zero atmosphere identical | yes | yes |
| ERA5-HRRR interval half-width, median / max | 0.4 / 0.8 s | 0.38 / 0.82 s |
| Planted track (winds) kept / no-wind model shift | 0 misses / ~2.5 km south | 0 misses / -15..-12 vs -11 (~2.5 km south) |
| Published line min misses over w_up -40..+40 | 29-32 | 28-31 |
| Space-Track line min misses | 31-39 | 31-38 |

Witness scans (1-km x 0.25 deg grid of lines; y0 range of lines kept at k = 8 / 11 / 15):

| Model | Original | Rebuilt |
|---|---|---|
| No wind | -12..-10 / -12..-10 / -13..-9 (20/32/52 lines) | -12..-10 / -12..-10 / -13..-8 (24/34/59) |
| w_up -40 | -7..-2 / -8..-2 / -8..0 | -8..-2 / -8..-2 / -8..0 |
| w_up -20 | -9..-5 / -9..-5 / -10..-3 | -9..-5 / -9..-4 / -10..-3 |
| w_up 0 | -10..-8 / -10..-7 / -11..-6 (23/44/63) | -10..-7 / -10..-7 / -11..-6 (28/47/67) |
| w_up +20 | -13..-9 / -13..-9 / -14..-8 | -13..-9 / -13..-8 / -14..-8 |
| w_up +40 | -16..-10 (all k) | -16..-10 / -16..-10 / -17..-9 |
| Fewest misses, any line | 5 | 5 |

## Still missing

- The raw TLE itself (not needed for the search: the frozen prior carries its exact output). Dropping it in
  `data/sz15/orbit/tle.txt` switches `orbital_prior` to propagate it with sgp4.
- Quiet-station list (paper Fig. S2 transcription): not recovered; quiet stations did not
  change the result in the original.
