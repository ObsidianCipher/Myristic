export function formatServiceTime(epochSeconds: number, offsetMs: number, timeZone: string): string {
  const correctedDate = new Date(epochSeconds * 1_000 + offsetMs);
  return new Intl.DateTimeFormat("en-IN", {
    timeZone,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(correctedDate);
}

export function serviceClockOffset(epochMs: number, receivedAtMs: number): number {
  return epochMs - receivedAtMs;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "—";
  return `${Math.max(0, seconds).toFixed(1)}s`;
}
