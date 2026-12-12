import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The API is proxied rather than called cross-origin so the recruiter's
// session cookie — httponly, samesite=lax — is a same-origin cookie in
// development exactly as it is in production.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": { target: "http://localhost:8000", changeOrigin: true } },
  },
});
