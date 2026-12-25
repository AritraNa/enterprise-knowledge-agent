import { NextRequest } from "next/server";
import { backendBaseUrl } from "../runtime-config";
export const runtime = "nodejs";
export async function GET(request: NextRequest) {
  const base = backendBaseUrl();
  if (!base) return Response.json({ status: "ok", backend: "unconfigured" });
  try {
    const backend = await fetch(`${base}/health`, { cache: "no-store", signal: AbortSignal.timeout(2_000) });
    if (!backend.ok) return Response.json({ status: "degraded" }, { status: 503 });
    return Response.json({ status: "ok" });
  } catch { return Response.json({ status: "degraded" }, { status: 503 }); }
}
