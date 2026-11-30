import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it, vi } from "vitest";
import App from "./App";
import { cloudKeysSeen } from "./test/server";

class StubWebSocket {
  static OPEN = 1;
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;

  constructor() {
    queueMicrotask(() => {
      this.readyState = StubWebSocket.OPEN;
      this.onopen?.();
      this.onmessage?.({ data: JSON.stringify({ type: "hello" }) });
    });
  }

  send(): void {}

  close(): void {
    this.readyState = 3;
    this.onclose?.();
  }
}

describe("screen accessibility", () => {
  it("passes axe checks for every dashboard screen", async () => {
    vi.stubGlobal("WebSocket", StubWebSocket);
    vi.stubGlobal("ResizeObserver", class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    });
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, refetchInterval: false } },
    });
    render(
      <QueryClientProvider client={client}>
        <App />
      </QueryClientProvider>,
    );

    await screen.findByRole("heading", { name: "Live monitor" });
    await audit(document.body);

    fireEvent.click(screen.getByRole("button", { name: /Violations/ }));
    await screen.findByRole("heading", { name: "Violations" });
    await audit(document.body);

    fireEvent.click(screen.getByRole("button", { name: /System health/ }));
    await screen.findByRole("heading", { name: "System health" });
    await audit(document.body);

    fireEvent.click(screen.getByRole("button", { name: /^04 Voice/ }));
    await screen.findByRole("heading", { name: "Voice announcements" });
    await audit(document.body);
    expect(screen.getByText("கவனம்")).toHaveAttribute("lang", "ta");
    expect(screen.getByText("ध्यान दें")).toHaveAttribute("lang", "hi");

    fireEvent.click(screen.getByRole("button", { name: /^05 Zones/ }));
    await screen.findByRole("heading", { name: "Zones" });
    await audit(document.body);
    fireEvent.click(screen.getByRole("button", { name: "EDIT ZONES" }));
    await screen.findByText(/SAVE REVIEW \/ DIFF/);
    await audit(document.body);

    fireEvent.click(screen.getByRole("button", { name: /^06 Cloud/ }));
    await screen.findByRole("heading", { name: "Cloud view" });
    await audit(document.body);
    fireEvent.change(screen.getByLabelText("API key"), { target: { value: "private-test-key" } });
    fireEvent.click(screen.getByRole("button", { name: "LOAD CLOUD DATA" }));
    await waitFor(() => expect(cloudKeysSeen).toContain("private-test-key"));
    expect(localStorage.length).toBe(0);
    await audit(document.body);

    fireEvent.click(screen.getByRole("button", { name: /^07 Simulation/ }));
    await screen.findByRole("heading", { name: "Simulation tools" });
    await audit(document.body);

    client.clear();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });
});

async function audit(element: HTMLElement): Promise<void> {
  const results = await axe.run(element, {
    runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"] },
  });
  await waitFor(() => expect(results.violations).toEqual([]));
}
