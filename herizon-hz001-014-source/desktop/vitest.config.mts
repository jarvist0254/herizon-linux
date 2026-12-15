import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig({
  plugins: [react()],
  test: {
    include: ["tests/main/**/*.test.ts", "tests/renderer/**/*.test.tsx"],
    environment: "jsdom",
    globals: true,
    setupFiles: [path.resolve(here, "tests/setup.ts")],
    restoreMocks: true,
    clearMocks: true
  }
});
