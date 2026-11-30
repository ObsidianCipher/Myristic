import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

const proxyPrefixes = [
  "/health",
  "/camera",
  "/vision",
  "/light",
  "/zones",
  "/violations",
  "/enrichment",
  "/announce",
  "/cloud",
  "/events",
  "/time",
  "/ws",
];

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const target = env.BACKEND_URL || "http://127.0.0.1:8000";
  const proxy = Object.fromEntries(
    proxyPrefixes.map((prefix) => [
      prefix,
      { target, changeOrigin: true, ws: prefix === "/ws" },
    ]),
  );

  return {
    plugins: [react()],
    server: { proxy },
    test: {
      environment: "jsdom",
      setupFiles: ["./src/test/setup.ts"],
      include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
      testTimeout: 20_000,
    },
  };
});
