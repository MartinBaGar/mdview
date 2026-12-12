import { defineConfig } from "vite";
import path from "node:path";

export default defineConfig({
  base: "./",
  build: {
    outDir: path.resolve(__dirname, "../src/mdview/static"),
    emptyOutDir: true,
    target: "es2022",
    sourcemap: false,
  },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8765",
      "/ws": {
        target: "ws://127.0.0.1:8765",
        ws: true,
      },
    },
  },
});
