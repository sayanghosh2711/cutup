/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // No ESLint config ships with this project; type safety is enforced by `npm run typecheck`.
  eslint: { ignoreDuringBuilds: true },
};

export default nextConfig;
