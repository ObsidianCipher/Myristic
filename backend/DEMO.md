# Live demo (synthetic intersection)

A software-only run: a simulated camera shows traffic at a signalised junction, a red-light runner
crosses on every signal cycle, and the full chain runs: detection, tracking, violation, enrichment
(plate + colour), spoken warning, outbox, cloud store.

```bash
cd cam-kalichifier/backend
pip install -r requirements.txt
set -a; . profiles/demo.env; set +a
python run.py                      # http://127.0.0.1:8000
```

`profiles/demo.env` sets `CAMERA_SOURCE=scenario`, `ZONES_FILE=config/zones.scenario.json` and a short
20 s signal plan (`green:8,yellow:2,red:10`). The first violation appears about 15 s after start.
Use a throwaway `DB_PATH` / `CLOUD_DB_PATH` if you do not want the demo written to `data/`.

## What to look at
| URL | Shows |
|---|---|
| `/camera/stream`, `/camera/snapshot`, `/vision/debug.jpg` | the synthetic scene, and the scene with tracks drawn |
| `/light/state` | signal state (follows the plan; the lamp in the frame matches) |
| `/violations` | detected violations with class, colour, verified plate |
| `/enrichment/status` | plate reader (`scenario` here), verified/unverified counts |
| `/announce/log`, `/announce/player` | the spoken text and the clip (beeps if `espeak` is missing) |
| `/cloud/violations` (header `X-API-Key: demo-only-key-change-me`, from `profiles/demo.env`) | what reached the cloud, merged detected + enriched |
| `/cloud/edge/status` | outbox: sent / failed / parked (parked should stay 0) |

## How the scenario and the files fit together
* Scenario frame is 960x540. `config/zones.scenario.json` has the stop line at x = 340/960 with
  `approach [1, 0]` (traffic moves left to right), plus zebra, junction and signal ROI that match
  what is drawn. `config/zones.sample.json` (640x480, horizontal line) is only a sample layout for a
  real camera; do not use it with the scenario.
* Traffic is generated from the signal plan: compliant vehicles reach the stop line on green, the
  red runner(s) on red, and the traffic repeats every cycle. `red_run_fraction` (default 0.15)
  picks how many of the 8 vehicles per cycle run the light (at least one).
* The same scenario object feeds the camera, the detector, the light alignment and the plate
  reader, through `CameraService.scenario`.
* Each speaker announces in one language, so with the single browser output you hear English.
  Route another speaker to `hi` with `ANNOUNCE_ROUTING` to hear Hindi.

## Limits
Only the sim light source is aligned to the traffic (the video light detector cannot be). The
scenario detector is ground truth plus noise, not a real model, and plates are ground truth
(`ENRICH_PLATE_READER=auto`).
