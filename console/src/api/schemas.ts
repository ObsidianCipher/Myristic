import { z } from "zod";

const pointSchema = z.tuple([z.number(), z.number()]);
const bboxSchema = z.tuple([z.number(), z.number(), z.number(), z.number()]);
const trajectorySchema = z.array(z.tuple([z.number(), pointSchema]));

export const healthSchema = z.object({ ok: z.boolean() });

export const timeSchema = z.object({
  utc_iso: z.string(),
  local_iso: z.string(),
  timezone: z.string(),
  utc_offset_minutes: z.number(),
  epoch_ms: z.number(),
  uptime_s: z.number(),
  offset_s: z.number(),
});

export const cameraStatusSchema = z.object({
  state: z.string(),
  source: z.string().nullable().optional(),
  fps: z.number().nullable().optional(),
  frame_id: z.number().nullable().optional(),
  resolution: z.object({ width: z.number(), height: z.number() }).nullable().optional(),
  last_frame_age_s: z.number().nullable().optional(),
  last_error: z.string().nullable().optional(),
  subscribers: z.number().optional(),
});

export const metricPercentilesSchema = z.object({
  p50: z.number().nullable().optional(),
  p95: z.number().nullable().optional(),
});

export const visionStatusSchema = z.object({
  running: z.boolean(),
  fps: z.number(),
  frames_processed: z.number(),
  tracks: z.number(),
  queue_drops: z.number(),
  frames_skipped: z.number(),
  queue_size: z.number(),
  latency_ms: z.record(z.string(), metricPercentilesSchema),
});

export const pixelTrackSchema = z.object({
  id: z.union([z.number(), z.string()]),
  cls: z.string(),
  conf: z.number().optional(),
  bbox: bboxSchema,
  footprint: pointSchema.optional(),
  velocity: pointSchema.optional(),
  state: z.string().optional(),
  hits: z.number().optional(),
  age_s: z.number().optional(),
  trajectory: trajectorySchema.optional(),
});

export const pixelTracksResponseSchema = z.object({
  tracks: z.array(pixelTrackSchema),
});

export const normalizedTrackSchema = z.object({
  id: z.union([z.number(), z.string()]),
  class: z.string(),
  bbox: bboxSchema,
});

export const zoneSchema = z.object({
  id: z.string(),
  kind: z.enum(["stop_line", "zebra", "signal_roi", "junction"]),
  points: z.array(pointSchema),
  approach: pointSchema.nullable().optional(),
  name: z.string().optional(),
});

export const sceneSchema = z.object({
  camera_id: z.string(),
  frame_size: z.tuple([z.number(), z.number()]),
  zones: z.array(zoneSchema),
});

export const zonesResponseSchema = z.object({ scenes: z.array(sceneSchema) });

export const lightStateSchema = z.object({
  state: z.enum(["red", "yellow", "green"]),
  confidence: z.number(),
  ts: z.number(),
  since_ts: z.number(),
  seconds_in_state: z.number(),
  source: z.string(),
});

export const violationSchema = z.object({
  id: z.string(),
  ts: z.number(),
  detected_ts: z.number().optional(),
  camera_id: z.string().optional(),
  type: z.enum(["red_light_jump", "stop_line_encroachment", "zebra_encroachment"]),
  track_id: z.union([z.number(), z.string()]).optional(),
  vehicle_class: z.string().optional(),
  body_colour: z.string().nullable().optional(),
  rider_colour: z.string().nullable().optional(),
  plate_text: z.string().nullable().optional(),
  plate_status: z.enum(["verified", "unverified"]).optional(),
  plate_conf: z.number().nullable().optional(),
  plate_unverified_reason: z.string().nullable().optional(),
  plate_reason: z.string().nullable().optional(),
  score: z.number().optional(),
  announced_lang: z.string().nullable().optional(),
  announced_text: z.string().nullable().optional(),
  announce_status: z.string().nullable().optional(),
  evidence_status: z.string().nullable().optional(),
  bbox: bboxSchema.optional(),
  trajectory: trajectorySchema.optional(),
});

export const violationsResponseSchema = z.object({
  violations: z.array(violationSchema),
});

