import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Built into ../public, which the Worker serves as static assets (only /api/* runs Python).
// In dev, /api goes to the deployed Worker unless AGENT_API is set.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: { outDir: "../public", emptyOutDir: true },
  server: {
    proxy: {
      "/api": {
        target: process.env.AGENT_API ?? "https://weather-risk-agent.royboker15.workers.dev",
        changeOrigin: true,
      },
    },
  },
});
