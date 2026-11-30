import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "../../test/server";
import { Zones } from "./Zones";

describe("Zones screen", () => {
  it("shows an explicit empty state when the backend has no camera scenes", async () => {
    server.use(http.get("*/zones", () => HttpResponse.json({ scenes: [] })));
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, refetchInterval: false } },
    });

    render(
      <QueryClientProvider client={client}>
        <Zones />
      </QueryClientProvider>,
    );

    expect(await screen.findByText("NO ZONE SCENES CONFIGURED")).toBeInTheDocument();
    expect(screen.getByText("GET /zones returned no camera scenes.")).toBeInTheDocument();
    expect(screen.queryByAltText("Intersection scene with configured zones")).not.toBeInTheDocument();
    client.clear();
  });
});