export const violationStatusSchema = z.object({
  history: z.number().optional(),
  counts: z.record(z.string(), z.number()),
  suppressed_unknown: z.number(),
  skipped_unconfirmed: z.number(),
  tracked_state: z.record(z.string(), z.number()).optional(),
  detection_latency_ms: metricPercentilesSchema,
});

export const enrichmentStatusSchema = z.object({
  running: z.boolean(),
  plate_reader: z.string().optional(),
  counts: z.record(z.string(), z.number()),
  plate_unverified_reasons: z.record(z.string(), z.number()),
  latency_ms: metricPercentilesSchema.nullable(),
});

export const announcementStatusSchema = z.object({
  counts: z.object({
    queued: z.number(),
    played: z.number(),
    dropped: z.number(),
    tts_fallbacks: z.number(),
  }),
  pending: z.number(),
  queues: z.record(z.string(), z.number()).optional(),
  timings_ms: z.object({
    violation_to_enriched_ms: metricPercentilesSchema.nullable().optional(),
    enriched_to_text_ms: metricPercentilesSchema.nullable().optional(),
    text_to_audio_ms: metricPercentilesSchema.nullable().optional(),
    violation_to_play_ms: metricPercentilesSchema.nullable().optional(),
  }),
});

export const announcementSchema = z.object({
  announcement_id: z.string(),
  violation_id: z.string().nullable().optional(),
  track_id: z.union([z.number(), z.string()]).nullable().optional(),
  language: z.string(),
  text: z.string(),
  priority: z.number().optional(),
  zone: z.string().optional(),
  speaker_ids: z.array(z.string()).optional(),
  queued_ts: z.number(),
  expires_ts: z.number().optional(),
  played_ts: z.number().nullable().optional(),
  duration_s: z.number().nullable().optional(),
  timings: z.record(z.string(), z.number().nullable()).optional(),
  output: z.string().optional(),
  clip_id: z.string().nullable().optional(),
  status: z.string(),
});

export const announcementLogSchema = z.object({
  announcements: z.array(announcementSchema),
});

export const cloudStatusSchema = z.object({
  online: z.boolean(),
  backlog: z.number(),
  sent: z.number(),
  failed: z.number(),
  parked: z.number(),
  last_error: z.string().nullable(),
  running: z.boolean(),
});

export const eventStatsSchema = z.object({
  running: z.boolean(),
  published: z.number(),
  topics: z.record(z.string(), z.number()).or(z.array(z.string())),
  history: z.number(),
  subscribers: z.union([z.number(), z.array(z.unknown())]).transform((value) =>
    typeof value === "number" ? value : value.length),
});

export const websocketStatusSchema = z.object({
  auth: z.enum(["local_only", "token"]),
  clients: z.number(),
  max_clients: z.number(),
});

export const cloudViolationsSchema = z.object({
  violations: z.array(z.object({
    id: z.string(),
    payload: z.record(z.string(), z.unknown()),
  })),
});

export const cloudStatsSchema = z.object({
  items: z.number(),
  by_kind: z.record(z.string(), z.number()),
  evidence_bytes: z.number(),
});

export const queuedAnnouncementSchema = z.object({
  announcement_ids: z.array(z.string()),
  queued: z.boolean(),
});

export type CloudViolation = z.infer<typeof cloudViolationsSchema>["violations"][number];
export type CloudStats = z.infer<typeof cloudStatsSchema>;
export type CameraStatus = z.infer<typeof cameraStatusSchema>;
export type VisionStatus = z.infer<typeof visionStatusSchema>;
export type PixelTrack = z.infer<typeof pixelTrackSchema>;
export type NormalizedTrack = z.infer<typeof normalizedTrackSchema>;
export type Scene = z.infer<typeof sceneSchema>;
export type Violation = z.infer<typeof violationSchema>;
export type LightState = z.infer<typeof lightStateSchema>;
export type Announcement = z.infer<typeof announcementSchema>;
export type ViolationStatus = z.infer<typeof violationStatusSchema>;
export type EnrichmentStatus = z.infer<typeof enrichmentStatusSchema>;
export type AnnouncementStatus = z.infer<typeof announcementStatusSchema>;
export type CloudStatus = z.infer<typeof cloudStatusSchema>;
export type EventStats = z.infer<typeof eventStatsSchema>;
export type WebsocketStatus = z.infer<typeof websocketStatusSchema>;
