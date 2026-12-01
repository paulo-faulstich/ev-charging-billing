import type { NextConfig } from "next";

if (process.env.AUTH_MODE === "fixture" && process.env.NODE_ENV === "production") {
  throw new Error("Fixture authentication is disabled in production.");
}

const nextConfig: NextConfig = {
  experimental: {
    // The closing brief waits on a language model, up to two attempts of two
    // minutes each. The proxy's default of 30 seconds cut the answer off while
    // the API went on to finish and store it, so the page kept an older brief.
    proxyTimeout: 300_000,
  },
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${process.env.API_PROXY_TARGET ?? "http://127.0.0.1:8407"}/:path*`,
      },
    ];
  },
};

export default nextConfig;
