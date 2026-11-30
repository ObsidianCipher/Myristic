import { create } from "zustand";
import { z } from "zod";
import { normalizedTrackSchema } from "../api/schemas";
import { adaptWebsocketTrack, type SceneTrack } from "../api/adapters";
import { adaptAnnouncementEvent } from "../api/adapters";
import { violationSchema, type Announcement, type Violation } from "../api/schemas";

export type LiveEvent = {
  id: string;
  topic: string;
  ts: number;
  payload: Record<string, unknown>;
};

type LiveState = {
  connected: boolean;
  tracks: SceneTrack[];
  events: LiveEvent[];
  liveViolations: Violation[];
  announcements: Announcement[];
  lastEventId: string | null;
  setConnected: (connected: boolean) => void;
  acceptBatch: (messages: unknown[]) => void;
};

export const useLiveStore = create<LiveState>((set) => ({
  connected: false,
  tracks: [],
  events: [],
  liveViolations: [],
  announcements: [],
  lastEventId: null,
  setConnected: (connected) => set({ connected }),
  acceptBatch: (messages) =>
    set((state) => {
      let tracks = state.tracks;
      let events = state.events;
      let liveViolations = state.liveViolations;
      let announcements = state.announcements;
      let lastEventId = state.lastEventId;

      for (const raw of messages) {
        const event = eventMessageSchema.safeParse(raw);
        if (!event.success) continue;
        if (event.data.type !== "event") continue;
        const message = event.data;
        if (message.topic === "vision.tracks") {
          const parsed = tracksPayloadSchema.safeParse(message.payload);
          if (parsed.success) {
            tracks = parsed.data.tracks.map(adaptWebsocketTrack);
          }
          continue;
        }

        lastEventId = message.id;
        events = [
          {
            id: message.id,
            topic: message.topic,
            ts: message.ts,
            payload: message.payload,
          },
          ...events,
        ].slice(0, 200);

        if (message.topic.startsWith("announce.")) {
          const announcement = adaptAnnouncementEvent(message.topic, message.payload);
          if (announcement) {
            announcements = [
              announcement,
              ...announcements.filter((item) => item.announcement_id !== announcement.announcement_id),
            ].slice(0, 500);
          }
        }

        if (message.topic === "violation.detected") {
          const parsedViolation = violationSchema.safeParse(message.payload);
          if (parsedViolation.success) {
            const violation = parsedViolation.data;
            liveViolations = [
              violation,
              ...liveViolations.filter((item) => item.id !== violation.id),
            ].slice(0, 200);
          }
        }
      }

      return { tracks, events, liveViolations, announcements, lastEventId };
    }),
}));

const eventMessageSchema = z.object({
  type: z.literal("event"),
  id: z.string(),
  topic: z.string(),
  ts: z.number(),
  payload: z.record(z.string(), z.unknown()),
});
const tracksPayloadSchema = z.object({
  tracks: z.array(normalizedTrackSchema),
});
