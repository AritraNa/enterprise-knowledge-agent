import type { NextRequest } from "next/server";
import {
    backendBaseUrl,
    frontendOrigin,
    localDemoMode,
} from "../runtime-config";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const hopByHop = new Set([
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
]);

function backendUrl(request: NextRequest, upstreamPath: string): string {
    const base = backendBaseUrl();
    if (!base) throw new Error("BACKEND_PORT is not configured");
    const url = new URL(`${base}/${upstreamPath.replace(/^\/+/, "")}`);
    url.search = request.nextUrl.search;
    return url.toString();
}

export async function proxyPath(
    request: NextRequest,
    upstreamPath: string,
): Promise<Response> {
    let target: string;
    try {
        target = backendUrl(request, upstreamPath);
    } catch {
        return Response.json(
            { detail: "API service is not configured" },
            { status: 503 },
        );
    }

    if (
        !localDemoMode() &&
        !["GET", "HEAD", "OPTIONS"].includes(request.method)
    ) {
        const origin = request.headers.get("origin");
        let wrongOrigin = false;
        const allowedOrigins = new Set([request.nextUrl.origin]);
        const configuredOrigin = frontendOrigin();
        if (configuredOrigin) allowedOrigins.add(configuredOrigin);
        try {
            wrongOrigin = !!origin && !allowedOrigins.has(new URL(origin).origin);
        } catch {
            wrongOrigin = true;
        }
        if (
            request.headers.get("sec-fetch-site") === "cross-site" ||
            wrongOrigin
        ) {
            return Response.json(
                { detail: "Cross-origin writes are not allowed" },
                { status: 403 },
            );
        }
    }

    const headers = new Headers();
    request.headers.forEach((value, key) => {
        if (
            !hopByHop.has(key.toLowerCase()) &&
            key.toLowerCase() !== "accept-encoding"
        )
            headers.set(key, value);
    });
    // FastAPI sits on a private Docker origin. Validate the browser origin here,
    // then present the internal origin to its CSRF middleware.
    if (headers.has("origin")) headers.set("origin", new URL(target).origin);
    const init: RequestInit & { duplex?: "half" } = {
        method: request.method,
        headers,
        cache: "no-store",
        redirect: "manual",
        signal: request.signal,
    };
    if (request.method !== "GET" && request.method !== "HEAD") {
        init.body = request.body;
        init.duplex = "half";
    }

    let upstream: Response;
    try {
        upstream = await fetch(target, init);
    } catch {
        return Response.json(
            { detail: "API service is unavailable" },
            { status: 503 },
        );
    }

    const responseHeaders = new Headers();
    upstream.headers.forEach((value, key) => {
        if (key.toLowerCase() === "set-cookie") return;
        if (
            !hopByHop.has(key.toLowerCase()) ||
            key.toLowerCase() === "content-length"
        )
            responseHeaders.append(key, value);
    });
    upstream.headers
        .getSetCookie?.()
        .forEach((cookie) => responseHeaders.append("set-cookie", cookie));
    responseHeaders.set("Cache-Control", "no-store, no-transform");
    responseHeaders.set("X-Accel-Buffering", "no");
    return new Response(upstream.body, {
        status: upstream.status,
        statusText: upstream.statusText,
        headers: responseHeaders,
    });
}

export async function proxy(
    request: NextRequest,
    suffix: string,
): Promise<Response> {
    return proxyPath(request, `v1/${suffix.replace(/^\/+/, "")}`);
}
