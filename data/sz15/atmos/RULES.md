# Shenzhou-15 seismic rerun with measured winds: rules (written 2026-12-11, before any wind-corrected run on the picks)

Asked for in Moriba's Dec 10 note ("Rerun with ERA5 winds, with HRRR as a check. Where they
disagree, carry the disagreement into the bounds as an interval") and the T4 question
(is the published track inside the region?).

Looked at before writing these rules: the ERA5 08 UTC column at the frame centre (to see
the data is sane). Not looked at: any wind-corrected miss count, band or track result.

## Atmosphere (fixed)
- ERA5 pressure levels, 08 and 09 UTC 2024-04-02, 37 levels to 1 hPa (~48 km). HRRR analysis
  pressure levels, 08 and 09 UTC, to 50 hPa (~20 km), continued above with ERA5 of the same hour.
  Sources and access dates in PROVENANCE.md; fetched by `reentry/atmos_fetch.py`.
- Each station uses the column at its own location (nearest grid point).
- Model: first-order wind drift of the boom (docstring of `reentry/atmos.py`). Correction = mean
  of the four (source, hour) columns. Disagreement = per station, largest difference from the
  mean, added to that station's tolerance as an interval.
- Above 1 hPa there is no measurement. Unknown crosswind there = w_up, one value for the whole
  network, swept over {-40, -20, 0, +20, +40} m/s. The along-track part is carried as an interval
  of +-40 m/s. 40 m/s is an assumption (typical size of mid-latitude winds at 50-90 km), not a
  measurement; results are reported for each w_up so any other bound can be read off.
- w_up = 0 is the primary result; a candidate or track is called out only if it is out at
  every w_up in the sweep.

## Unchanged from the no-wind run
Picks (72, stations.json), quiet stations, kappa = 1% model tolerance (kept: the straight-ray
model's other errors are not wind), a_max, physics bounds (h0 60-160, gam 0-5, c 260-350,
V 5.5-8), Space-Track tau0 range, k = 8 / 11 / 15.

## Runs, in order
1. Checks: with no atmosphere, the solver's miss counts are identical to before. A track
   planted with the measured winds is kept by the wind-corrected solver.
2. T4 (fast): fewest misses for the published line (az 63/64/65 through the point 28 km south
   of the Space-Track line at 119 W) and for the Space-Track line itself, at each w_up.
   Grid search plus polish, as `paper_check.py`. A grid minimum <= k is an exact witness
   (kept); a minimum > k means "not found", proved only by step 4.
3. Witness band scan (fast): the same grid minimum on (az, y0) lines, az over the Space-Track
   range in 0.25 deg steps, y0 from -60 to +30 km in 1 km steps, at each w_up. Gives the
   certainly-kept part of the band.
4. Full branch-and-bound proof (slow, ~1 day per k): k = 8 first, w_up = 0, then the shuffled-pick
   control at the same setting.
