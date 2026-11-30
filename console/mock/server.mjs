import http from "node:http";
import { WebSocketServer } from "ws";

const port = Number(process.env.MOCK_PORT ?? 8000);
const startedAt = Date.now();
const violations = [];
const announcements = [];
const clients = new Set();
let sequence = 0;
let lastViolationCycle = -1;
let lastLightState = "";
let forcedLight = null;
let forcedLightUntil = 0;
let forcedLightAt = 0;

let scene = {
  camera_id: "cam0",
  frame_size: [960, 540],
  zones: [
    { id: "main_stop_line", kind: "stop_line", points: [[0.3542, 0.3796], [0.3542, 0.7222]], approach: [1, 0], name: "Main stop line" },
    { id: "main_zebra", kind: "zebra", points: [[0.3646, 0.3796], [0.4229, 0.3796], [0.4229, 0.7222], [0.3646, 0.7222]], name: "Main zebra crossing" },
    { id: "main_signal_roi", kind: "signal_roi", points: [[0.8958, 0.0926], [0.9583, 0.0926], [0.9583, 0.2778], [0.8958, 0.2778]], name: "Signal head" },
    { id: "main_junction", kind: "junction", points: [[0.2604, 0.2963], [0.7396, 0.2963], [0.7396, 0.7222], [0.2604, 0.7222]], name: "Junction box" },
  ],
};

const topics = new Map([
  ["light.state_changed", 9],
  ["violation.detected", 4],
  ["violation.enriched", 4],
  ["announce.queued", 4],
  ["announce.played", 4],
  ["vision.tracks", 50],
  ["system.heartbeat", 3],
  ["cloud.sync", 2],
]);

function lightState() {
  if (forcedLight && Date.now() < forcedLightUntil) {
    return { state: forcedLight, seconds_in_state: (Date.now() - forcedLightAt) / 1000 };
  }
  forcedLight = null;
  const elapsed = (Date.now() - startedAt) / 1000;
  const phase = elapsed % 20;
  if (phase < 8) return { state: "green", seconds_in_state: phase };
  if (phase < 10) return { state: "yellow", seconds_in_state: phase - 8 };
  return { state: "red", seconds_in_state: phase - 10 };
}

function tracks() {
  const t = (Date.now() - startedAt) / 1000;
  const x = 0.12 + ((t * 0.025) % 0.62);
  return [
    { id: 21, class: "car", bbox: [x, 0.48, x + 0.09, 0.64] },
    { id: 34, class: "bus", bbox: [0.64 - ((t * 0.014) % 0.3), 0.34, 0.78 - ((t * 0.014) % 0.3), 0.5] },
  ];
}

function makeViolation(id) {
  const ts = Date.now() / 1000;
  const unverified = id % 2 === 0;
  return {
    id: `V${String(id).padStart(8, "0")}`,
    ts,
    detected_ts: ts + 0.12,
    camera_id: "cam0",
    type: id % 3 === 0 ? "stop_line_encroachment" : "red_light_jump",
    track_id: 21 + id,
    vehicle_class: id % 2 === 0 ? "bus" : "motorcycle",
    body_colour: id % 2 === 0 ? "blue" : "black",
    rider_colour: null,
    ...(unverified ? {} : { plate_text: "TN09AB1234" }),
    plate_status: unverified ? "unverified" : "verified",
    plate_conf: unverified ? null : 0.96,
    plate_unverified_reason: unverified ? "low_confidence" : null,
    score: 0.94,
    announced_lang: "en",
    announced_text: unverified
      ? "Attention, blue bus. You crossed the red light."
      : "Attention, black motorcycle. You crossed the red light. Registration: TN09AB1234.",
    announce_status: "played",
    evidence_status: "complete",
    bbox: [420, 220, 540, 330],
    trajectory: [[ts - 1.4, [360, 284]], [ts - 0.8, [395, 285]], [ts, [468, 282]]],
  };
}

function publish(topic, payload) {
  const message = JSON.stringify({ type: "event", id: `${Date.now()}-${++sequence}`, topic, ts: Date.now() / 1000, source: "mock", payload });
  for (const client of clients) {
    if (client.readyState !== 1) continue;
    if (client.topics.some((pattern) => pattern === "*" || (pattern.endsWith(".*") && topic.startsWith(pattern.slice(0, -1))) || pattern === topic)) {
      client.send(message);
    }
  }
}

