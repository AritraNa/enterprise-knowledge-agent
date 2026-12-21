import type { NextConfig } from "next";

const config: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  // The compatibility UI boots its page scripts through DOM effects; avoid
  // React's development-only effect replay running those scripts twice.
  reactStrictMode: false,
  compress: false,
  async redirects() {
    return [
      {
        source: "/ui/policies-search.html",
        destination: "/ui/policies-ask.html",
        permanent: true,
      },
    ];
  },
};

export default config;
