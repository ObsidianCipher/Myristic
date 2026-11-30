import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";

const now = Date.now();
export const cloudKeysSeen: string[] = [];

export const server = setupServer(
  http.get("*/health", () => HttpResponse.json({ ok: true })),
  http.get("*/time", () => HttpResponse.json({
    utc_iso: new Date(now).toISOString(),
    local_iso: "2026-11-30T20:00:00+05:30",
    timezone: "Asia/Kolkata",
    utc_offset_minutes: 330,
    epoch_ms: now,
    uptime_s: 30,
    offset_s: 0,
  })),
  http.get("*/camera/status", () => HttpResponse.json({
    state: "running",
    source: "sim",
    fps: 15,
    frame_id: 45,
    resolution: { width: 960, height: 540 },
    last_frame_age_s: 0.1,
    last_error: null,
    subscribers: 1,
  })),
  http.get("*/vision/status", () => HttpResponse.json({
    running: true,
    fps: 15,
    frames_processed: 450,
    tracks: 1,
    queue_drops: 0,
    frames_skipped: 2,
    queue_size: 0,
    latency_ms: { total: { p50: 20, p95: 30 }, detect: { p50: 16, p95: 24 } },
  })),
  http.get("*/vision/tracks", () => HttpResponse.json({ tracks: [] })),
  http.get("*/light/state", () => HttpResponse.json({
    state: "green",
    confidence: 1,
    ts: now / 1_000,
    since_ts: now / 1_000 - 2,
    seconds_in_state: 2,
    source: "sim",
  })),
  http.get("*/zones", () => HttpResponse.json({ scenes: [{
    camera_id: "cam0",
    frame_size: [960, 540],
    zones: [
      { id: "stop", kind: "stop_line", points: [[0.35, 0.3], [0.35, 0.7]], approach: [1, 0], name: "Stop line" },
      { id: "crossing", kind: "zebra", points: [[0.4, 0.3], [0.48, 0.3], [0.48, 0.7], [0.4, 0.7]], name: "Zebra crossing" },
    ],
  }] })),
  http.get("*/violations", () => HttpResponse.json({ violations: [] })),
  http.get("*/violations/status", () => HttpResponse.json({
    history: 0,
    counts: { red_light_jump: 0, stop_line_encroachment: 0, zebra_encroachment: 0 },
    suppressed_unknown: 0,
    skipped_unconfirmed: 0,
    tracked_state: { dedup: 0, side_history: 0 },
    detection_latency_ms: { p50: 100, p95: 180 },
  })),
  http.get("*/enrichment/status", () => HttpResponse.json({
    running: true,
    plate_reader: "demo",
    counts: { enriched: 0, plate_verified: 0, plate_unverified: 0, body_colour_known: 0 },
    plate_unverified_reasons: {},
    latency_ms: { p50: 10, p95: 20 },
    settings: {},
  })),
  http.get("*/announce/status", () => HttpResponse.json({
    counts: { queued: 0, played: 0, dropped: 0, tts_fallbacks: 0 },
    pending: 0,
    queues: { browser: 0 },
    timings_ms: { violation_to_play_ms: { p50: 500, p95: 700 } },
  })),
  http.get("*/announce/log", () => HttpResponse.json({ announcements: [
    { announcement_id: "TA-1", violation_id: "V1", language: "ta", text: "கவனம்", queued_ts: now / 1_000, played_ts: now / 1_000 + 1, clip_id: "ta-clip", status: "played" },
    { announcement_id: "HI-1", violation_id: "V2", language: "hi", text: "ध्यान दें", queued_ts: now / 1_000 - 1, played_ts: null, clip_id: "hi-clip", status: "queued" },
  ] })),
  http.get("*/cloud/edge/status", () => HttpResponse.json({
    online: true, backlog: 0, sent: 0, failed: 0, parked: 0, last_error: null, running: true,
  })),
  http.get("*/events/stats", () => HttpResponse.json({
    running: true, published: 10, topics: {}, history: 10, subscribers: [],
  })),
  http.get("*/ws/status", () => HttpResponse.json({
    auth: "local_only", clients: 0, max_clients: 20,
  })),
  http.get("*/cloud/stats", ({ request }) => {
    const key = request.headers.get("x-api-key");
    if (key) cloudKeysSeen.push(key);
    return key
      ? HttpResponse.json({ items: 0, by_kind: {}, evidence_bytes: 0 })
      : HttpResponse.json({ detail: "Invalid API key" }, { status: 401 });
  }),
  http.get("*/cloud/violations", ({ request }) => {
    const key = request.headers.get("x-api-key");
    if (key) cloudKeysSeen.push(key);
    return key
      ? HttpResponse.json({ violations: [] })
      : HttpResponse.json({ detail: "Invalid API key" }, { status: 401 });
  }),
  http.post("*/announce/test", async ({ request }) => {
    const body: unknown = await request.json();
    if (typeof body === "object" && body !== null && "text" in body && body.text === "unsupported") {
      return HttpResponse.json({ detail: "Unsupported announcement language" }, { status: 422 });
    }
    return HttpResponse.json({ announcement_ids: ["TEST-1"], queued: true }, { status: 202 });
  }),
);