function createViolation() {
  const id = violations.length + 1;
  const item = makeViolation(id);
  violations.unshift(item);
  violations.splice(200);
  publish("violation.detected", item);
  publish("violation.enriched", { violation_id: item.id, plate_status: item.plate_status, body_colour: item.body_colour });
  const announcement = {
    announcement_id: `A${String(id).padStart(8, "0")}`,
    violation_id: item.id,
    track_id: item.track_id,
    language: item.announced_lang,
    text: item.announced_text,
    priority: 3,
    zone: "Main approach",
    speaker_ids: ["browser"],
    queued_ts: item.ts + 0.2,
    expires_ts: item.ts + 10,
    played_ts: item.ts + 0.5,
    duration_s: 2.4,
    timings: { violation_to_play_ms: 500 },
    output: "browser",
    clip_id: `clip-${id}`,
    status: "played",
  };
  announcements.unshift(announcement);
  announcements.unshift({ ...announcement, status: "queued", played_ts: null });
  publish("announce.queued", announcement);
  publish("announce.played", announcement);
}

function svgScene() {
  const carX = Math.floor(200 + ((Date.now() - startedAt) / 42) % 520);
  return `<svg xmlns="http://www.w3.org/2000/svg" width="960" height="540" viewBox="0 0 960 540">
    <rect width="960" height="540" fill="#758780"/><rect y="105" width="960" height="335" fill="#363d40"/>
    <path d="M0 245H960M0 300H960" stroke="#e2dfc8" stroke-width="4" stroke-dasharray="30 25"/>
    <path d="M80 105V440M150 105V440M770 105V440M840 105V440" stroke="#b8b8ad" stroke-width="2"/>
    <path d="M340 205V390M370 205V390M400 205V390M430 205V390M460 205V390" stroke="#f6f2df" stroke-width="7"/>
    <path d="M300 205V390" stroke="#ef596a" stroke-width="5"/>
    <rect x="${carX}" y="295" width="84" height="46" rx="8" fill="#2677bc" stroke="#e7eef5" stroke-width="2"/>
    <rect x="${carX + 13}" y="302" width="28" height="16" fill="#abd0df"/><rect x="${carX + 48}" y="302" width="20" height="16" fill="#abd0df"/>
    <rect x="590" y="200" width="140" height="68" rx="9" fill="#d6b34c" stroke="#e7eef5" stroke-width="2"/>
    <rect x="605" y="210" width="36" height="20" fill="#abd0df"/><rect x="650" y="210" width="36" height="20" fill="#abd0df"/><rect x="694" y="210" width="25" height="20" fill="#abd0df"/>
    <rect x="870" y="35" width="60" height="120" rx="10" fill="#171c21"/>
    <circle cx="900" cy="61" r="13" fill="${lightState().state === "red" ? "#ff5868" : "#4e3034"}"/>
    <circle cx="900" cy="95" r="13" fill="${lightState().state === "yellow" ? "#ffd166" : "#4b432e"}"/>
    <circle cx="900" cy="129" r="13" fill="${lightState().state === "green" ? "#6de0a8" : "#294237"}"/>
  </svg>`;
}

