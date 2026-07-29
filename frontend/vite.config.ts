import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/ws": { target: "ws://127.0.0.1:8000", ws: true },
      // Backend mounts user-supplied photogrammetry assets (Polycam GLB +
      // its .bin/textures) at /model/. Without this proxy line, the dev
      // server's catch-all returned index.html and GLTFLoader silently
      // failed to parse it as glTF.
      "/model": "http://127.0.0.1:8000",
      // Clip frames live under /clips/<id>/frame_NNNN.jpg as static files
      // — without this proxy the dev server returned index.html and the
      // ClipPlayer showed only black.
      "/clips": "http://127.0.0.1:8000",
    },
  },
  build: {
    target: "esnext",
    // Source maps are ~8 MB and are only useful when debugging a built
    // bundle. Turn them on explicitly (`SOURCEMAP=1 npm run build`) rather
    // than shipping them with every build.
    sourcemap: process.env.SOURCEMAP === "1",
    rollupOptions: {
      output: {
        // Split the heavy, route-specific libraries out of the main bundle.
        // three + maplibre together are most of the payload, and neither is
        // needed to render the dashboard — the page a user opens first.
        manualChunks: {
          three: ["three", "@react-three/fiber", "@react-three/drei", "three-mesh-bvh"],
          maplibre: ["maplibre-gl"],
          motion: ["motion", "motion/react"],
        },
      },
    },
    chunkSizeWarningLimit: 900,
  },
});
