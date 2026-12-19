/** @type {import('next').NextConfig} */
// NEXT_BASE_PATH serves the UI under a path, e.g. /card-agent behind nginx on a shared host.
// It is also exposed to the browser so lib/api.ts can send an expired session to the login page.
const basePath = process.env.NEXT_BASE_PATH || "";
const nextConfig = {
  reactStrictMode: true,
  env: { NEXT_PUBLIC_BASE_PATH: basePath },
  ...(basePath ? { basePath } : {}),
};
export default nextConfig;
