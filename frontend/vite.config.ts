import {defineConfig} from "vite";
import react from "@vitejs/plugin-react";
import packageJson from "./package.json";

export default defineConfig({
  plugins: [react()],
  define: {"__APP_VERSION__": JSON.stringify(packageJson.version)},
  server: {proxy: {"/api": "http://127.0.0.1:8000"}},
  // il visualizzatore 3D (three.js) è un pezzo a parte, caricato solo sul computer
  build: {chunkSizeWarningLimit: 700},
});
