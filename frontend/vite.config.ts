import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { resolveApiTarget } from "./vite.proxy.ts";

// Node-side only. AGENTTRACE_API_URL is read here, never bundled: it has no VITE_ prefix and
// `envDir: false` below stops Vite from loading any .env file at all.
const target = resolveApiTarget(process.env.AGENTTRACE_API_URL);

// The browser only ever calls same-origin `/api/...`; the dev server forwards it to the local
// API with the prefix removed. So the API needs no CORS, and none is enabled.
const proxy = {
  "/api": {
    target,
    rewrite: (path: string) => path.replace(/^\/api/, ""),
  },
};

const headers = {
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "X-Frame-Options": "DENY",
};

export default defineConfig({
  plugins: [react(), tailwindcss()],
  envDir: false,
  server: { host: "127.0.0.1", port: 5173, strictPort: true, proxy, headers },
  preview: { host: "127.0.0.1", port: 4173, strictPort: true, proxy, headers },
  build: { sourcemap: false },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}", "tests/**/*.test.ts"],
    clearMocks: true,
    restoreMocks: true,
  },
});
