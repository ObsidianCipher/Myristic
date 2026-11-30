import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { JSX, ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useWebSocket } from "./useWebSocket";

class MockSocket {
  static OPEN = 1;
  static instances: MockSocket[] = [];
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  sent: string[] = [];

  constructor() {
    MockSocket.instances.push(this);
  }

  send(message: string): void {
    this.sent.push(message);
  }

  close(): void {
    this.readyState = 3;
    this.onclose?.();
  }

  open(): void {
    this.readyState = MockSocket.OPEN;
    this.onopen?.();
  }

  receive(message: unknown): void {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  MockSocket.instances = [];
});

beforeEach(() => {
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) =>
    window.setTimeout(() => callback(Date.now()), 0));
  vi.stubGlobal("cancelAnimationFrame", (id: number) => window.clearTimeout(id));
});

describe("WebSocket connection manager", () => {
  it("subscribes after hello and sends periodic keepalive pings", () => {
    vi.useFakeTimers();
    vi.stubGlobal("WebSocket", MockSocket);
    const { unmount } = renderManager();
    const socket = MockSocket.instances[0];
    expect(socket).toBeDefined();
    if (!socket) throw new Error("WebSocket was not created");

    act(() => {
      socket.open();
      socket.receive({ type: "hello" });
    });

    const subscription = socket.sent.map((message) => JSON.parse(message) as unknown);
    expect(subscription).toContainEqual(expect.objectContaining({
      op: "subscribe",
      topics: expect.arrayContaining(["violation.*", "vision.tracks"]),
    }));

    act(() => vi.advanceTimersByTime(25_000));
    expect(socket.sent).toContain('{"op":"ping"}');
    unmount();
  });

  it("reconnects with backoff and resubscribes using the last event id", () => {
    vi.useFakeTimers();
    vi.stubGlobal("WebSocket", MockSocket);
    const { unmount } = renderManager();
    const first = MockSocket.instances[0];
    if (!first) throw new Error("Initial WebSocket was not created");

    act(() => {
      first.open();
      first.receive({ type: "hello" });
      first.receive({
        type: "event",
        id: "event-42",
        topic: "system.heartbeat",
        ts: 42,
        payload: {},
      });
      first.close();
      vi.advanceTimersByTime(999);
    });
    expect(MockSocket.instances).toHaveLength(1);

    act(() => vi.advanceTimersByTime(1));
    const second = MockSocket.instances[1];
    if (!second) throw new Error("Reconnect did not create a WebSocket");
    act(() => {
      second.close();
      vi.advanceTimersByTime(1_999);
    });
    expect(MockSocket.instances).toHaveLength(2);
    act(() => vi.advanceTimersByTime(1));
    const third = MockSocket.instances[2];
    if (!third) throw new Error("Second backoff did not reconnect");
    act(() => {
      third.open();
      third.receive({ type: "hello" });
    });
    expect(third.sent.map((message) => JSON.parse(message) as unknown)).toContainEqual(
      expect.objectContaining({ op: "subscribe", last_event_id: "event-42" }),
    );
    unmount();
  });

  it("refetches on a gap and ignores malformed wire messages", () => {
    vi.useFakeTimers();
    vi.stubGlobal("WebSocket", MockSocket);
    const { queryClient, unmount } = renderManager();
    const refetch = vi.spyOn(queryClient, "invalidateQueries");
    const socket = MockSocket.instances[0];
    if (!socket) throw new Error("WebSocket was not created");
    act(() => {
      socket.open();
      socket.receive({ type: "gap" });
      socket.onmessage?.({ data: "not-json" });
    });
    expect(refetch).toHaveBeenCalledOnce();
    unmount();
  });
});

function renderManager(): {
  queryClient: QueryClient;
  unmount: () => void;
} {
  const queryClient = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }): JSX.Element => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  const hook = renderHook(() => useWebSocket(true, ""), { wrapper });
  return { queryClient, unmount: hook.unmount };
}
