import { NextRequest, NextResponse } from "next/server";
import {
  clearAuthCookies,
  getBackendBaseUrl,
  getSessionTokenFromCookies,
  makeRequestId,
  normalizeBffPathSegments,
  verifyCsrf,
} from "@/lib/server-bff";

async function handleProxy(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  const csrfErr = await verifyCsrf(request);
  if (csrfErr) return csrfErr;

  const { path } = await context.params;
  const joinedPath = normalizeBffPathSegments(path);
  // Allow only normalized /api/v1/* endpoints (no traversal, encoded slashes, or origin injection)
  if (!joinedPath) {
    return NextResponse.json({ error: "bad_request", detail: "Invalid API path." }, { status: 400 });
  }

  const isPublicHealth = joinedPath === "health" || joinedPath === "ready";
  const token = await getSessionTokenFromCookies();
  if (!isPublicHealth && !token) {
    return NextResponse.json({ error: "unauthorized", detail: "Not authenticated." }, { status: 401 });
  }

  const backendBase = getBackendBaseUrl();
  const targetUrl = new URL(`${backendBase}/api/v1/${joinedPath}`);
  if (targetUrl.origin !== new URL(backendBase).origin) {
    return NextResponse.json({ error: "bad_request", detail: "Invalid upstream target." }, { status: 400 });
  }
  request.nextUrl.searchParams.forEach((value, key) => {
    targetUrl.searchParams.append(key, value);
  });

  const headers = new Headers();
  headers.set("X-Request-ID", request.headers.get("X-Request-ID") || makeRequestId());
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const contentType = request.headers.get("content-type");
  let body: BodyInit | undefined;
  const method = request.method.toUpperCase();
  if (method !== "GET" && method !== "HEAD") {
    if (contentType && contentType.includes("multipart/form-data")) {
      body = await request.formData();
    } else {
      if (contentType) headers.set("Content-Type", contentType);
      const raw = await request.text();
      if (raw) body = raw;
    }
  }

  try {
    const backendRes = await fetch(targetUrl.toString(), {
      method,
      headers,
      body,
      cache: "no-store",
    });

    const resData = await backendRes.json().catch(() => ({
      error: "invalid_response",
      detail: "Backend returned a non-JSON response.",
    }));
    const response = NextResponse.json(resData, { status: backendRes.status });
    const reqId = backendRes.headers.get("X-Request-ID");
    if (reqId) response.headers.set("X-Request-ID", reqId);
    if (backendRes.status === 401 && !isPublicHealth) {
      clearAuthCookies(response);
    }
    return response;
  } catch {
    return NextResponse.json(
      { error: "backend_unavailable", detail: "Unable to reach TATTVA backend." },
      { status: 502 }
    );
  }
}

export const GET = handleProxy;
export const POST = handleProxy;
export const PUT = handleProxy;
export const PATCH = handleProxy;
export const DELETE = handleProxy;
