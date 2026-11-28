import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

// In production the SPA, the core API and the assistant share one origin behind a reverse
// proxy (see nginx.conf). The dev server reproduces that with these two proxy rules.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "VITE_");
  const apiTarget = env.VITE_API_TARGET || "http://localhost:8000";
  const assistantTarget = env.VITE_ASSISTANT_TARGET || "http://localhost:8100";
  const proxy = {
    "/api": { target: apiTarget, changeOrigin: false },
    "/assistant": { target: assistantTarget, changeOrigin: false },
  };
  return {
    plugins: [react()],
    // "spa" (the default) makes dev and preview fall back to index.html for unknown paths.
    appType: "spa",
    server: { port: 5173, proxy },
    preview: { port: 4173, proxy },
    build: { outDir: "dist", sourcemap: true },
    test: { environment: "node", include: ["src/**/*.test.ts"] },
  };
});
