import type {
  Announcement,
  NormalizedTrack,
  PixelTrack,
  Violation,
} from "./schemas";
import { announcementSchema } from "./schemas";

export type SceneTrack = {
  id: string;
  vehicleClass: string;
  bbox: [number, number, number, number];
};

export function pixelBboxToNormalized(
  bbox: readonly [number, number, number, number],
  width: number,
  height: number,
): [number, number, number, number] {
  return [
    clamp(bbox[0] / width),
    clamp(bbox[1] / height),
    clamp(bbox[2] / width),
    clamp(bbox[3] / height),
  ];
}

export function adaptRestTrack(
  track: PixelTrack,
  frameSize: readonly [number, number],
): SceneTrack {
  return {
    id: String(track.id),
    vehicleClass: track.cls,
    bbox: pixelBboxToNormalized(track.bbox, frameSize[0], frameSize[1]),
  };
}

export function adaptWebsocketTrack(track: NormalizedTrack): SceneTrack {
  return {
    id: String(track.id),
    vehicleClass: track.class,
    bbox: [
      clamp(track.bbox[0]),
      clamp(track.bbox[1]),
      clamp(track.bbox[2]),
      clamp(track.bbox[3]),
    ],
  };
}

export function adaptViolation(violation: Violation): Violation {
  if (violation.plate_status === "verified") return violation;
  return { ...violation, plate_text: null };
}

export function pixelTrajectoryToNormalized(
  trajectory: NonNullable<Violation["trajectory"]>,
  width: number,
  height: number,
): Array<[number, number]> {
  return trajectory.map(([, [x, y]]) => [clamp(x / width), clamp(y / height)]);
}

export function deduplicateAnnouncements(rows: Announcement[]): Announcement[] {
  const newestById = new Map<string, Announcement>();
  for (const row of rows) {
    const previous = newestById.get(row.announcement_id);
    if (!previous || announcementRank(row) >= announcementRank(previous)) {
      newestById.set(row.announcement_id, row);
    }
  }
  return [...newestById.values()].sort((a, b) => b.queued_ts - a.queued_ts);
}

export function adaptAnnouncementEvent(
  topic: string,
  payload: Record<string, unknown>,
): Announcement | null {
  const status = topic === "announce.queued"
    ? "queued"
    : topic === "announce.played"
      ? "played"
      : topic === "announce.dropped"
        ? "dropped"
        : null;
  if (!status) return null;

  const parsed = announcementSchema.safeParse({
    ...payload,
    status,
    played_ts: payload.played_ts ?? null,
    clip_id: payload.clip_id ?? null,
  });
  return parsed.success ? parsed.data : null;
}

function announcementRank(item: Announcement): number {
  if (item.played_ts !== null && item.played_ts !== undefined) return item.played_ts;
  if (item.status === "played") return item.queued_ts + 1;
  return item.queued_ts;
}

function clamp(value: number): number {
  return Math.min(1, Math.max(0, value));
}
