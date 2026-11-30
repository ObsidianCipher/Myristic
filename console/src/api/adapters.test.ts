import { describe, expect, it } from "vitest";
import {
  adaptRestTrack,
  adaptAnnouncementEvent,
  adaptWebsocketTrack,
  deduplicateAnnouncements,
  pixelBboxToNormalized,
} from "./adapters";
import { announcementSchema, pixelTrackSchema } from "./schemas";

describe("coordinate and track adapters", () => {
  it("converts pixel coordinates to normalized frame coordinates", () => {
    expect(pixelBboxToNormalized([96, 54, 480, 270], 960, 540)).toEqual([
      0.1, 0.1, 0.5, 0.5,
    ]);
  });

  it("adapts REST cls and pixel boxes separately from WS class and normalized boxes", () => {
    const restTrack = pixelTrackSchema.parse({
      id: 8,
      cls: "bus",
      bbox: [96, 54, 480, 270],
    });
    expect(adaptRestTrack(restTrack, [960, 540])).toEqual({
      id: "8",
      vehicleClass: "bus",
      bbox: [0.1, 0.1, 0.5, 0.5],
    });
    expect(adaptWebsocketTrack({
      id: 8,
      class: "car",
      bbox: [0.2, 0.1, 0.4, 0.5],
    })).toEqual({
      id: "8",
      vehicleClass: "car",
      bbox: [0.2, 0.1, 0.4, 0.5],
    });
  });

  it("keeps the newest announcement state for each announcement id", () => {
    const queued = announcementSchema.parse({
      announcement_id: "A1",
      language: "en",
      text: "Warning",
      queued_ts: 10,
      played_ts: null,
      status: "queued",
    });
    const played = announcementSchema.parse({
      ...queued,
      played_ts: 11,
      status: "played",
    });
    expect(deduplicateAnnouncements([queued, played])).toEqual([played]);
  });

  it("adapts announcement events for the Voice log and ignores incomplete payloads", () => {
    const queued = adaptAnnouncementEvent("announce.queued", {
      announcement_id: "A2",
      language: "en",
      text: "Warning",
      queued_ts: 12,
    });
    expect(queued).toMatchObject({ announcement_id: "A2", status: "queued" });
    expect(adaptAnnouncementEvent("announce.played", {
      announcement_id: "A2",
      language: "en",
      text: "Warning",
      queued_ts: 12,
      played_ts: 13,
      clip_id: "clip-2",
    })).toMatchObject({ announcement_id: "A2", status: "played", played_ts: 13 });
    expect(adaptAnnouncementEvent("announce.dropped", { announcement_id: "A3" })).toBeNull();
  });
});
