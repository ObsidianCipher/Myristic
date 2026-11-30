import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "../../test/server";
import { AnnouncementTestPanel } from "./AnnouncementTestPanel";

describe("AnnouncementTestPanel", () => {
  it("shows the backend detail for an unsupported-language 422 response", async () => {
    server.use(http.post("*/announce/test", () => HttpResponse.json(
      { detail: "Unsupported announcement language" },
      { status: 422 },
    )));
    const client = new QueryClient({
      defaultOptions: { mutations: { retry: false } },
    });

    render(
      <QueryClientProvider client={client}>
        <AnnouncementTestPanel />
      </QueryClientProvider>,
    );

    fireEvent.change(screen.getByLabelText("ANNOUNCEMENT TEXT"), {
      target: { value: "Test warning" },
    });
    fireEvent.click(screen.getByRole("button", { name: "QUEUE TEST" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "/announce/test · Unsupported announcement language",
    );
    client.clear();
  });
});
