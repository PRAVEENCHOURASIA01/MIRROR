import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// `npm run dev` proxies /api to the dashboard API (`make dashboard-api`, port 8000).
export default defineConfig({
  plugins: [react()],
  // three.js (~250 kB gzipped) is a lazy chunk, loaded only when a 3D view opens.
  build: { chunkSizeWarningLimit: 1100 },
  server: { proxy: { "/api": "http://127.0.0.1:8000" } },
  test: { environment: "node" },
});
