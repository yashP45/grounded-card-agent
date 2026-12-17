/** @type {import('next').NextConfig} */
// NEXT_BASE_PATH serves the UI under a path, e.g. /card-agent behind nginx on a shared host.
const basePath = process.env.NEXT_BASE_PATH || "";
const nextConfig = { reactStrictMode: true, ...(basePath ? { basePath } : {}) };
export default nextConfig;
