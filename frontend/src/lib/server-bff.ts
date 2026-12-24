import crypto from "crypto";
import { cookies } from "next/headers";
import { NextRequest, NextResponse } from "next/server";

export const SESSION_COOKIE_NAME = "tattva_session";
export const CSRF_COOKIE_NAME = "tattva_csrf";
export const CSRF_HEADER_NAME = "x-csrf-token";

export function getBackendBaseUrl(): string {
  return (process.env.TATTVA_API_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");
}

export function generateCsrfToken(): string {
  return crypto.randomBytes(24).toString("hex");
}

export function setAuthCookies(
  response: NextResponse,
  accessToken: string,
  csrfToken: string = generateCsrfToken()
): void {
  const isProd = process.env.NODE_ENV === "production";
  response.cookies.set(SESSION_COOKIE_NAME, accessToken, {
    httpOnly: true,
    sameSite: "lax",
    secure: isProd,
    path: "/",
    maxAge: 60 * 60 * 12,
  });
  response.cookies.set(CSRF_COOKIE_NAME, csrfToken, {
    httpOnly: false,
    sameSite: "lax",
    secure: isProd,
    path: "/",
    maxAge: 60 * 60 * 12,
  });
}

export function clearAuthCookies(response: NextResponse): void {
  response.cookies.delete(SESSION_COOKIE_NAME);
  response.cookies.delete(CSRF_COOKIE_NAME);
}

export function constantTimeTokenEqual(a: string, b: string): boolean {
  const hashA = crypto.createHash("sha256").update(a, "utf8").digest();
  const hashB = crypto.createHash("sha256").update(b, "utf8").digest();
  return crypto.timingSafeEqual(hashA, hashB);
}

export function normalizeBffPathSegments(segments: string[]): string | null {
  if (!Array.isArray(segments) || segments.length === 0) {
    return null;
  }
  const safeSegments: string[] = [];
  for (const rawSeg of segments) {
    if (!rawSeg || typeof rawSeg !== "string") {
      return null;
    }
    let decoded: string;
    try {
      decoded = decodeURIComponent(rawSeg);
    } catch {
      return null;
    }
    // Reject double-encoding or hidden separators/traversal/query/fragment markers
    if (
      /%/i.test(decoded) ||
      decoded === "." ||
      decoded === ".." ||
      decoded.includes("..") ||
      decoded.includes("/") ||
      decoded.includes("\\") ||
      decoded.includes("?") ||
      decoded.includes("#") ||
      decoded.includes("\0")
    ) {
      return null;
    }
    safeSegments.push(encodeURIComponent(decoded));
  }
  return safeSegments.join("/");
}

export async function verifyCsrf(request: NextRequest): Promise<NextResponse | null> {
  const method = request.method.toUpperCase();
  if (method === "GET" || method === "HEAD" || method === "OPTIONS") {
    return null;
  }

  const cookieStore = await cookies();
  const csrfCookie = cookieStore.get(CSRF_COOKIE_NAME)?.value;
  const csrfHeader = request.headers.get(CSRF_HEADER_NAME);

  if (!csrfCookie || !csrfHeader || !constantTimeTokenEqual(csrfCookie, csrfHeader)) {
    return NextResponse.json(
      { error: "csrf_error", detail: "Missing or invalid CSRF token." },
      { status: 403 }
    );
  }
  return null;
}

export async function getSessionTokenFromCookies(): Promise<string | null> {
  const cookieStore = await cookies();
  return cookieStore.get(SESSION_COOKIE_NAME)?.value || null;
}

export function makeRequestId(): string {
  return `web-${crypto.randomUUID().slice(0, 12)}`;
}
