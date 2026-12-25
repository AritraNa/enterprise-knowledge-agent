import type { NextRequest } from "next/server";
import { proxyPath } from "../v1/proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export function GET(request: NextRequest) {
  return proxyPath(request, "openapi.json");
}
