# Myristic

Myristic is a software-only prototype for real-time traffic-violation detection and
behavioral deterrence at Indian intersections. It is designed to explore how existing
camera feeds, configurable intersection geometry, event-driven services, and localized
voice warnings could work together—without requiring road modifications or hardware
in this prototype.

The project is motivated by the danger that red-light running and stopping over stop
lines or pedestrian crossings pose to people walking, cycling, and riding two-wheelers.
Its intended direction is to turn passive traffic monitoring into timely, context-aware
intervention, while retaining evidence and telemetry for review.

> **Prototype status:** This repository implements a simulated intersection and a
> configurable backend, not a validated or production-ready traffic-enforcement system.
> It does not include a trained Indian-road detection model, an ANPR/OCR implementation,
> a vehicle/rider attribute-classification model, physical signal-controller integration,
> or a physical public-address device. Those are integration and validation work, not
> capabilities to assume from the architecture or event schemas. Do not use this
> prototype to make enforcement decisions or as a substitute for safety-critical systems.

## What is implemented

- **Camera and vision pipeline:** OpenCV-backed camera sources and a deterministic
  synthetic intersection source feed BGR frames to a bounded detection/tracking worker.
  Detection can use the built-in scenario detector or an optional, lazily loaded
  Ultralytics detector when a model and its separate dependency are supplied.
- **Violation and evidence processing:** Configurable stop-line and zebra-crossing zones
  support red-light jump, stop-line encroachment, and zebra encroachment detection.
  Violations can be retained with snapshots and clips. A fail-safe enrichment stage
  aggregates vehicle attributes across frames and withholds body or rider colours when
  scene lighting or agreement is not reliable.
- **Traffic-light state:** A simulator and a video-based light source are available.
  A real traffic-controller integration is not included.
- **Announcements:** English, Hindi, and Tamil warning text templates, a prioritized announcement
  queue, optional TTS routing, and a browser audio player are included. Speech is generated
  in memory and is not written to disk. A verified plate can be included if supplied by an
  upstream enrichment source; this repository does not read plates from images.
- **Persistence and edge-to-cloud flow:** SQLite-backed violation/event storage, an
  outbox, heartbeat reporting, and a loopback cloud client support prototype
  store-and-forward testing.
- **API and live updates:** FastAPI endpoints expose system status, camera snapshots and
  streams, detections, zones, violations, audio, announcements, power/light simulations,
  cloud test endpoints, and a WebSocket event feed.
- **Testable services:** Clock, camera, audio, waveform, power, event bus, and other
  services are designed for deterministic tests and swappable sources.

## Architecture

```text
Camera source (simulated, webcam, file, or stream)
              |
              v
       Vision + tracking
              |
              v
  Violation engine <--- light state + configured zones
       |           |
       |           +--> evidence and SQLite persistence
       |           +--> enrichment event interface
       |                       |
       |                       v
       |                 Multilingual warning queue
       |                       |
       |                 browser audio / configured TTS
       |
       +--> event bus --> outbox --> loopback cloud store
                          |
                          +--> WebSocket/API consumers
```

In the default development setup, camera and traffic-light behavior are simulated.
Real camera input can be selected through OpenCV-supported sources. The loopback cloud
client is a local prototype; it is not a hosted cloud service.

## Requirements

- Python 3.12
- `pip` and `venv`
- Linux, macOS, or Windows with an environment that supports the Python dependencies

The core dependencies include FastAPI, Uvicorn, NumPy, OpenCV (headless), SQLAlchemy,
and `tzdata`. Development dependencies add pytest and HTTPX. An optional `espeak`
installation may be used for speech synthesis; tests that require it are skipped when
it is unavailable. The optional Ultralytics detector is not installed by the default
requirements.

## Install

Run commands from the repository root:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r backend/requirements-dev.txt
```

On Windows PowerShell, activate the environment with:

```powershell
.\.venv\Scripts\Activate.ps1
```

## Run the API

### Docker

Build and run the synthetic demo profile with Docker Compose:

```bash
docker compose up --build
```

The console is available at `http://localhost:5173`, and the API remains available
inside Docker at `http://localhost:8000`. The console proxies API and WebSocket
requests to the backend.

The Compose setup persists SQLite databases and evidence under named volumes.
Stop the containers without deleting data:

```bash
docker compose down
```

To remove the containers and persisted data:

```bash
docker compose down -v
```

The container starts with `backend/profiles/demo.env`. Override environment variables
by editing `compose.yaml`, passing them after `docker compose run`, or replacing
`env_file` with your own environment file.

The application expects its working directory to be `backend`, since default database
and zone paths are relative to that directory:

```bash
cd backend
python run.py
```

The API listens on `http://127.0.0.1:8000`. Interactive API documentation is available
at `http://127.0.0.1:8000/docs`; the health check is `http://127.0.0.1:8000/health`.
The app starts its services as part of FastAPI's lifespan and creates the SQLAlchemy
tables on startup.

To run with Uvicorn's reload mode during development instead:

