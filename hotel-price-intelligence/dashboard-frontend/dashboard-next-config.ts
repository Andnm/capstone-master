import type { NextConfig } from "next";
import { resolve } from "node:path";

const sharedEndpoints = ["health", "config", "hotels", "model-info"];

/** Hai ứng dụng gọi API dashboard qua cùng origin của từng ứng dụng. */
export function createDashboardConfig(appDirectory: string, roleEndpoint: "hotelier" | "forecast"): NextConfig {
  const origin = process.env.DASHBOARD_API_ORIGIN ?? "http://127.0.0.1:8100";
  const parsed = new URL(origin);
  if (!["127.0.0.1", "localhost"].includes(parsed.hostname) || parsed.port === "8000" || parsed.pathname !== "/") {
    throw new Error(`DASHBOARD_API_ORIGIN không hợp lệ (chỉ loopback, không cổng 8000, không path): ${origin}`);
  }

  return {
    allowedDevOrigins: ["127.0.0.1"],
    turbopack: { root: resolve(appDirectory, "..") },
    async rewrites() {
      return [...sharedEndpoints, roleEndpoint, "preview/info", `preview/${roleEndpoint}`].map((endpoint) => ({
        source: `/api/dashboard/${endpoint}`,
        destination: `${parsed.origin}/api/dashboard/v1/${endpoint}`,
      }));
    },
  };
}
