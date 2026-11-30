import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { z } from "zod";
import { useLiveStore } from "./store";

const TOPICS = [
  "violation.*",
  "announce.*",
  "light.state_changed",
  "vision.tracks",
  "system.heartbeat",
  "cloud.sync",
];

export function useWebSocket(enabled: boolean, token: string): void {
  const queryClient = useQueryClient();
  const setConnected = useLiveStore((state) => state.setConnected);
  const acceptBatch = useLiveStore((state) => state.acceptBatch);
  const batchRef = useRef<unknown[]>([]);

  useEffect(() => {
    if (!enabled) {
      setConnected(false);
      return;
    }

    let active = true;
    let socket: WebSocket | null = null;
    let reconnectTimer: number | undefined;
    let pingTimer: number | undefined;
    let frameId: number | undefined;
    let attempt = 0;
    let eventCursor = useLiveStore.getState().lastEventId;

    const flush = (): void => {
      frameId = undefined;
      if (batchRef.current.length === 0) return;
      const batch = batchRef.current;
      batchRef.current = [];
      acceptBatch(batch);
    };

    const queueMessage = (message: unknown): void => {
      batchRef.current.push(message);
      if (frameId === undefined) frameId = requestAnimationFrame(flush);
    };

    const connect = (): void => {
      if (!active) return;
      const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
      const url = new URL(`${protocol}//${window.location.host}/ws`);
      if (token) url.searchParams.set("token", token);
      socket = new WebSocket(url);

      socket.onopen = () => {
        attempt = 0;
        setConnected(true);
        if (pingTimer !== undefined) window.clearInterval(pingTimer);
        pingTimer = window.setInterval(() => {
          if (socket?.readyState === WebSocket.OPEN) socket.send('{"op":"ping"}');
        }, 25_000);
      };

      socket.onmessage = (event: MessageEvent<string>) => {
        let message: unknown;
        try {
          message = JSON.parse(event.data) as unknown;
        } catch {
          return;
        }
        if (isMessageOfType(message, "hello")) {
          socket?.send(
            JSON.stringify({
              op: "subscribe",
              topics: TOPICS,
              ...(eventCursor ? { last_event_id: eventCursor } : {}),
            }),
          );
          return;
        }
        if (isMessageOfType(message, "gap")) {
          void queryClient.invalidateQueries();
          return;
        }
        const eventWithId = eventIdSchema.safeParse(message);
        if (eventWithId.success) eventCursor = eventWithId.data.id;
        if (isMessageOfType(message, "event")) queueMessage(message);
      };

      socket.onclose = () => {
        setConnected(false);
        if (pingTimer !== undefined) window.clearInterval(pingTimer);
        if (!active) return;
        const delay = Math.min(30_000, 1_000 * 2 ** attempt);
        attempt += 1;
        reconnectTimer = window.setTimeout(connect, delay);
      };

      socket.onerror = () => socket?.close();
    };

    connect();
    return () => {
      active = false;
      setConnected(false);
      if (reconnectTimer !== undefined) window.clearTimeout(reconnectTimer);
      if (pingTimer !== undefined) window.clearInterval(pingTimer);
      if (frameId !== undefined) cancelAnimationFrame(frameId);
      socket?.close();
    };
  }, [acceptBatch, enabled, queryClient, setConnected, token]);
}

function isMessageOfType(value: unknown, type: string): boolean {
  return (
    typeof value === "object" &&
    value !== null &&
    "type" in value &&
    value.type === type
  );
}

const eventIdSchema = z.object({
  type: z.literal("event"),
  id: z.string(),
});