```bash
cd backend
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

### Useful endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Basic health check |
| `GET /time` | Current service-clock snapshot |
| `GET /camera/status` | Camera status |
| `GET /camera/snapshot` | Latest JPEG frame |
| `GET /camera/stream` | MJPEG camera stream |
| `GET /vision/status` | Vision worker status and latency metrics |
| `GET /vision/tracks` | Latest tracked objects |
| `GET /violations` | Recent violations |
| `GET /zones` | Configured intersection zones |
| `GET /announce/status` | Announcement service status |
| `GET /announce/player` | Browser announcement player |
| `GET /cloud/edge/status` | Edge outbox status |
| `GET /ws/status` | WebSocket service status |
| `WS /ws` | Live event/dashboard feed |

Use `/docs` for request schemas, query parameters, and the complete route list. Cloud
ingest and cloud query endpoints require the configured `X-Api-Key`.

## Configuration

Configuration is read from environment variables by the frozen settings object in
`backend/app/config.py`. Set variables in the process environment before starting the
API. Common development settings include:

| Variable | Default | Description |
| --- | --- | --- |
| `CAMERA_SOURCE` | `sim` | `sim`, `webcam[:N]`, `file:<path>`, or an RTSP/HTTP URL |
| `DETECTOR_SOURCE` | `scenario` | `scenario` or `ultralytics:<weights-path>` |
| `LIGHT_SOURCE` | `sim` | `sim` or `video` |
| `LIGHT_SIM_PLAN` | `green:20,yellow:3,red:25` | Simulated light cycle |
| `ZONES_FILE` | `config/zones.json` | Zone configuration path (relative to `backend`) |
| `CLOCK_TIMEZONE` | `Asia/Kolkata` | IANA timezone for local clock output |
| `DB_PATH` | `data/myristic.db` | Violation/evidence database path |
| `CLOUD_DB_PATH` | `data/cloud.db` | Loopback cloud database path |
| `CLOUD_CLIENT` | `loopback` | Prototype cloud client |
| `CLOUD_API_KEY` | empty | API key for protected cloud routes; required for HTTP cloud clients |
| `AUDIO_TTS` | `auto` | TTS selection (`auto`, `espeak`, or `none`) |
| `ANNOUNCE_LANGS` | `en,hi,ta` | Enabled announcement languages |
| `WS_TOKEN` | empty | Optional WebSocket authentication token |

`backend/config/zones.sample.json` is an example zone configuration. Copy it to
`backend/config/zones.json` and set `ZONES_FILE` if you want to use a custom scene.

The project also supports environment variables for camera dimensions and frame rate,
vision rate, tracking thresholds, violation thresholds, evidence retention, power
simulation, announcement routing, outbox behavior, and WebSocket limits. See
`backend/app/config.py` for the complete list.

## Synthetic end-to-end demo

Step 8 includes a scenario profile that connects the simulated camera, detector,
traffic-light alignment, stop-line/zebra zones, enrichment, announcements, outbox,
and loopback cloud store:

```bash
cd backend
set -a
. profiles/demo.env
set +a
python run.py
```

Open `/camera/stream`, `/vision/debug.jpg`, `/light/state`, `/violations`,
`/enrichment/status`, `/announce/player`, and `/cloud/edge/status`. The demo key for
cloud routes is `demo-only-key-change-me`; send it as `X-Api-Key`.

The scenario detector and scenario plate reader use ground truth for software
demonstration. They are not real-world detection or ANPR accuracy.

## Tests

From the repository root, install the development dependencies as shown above, then
run the full suite:

```bash
cd backend
pytest
```

The supplied project baseline is 134 passing tests and 1 skipped test when `espeak` is
not installed. Tests use simulated sources and do not require traffic hardware.

## Project layout

```text
backend/
  app/
    api/        FastAPI routes
    db/         SQLite models, persistence, and cloud store
    detectors/  Detection interfaces and implementations
    nlg/        English, Hindi, and Tamil warning text
    schemas/    API request schemas
    services/   Camera, vision, violations, audio, events, and more
    sources/    Simulated and OpenCV-backed input sources
    vision/     Object tracking
  config/       Sample intersection zones
  data/         Prototype SQLite databases
  storage/      Local application database and storage directories
  tests/        Service and API tests
```

## Scope and next integrations

The architecture provides extension points for a trained detector, an image-based
plate reader, vehicle/rider attribute estimation, municipal signal-controller adapters,
physical loudspeakers, and a hosted cloud/dashboard deployment. Before any real-world
use, those integrations need to be implemented and evaluated on representative Indian
road footage, with accuracy, latency, privacy, security, and operational safety
requirements established and validated.

## License

See [LICENSE](./LICENSE).

## Myristic Console (Phase 1)

The operator dashboard lives in `console/`. It provides a live intersection monitor,
violation review with evidence replay, and system health telemetry. REST and WebSocket
traffic is proxied by Vite to the backend; the frontend does not add CORS behavior or
store credentials in browser storage.

### Install and run against the demo backend

In one terminal, start the FastAPI demo as described above:

```bash
cd backend
set -a
. profiles/demo.env
set +a
python run.py
```

In another terminal:

```bash
cd console
npm install
npm run dev
```

Open `http://127.0.0.1:5173`. Vite defaults to proxying to
`http://127.0.0.1:8000`; copy `.env.example` to `.env` and set `BACKEND_URL` to
override it. The environment file contains no credentials.

### Mock mode

Start the fake REST/WebSocket service in one terminal:

```bash
cd console
npm install
npm run mock
```

In a second terminal, start Vite:

```bash
cd console
npm run dev
```

The mock listens on port 8000 and emits the first violation after about 15 seconds.
If the real backend is already using that port, set `MOCK_PORT` and `BACKEND_URL` to
the same available port, for example `MOCK_PORT=8001 npm run mock` and
`BACKEND_URL=http://127.0.0.1:8001 npm run dev`.

### Console checks

```bash
cd console
npm test
npm run build
```

The test suite covers coordinate/track adapters, plate privacy, announcement
de-duplication, clock correction, live feed caps, and axe checks on each Phase 1 screen.