function sendJson(response, data, status = 200) {
  response.writeHead(status, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
  response.end(JSON.stringify(data));
}

const server = http.createServer((request, response) => {
  const url = new URL(request.url ?? "/", `http://127.0.0.1:${port}`);
  const path = url.pathname;
  const currentLight = lightState();
  const age = Math.max(0, Date.now() - startedAt);

  if (path === "/health") return sendJson(response, { ok: true });
  if (path === "/time") return sendJson(response, {
    utc_iso: new Date().toISOString(),
    local_iso: new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Kolkata", dateStyle: "short", timeStyle: "medium" }).format(new Date()).replace(" ", "T"),
    timezone: "Asia/Kolkata",
    utc_offset_minutes: 330,
    epoch_ms: Date.now(),
    uptime_s: age / 1000,
    offset_s: 0,
  });
  if (path === "/camera/status") return sendJson(response, {
    state: "running", source: "demo-scene", fps: 15, frame_id: Math.floor(age / 66),
    resolution: { width: 960, height: 540 }, last_frame_age_s: 0.08, last_error: null, subscribers: 1,
  });
  if (path === "/camera/stream" || path === "/camera/snapshot" || path === "/vision/debug.jpg" ||
      path === "/zones/cam0/overlay.jpg" || /^\/violations\/[^/]+\/snapshot\.jpg$/.test(path) ||
      /^\/violations\/[^/]+\/clip\.mjpeg$/.test(path)) {
    response.writeHead(200, { "content-type": "image/svg+xml; charset=utf-8", "cache-control": "no-store" });
    response.end(svgScene());
    return;
  }
  if (path === "/vision/status") return sendJson(response, {
    running: true, fps: 14.8, frames_processed: Math.floor(age / 67), tracks: 2, queue_drops: 0,
    frames_skipped: Math.floor(age / 200), queue_size: 0,
    latency_ms: {
      queue_wait: { p50: 1.8, p95: 4.1 }, detect: { p50: 17.4, p95: 23.2 },
      track: { p50: 2.1, p95: 4.8 }, total: { p50: 21.3, p95: 31.7 },
    },
  });
  if (path === "/vision/tracks") return sendJson(response, {
    tracks: tracks().map(({ class: cls, bbox }, index) => {
      const [x1, y1, x2, y2] = bbox;
      return {
        id: index === 0 ? 21 : 34, cls,
        bbox: [x1 * 960, y1 * 540, x2 * 960, y2 * 540],
        footprint: [(x1 + x2) * 480, y2 * 540], velocity: [25, 0],
        state: "confirmed", hits: 19, age_s: 2.3, trajectory: [],
      };
    }),
  });
  if (path === "/zones") return sendJson(response, { scenes: [scene] });
  if (path === "/zones/cam0" && request.method === "GET") return sendJson(response, scene);
  if (path === "/zones/cam0" && request.method === "PUT") {
    let body = "";
    request.on("data", (chunk) => { body += chunk; });
    request.on("end", () => {
      try {
        const saved = JSON.parse(body);
        if (saved.camera_id !== "cam0") return sendJson(response, { detail: "camera_id in body must match the path" }, 422);
        if (!Array.isArray(saved.zones) || saved.zones.some((item) => !Array.isArray(item.points))) {
          return sendJson(response, { detail: "Scene zones must provide point arrays" }, 422);
        }
        scene = saved;
        return sendJson(response, scene);
      } catch {
        return sendJson(response, { detail: "Invalid scene JSON" }, 422);
      }
    });
    return;
  }
  if (path === "/light/state") return sendJson(response, {
    ...currentLight, confidence: 0.99, ts: Date.now() / 1000,
    since_ts: Date.now() / 1000 - currentLight.seconds_in_state, source: "sim",
  });
  if (path === "/light/sim/force" && request.method === "POST") {
    let body = "";
    request.on("data", (chunk) => { body += chunk; });
    request.on("end", () => {
      try {
        const payload = JSON.parse(body);
        if (!["red", "yellow", "green"].includes(payload.state) ||
          !Number.isFinite(payload.duration_s) || payload.duration_s <= 0 || payload.duration_s > 3_600) {
          return sendJson(response, { detail: "Invalid state or duration" }, 422);
        }
        forcedLight = payload.state;
        forcedLightAt = Date.now();
        forcedLightUntil = forcedLightAt + payload.duration_s * 1_000;
        publish("light.state_changed", { state: forcedLight, source: "sim" });
        return sendJson(response, { ok: true, state: forcedLight, duration_s: payload.duration_s });
      } catch {
        return sendJson(response, { detail: "Invalid force request" }, 422);
      }
    });
    return;
  }
  if (path === "/violations") return sendJson(response, { violations });
  if (path === "/violations/status") return sendJson(response, {
    history: violations.length,
    counts: Object.fromEntries(["red_light_jump", "stop_line_encroachment", "zebra_encroachment"].map((kind) => [kind, violations.filter((item) => item.type === kind).length])),
    suppressed_unknown: 0, skipped_unconfirmed: 0, tracked_state: { dedup: 2, side_history: 2 },
    detection_latency_ms: { p50: 120, p95: 180 },
  });
  if (/^\/violations\/[^/]+$/.test(path)) {
    const item = violations.find((entry) => entry.id === decodeURIComponent(path.split("/")[2] ?? ""));
    return item ? sendJson(response, item) : sendJson(response, { error: "not found" }, 404);
  }
  if (path === "/enrichment/status") return sendJson(response, {
    running: true, plate_reader: "demo-ground-truth",
    counts: { enriched: violations.length, plate_verified: violations.filter((item) => item.plate_status === "verified").length, plate_unverified: violations.filter((item) => item.plate_status !== "verified").length, body_colour_known: violations.length },
    plate_unverified_reasons: violations.filter((item) => item.plate_status !== "verified").length ? { low_confidence: violations.filter((item) => item.plate_status !== "verified").length } : {},
    latency_ms: { p50: 31, p95: 49 }, settings: {},
  });
  if (path === "/announce/status") return sendJson(response, {
    counts: { queued: announcements.length, played: announcements.filter((item) => item.status === "played").length, dropped: 0, tts_fallbacks: 0 },
    pending: 0, queues: { browser: 0 },
    timings_ms: {
      violation_to_enriched_ms: { p50: 31, p95: 49 }, enriched_to_text_ms: { p50: 4, p95: 7 },
      text_to_audio_ms: { p50: 18, p95: 42 }, violation_to_play_ms: { p50: 520, p95: 650 },
    },
  });
  if (path === "/announce/log") return sendJson(response, { announcements: announcements.slice(0, Number(url.searchParams.get("limit") ?? 50)) });
  if (/^\/announce\/clips\/[^/]+\.wav$/.test(path)) {
    response.writeHead(200, { "content-type": "audio/wav", "cache-control": "no-store" });
    response.end(Buffer.from("UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=", "base64"));
    return;
  }
  if (path === "/announce/test" && request.method === "POST") {
    let body = "";
    request.on("data", (chunk) => { body += chunk; });
    request.on("end", () => {
      try {
        const payload = JSON.parse(body);
        if (!["en", "hi", "ta"].includes(payload.lang)) return sendJson(response, { detail: "Unsupported announcement language" }, 422);
        if (typeof payload.text !== "string" || payload.text.length > 300) return sendJson(response, { detail: "Text must be at most 300 characters" }, 422);
        const announcementId = `TEST-${Date.now()}`;
        const item = {
          announcement_id: announcementId, violation_id: null, track_id: null,
          language: payload.lang, text: payload.text, priority: 1, zone: payload.zone ?? "",
          speaker_ids: ["browser"], queued_ts: Date.now() / 1_000,
          expires_ts: Date.now() / 1_000 + 10, played_ts: null, duration_s: null,
          timings: {}, output: "browser", clip_id: null, status: "queued",
        };
        announcements.unshift(item);
        publish("announce.queued", item);
        return sendJson(response, { announcement_ids: [announcementId], queued: true }, 202);
      } catch {
        return sendJson(response, { detail: "Invalid JSON" }, 422);
      }
    });
    return;
  }
  if (path === "/cloud/edge/status") return sendJson(response, { online: true, backlog: 0, sent: violations.length, failed: 0, parked: 0, last_error: null, running: true });
  if (path === "/cloud/violations" || path === "/cloud/stats") {
    if (!request.headers["x-api-key"]) return sendJson(response, { detail: "Invalid API key" }, 401);
    if (path === "/cloud/violations") {
      return sendJson(response, { violations: violations.map((item) => ({ id: item.id, payload: item })) });
    }
    const kinds = Object.groupBy(violations, (item) => item.type);
    return sendJson(response, {
      items: violations.length,
      by_kind: Object.fromEntries(Object.entries(kinds).map(([kind, items]) => [kind, items.length])),
      evidence_bytes: 0,
    });
  }
  if (path === "/events/stats") return sendJson(response, {
    running: true, published: sequence, topics: Object.fromEntries(topics), history: sequence,
    subscribers: [{ name: "mock-websocket", pattern: "*" }],
  });
  if (path === "/ws/status") return sendJson(response, { auth: "local_only", clients: clients.size, max_clients: 20 });

  sendJson(response, { detail: "Not found" }, 404);
});

const webSocketServer = new WebSocketServer({ noServer: true });
server.on("upgrade", (request, socket, head) => {
  if (new URL(request.url ?? "/", `http://127.0.0.1:${port}`).pathname !== "/ws") {
    socket.destroy();
    return;
  }
  webSocketServer.handleUpgrade(request, socket, head, (client) => webSocketServer.emit("connection", client, request));
});

webSocketServer.on("connection", (client) => {
  client.topics = [];
  clients.add(client);
  client.send(JSON.stringify({ type: "hello" }));
  client.on("message", (raw) => {
    let message;
    try { message = JSON.parse(raw.toString()); } catch { return; }
    if (message.op === "subscribe" && Array.isArray(message.topics)) client.topics = message.topics;
    if (message.op === "ping") client.send(JSON.stringify({ type: "pong" }));
  });
  client.on("close", () => clients.delete(client));
});

setInterval(() => {
  const current = lightState();
  if (current.state !== lastLightState) {
    lastLightState = current.state;
    publish("light.state_changed", { state: current.state, seconds_in_state: current.seconds_in_state, source: "sim" });
  }
  publish("vision.tracks", { tracks: tracks() });
  const elapsed = (Date.now() - startedAt) / 1000;
  const cycle = elapsed >= 15 ? Math.floor((elapsed - 15) / 20) : -1;
  if (cycle >= 0 && cycle !== lastViolationCycle) {
    lastViolationCycle = cycle;
    createViolation();
  }
}, 200);

server.listen(port, "127.0.0.1", () => {
  console.log(`Myristic mock backend listening at http://127.0.0.1:${port}`);
  console.log("First simulated violation arrives about 15 seconds after startup.");
});
