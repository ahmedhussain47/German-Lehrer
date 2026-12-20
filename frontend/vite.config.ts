import { resolve } from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Static build for GitHub Pages (relative base: works under /<repo>/). The API's public
// URL comes from VITE_API_BASE_URL at build time; in dev, /api is proxied to 127.0.0.1.
export default defineConfig({
  base: "./",
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    proxy: {
      "/api": "http://127.0.0.1:8000",
    },
    fs: { allow: [resolve(__dirname), resolve(__dirname, "../tests/fixtures")] },
  },
  build: {
    outDir: resolve(__dirname, "dist"),
    emptyOutDir: true,
    sourcemap: false,
  },
  test: {
    environment: "jsdom",
    environmentOptions: {
      jsdom: { url: "http://localhost/" },
    },
    setupFiles: ["./src/test-setup.ts"],
    clearMocks: true,
  },
});
