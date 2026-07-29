import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    // jsdom's CSS engine cannot resolve our custom-property font sizes and
    // throws inside getComputedStyle; styles are not what these tests assert on.
    css: false,
    include: ["src/**/*.{test,spec}.{ts,tsx}"],
  },
});
