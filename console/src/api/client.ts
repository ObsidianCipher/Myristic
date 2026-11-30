import { z, type ZodType } from "zod";
import {
  announcementLogSchema,
  announcementStatusSchema,
  cameraStatusSchema,
  cloudStatsSchema,
  cloudViolationsSchema,
  cloudStatusSchema,
  enrichmentStatusSchema,
  eventStatsSchema,
  healthSchema,
  lightStateSchema,
  pixelTracksResponseSchema,
  queuedAnnouncementSchema,
  sceneSchema,
  timeSchema,
  violationStatusSchema,
  violationsResponseSchema,
  visionStatusSchema,
  websocketStatusSchema,
  zonesResponseSchema,
  violationSchema,
} from "./schemas";

export class EndpointError extends Error {
  constructor(
    public readonly endpoint: string,
    message: string,
    public readonly contractMismatch = false,
  ) {
    super(message);
    this.name = "EndpointError";
  }
}

export async function getJson<T>(endpoint: string, schema: ZodType<T>): Promise<T> {
  let response: Response;
  try {
    response = await fetch(endpoint, { headers: { Accept: "application/json" } });
  } catch (error) {
    throw new EndpointError(
      endpoint,
      error instanceof Error ? error.message : "Network request failed",
    );
  }
  if (!response.ok) {
    throw new EndpointError(endpoint, `HTTP ${response.status}`);
  }

  let data: unknown;
  try {
    data = await response.json();
  } catch {
    throw new EndpointError(endpoint, "Response was not valid JSON", true);
  }
  const parsed = schema.safeParse(data);
  if (!parsed.success) {
    throw new EndpointError(endpoint, parsed.error.issues[0]?.message ?? "Invalid response", true);
  }
  return parsed.data;
}

export async function sendJson<T>(
  endpoint: string,
  method: "POST" | "PUT",
  body: unknown,
  schema: ZodType<T>,
  headers: Record<string, string> = {},
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(endpoint, {
      method,
      headers: { "Content-Type": "application/json", Accept: "application/json", ...headers },
      body: JSON.stringify(body),
    });
  } catch (error) {
    throw new EndpointError(endpoint, error instanceof Error ? error.message : "Network request failed");
  }
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = z.object({ detail: z.string() }).safeParse(data);
    throw new EndpointError(endpoint, detail.success ? detail.data.detail : `HTTP ${response.status}`);
  }
  const parsed = schema.safeParse(data);
  if (!parsed.success) {
    throw new EndpointError(endpoint, parsed.error.issues[0]?.message ?? "Invalid response", true);
  }
  return parsed.data;
}

export const api = {
  health: () => getJson("/health", healthSchema),
  time: () => getJson("/time", timeSchema),
  camera: () => getJson("/camera/status", cameraStatusSchema),
  vision: () => getJson("/vision/status", visionStatusSchema),
  tracks: () => getJson("/vision/tracks", pixelTracksResponseSchema),
  light: () => getJson("/light/state", lightStateSchema),
  zones: () => getJson("/zones", zonesResponseSchema),
  violations: () => getJson("/violations?limit=200", violationsResponseSchema),
  violation: (id: string) => getJson(`/violations/${encodeURIComponent(id)}`, violationSchema),
  violationStatus: () => getJson("/violations/status", violationStatusSchema),
  enrichment: () => getJson("/enrichment/status", enrichmentStatusSchema),
  announcements: () => getJson("/announce/status", announcementStatusSchema),
  announcementLog: () => getJson("/announce/log?limit=100", announcementLogSchema),
  cloud: () => getJson("/cloud/edge/status", cloudStatusSchema),
  events: () => getJson("/events/stats", eventStatsSchema),
  websocket: () => getJson("/ws/status", websocketStatusSchema),
  testAnnouncement: (payload: { lang: string; text: string; zone: string }) =>
    sendJson("/announce/test", "POST", payload, queuedAnnouncementSchema),
  forceLight: (payload: { state: "red" | "yellow" | "green"; duration_s: number }) =>
    sendJson("/light/sim/force", "POST", payload, z.object({
      ok: z.boolean(),
      state: z.enum(["red", "yellow", "green"]),
      duration_s: z.number(),
    })),
  saveScene: (scene: z.infer<typeof sceneSchema>) =>
    sendJson(`/zones/${encodeURIComponent(scene.camera_id)}`, "PUT", scene, sceneSchema),
  cloudViolations: (apiKey: string) =>
    getJsonWithHeaders("/cloud/violations?limit=100", cloudViolationsSchema, {
      "X-Api-Key": apiKey,
    }),
  cloudStats: (apiKey: string) =>
    getJsonWithHeaders("/cloud/stats", cloudStatsSchema, { "X-Api-Key": apiKey }),
};

async function getJsonWithHeaders<T>(
  endpoint: string,
  schema: ZodType<T>,
  headers: Record<string, string>,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(endpoint, {
      headers: { Accept: "application/json", ...headers },
    });
  } catch (error) {
    throw new EndpointError(endpoint, error instanceof Error ? error.message : "Network request failed");
  }
  if (!response.ok) throw new EndpointError(endpoint, `HTTP ${response.status}`);
  let data: unknown;
  try {
    data = await response.json();
  } catch {
    throw new EndpointError(endpoint, "Response was not valid JSON", true);
  }
  const parsed = schema.safeParse(data);
  if (!parsed.success) {
    throw new EndpointError(endpoint, parsed.error.issues[0]?.message ?? "Invalid response", true);
  }
  return parsed.data;
}

export async function retryEndpoint(endpoint: string): Promise<void> {
  const response = await fetch(endpoint, { cache: "no-store" });
  if (!response.ok) throw new EndpointError(endpoint, `HTTP ${response.status}`);
  const body: unknown = await response.json();
  if (!z.object({ ok: z.boolean() }).safeParse(body).success) {
    throw new EndpointError(endpoint, "Invalid health response", true);
  }
}
