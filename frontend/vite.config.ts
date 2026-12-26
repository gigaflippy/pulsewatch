// Vite builds the dashboard into the Python package (src/pulsewatch/web/), so
// pulsewatch-dashboard serves it and the wheel ships it. `npm run dev` serves the page
// with hot reload and proxies the data to a dashboard backend on :8090 (compose or
// `make k8s-forward`).
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const backend = "http://127.0.0.1:8090";

export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../src/pulsewatch/web",
    emptyOutDir: true,
  },
  server: {
    // The logo files live in ../docs/brand, the one copy of the brand assets.
    fs: { allow: [".", "../docs/brand"] },
    proxy: { "/api": backend, "/favicon.svg": backend },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
    // Process CSS, so palette.test.ts can read styles.css (?raw) and check its colours.
    css: true,
  },
});
