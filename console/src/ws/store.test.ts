import { describe, expect, it } from "vitest";
import { useLiveStore } from "./store";

describe("live event store", () => {
  it("caps the event feed at 200 rows and ignores malformed messages", () => {
    const events = Array.from({ length: 225 }, (_, index) => ({
      type: "event",
      id: `event-${index}`,
      topic: "system.heartbeat",
      ts: index,
      payload: {},
    }));
    useLiveStore.getState().acceptBatch([...events, { type: "event", payload: "bad" }]);
    expect(useLiveStore.getState().events).toHaveLength(200);
    expect(useLiveStore.getState().events[0]?.id).toBe("event-224");
  });
});
