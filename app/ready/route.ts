import { backendBaseUrl } from "../runtime-config";
export const runtime = "nodejs";
export async function GET() {
  const base = backendBaseUrl();
  if (!base) return Response.json({ status: "not_ready" }, { status: 503 });
  try {
    const backend = await fetch(`${base}/ready`, { cache: "no-store", signal: AbortSignal.timeout(5_000) });
    const data = await backend.json().catch(() => ({ detail: "Backend readiness check failed" }));
    return Response.json(data, { status: backend.status });
  } catch { return Response.json({ detail: "API service is unavailable" }, { status: 503 }); }
}
