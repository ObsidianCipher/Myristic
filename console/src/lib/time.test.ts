import { describe, expect, it } from "vitest";
import { formatServiceTime, serviceClockOffset } from "./time";

describe("service clock correction", () => {
  it("applies server clock skew before formatting in the service timezone", () => {
    const serverEpochMs = 1_700_000_010_000;
    const receivedAtMs = 1_700_000_000_000;
    const offset = serviceClockOffset(serverEpochMs, receivedAtMs);
    expect(offset).toBe(10_000);
    expect(formatServiceTime(receivedAtMs / 1_000, offset, "Asia/Kolkata")).toBe(
      new Intl.DateTimeFormat("en-IN", {
        timeZone: "Asia/Kolkata",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      }).format(new Date(serverEpochMs)),
    );
  });
});
