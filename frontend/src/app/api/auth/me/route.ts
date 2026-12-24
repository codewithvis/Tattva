import { NextResponse } from "next/server";
import {
  clearAuthCookies,
  CSRF_COOKIE_NAME,
  generateCsrfToken,
  getBackendBaseUrl,
  getSessionTokenFromCookies,
  makeRequestId,
} from "@/lib/server-bff";
import { cookies } from "next/headers";

export async function GET() {
  const token = await getSessionTokenFromCookies();
  if (!token) {
    return NextResponse.json({ error: "unauthorized", detail: "Not authenticated." }, { status: 401 });
  }

  try {
    const res = await fetch(`${getBackendBaseUrl()}/api/v1/auth/me`, {
      method: "GET",
      headers: {
        Authorization: `Bearer ${token}`,
        "X-Request-ID": makeRequestId(),
      },
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({ detail: "Session validation failed" }));
    if (!res.ok) {
      const errResp = NextResponse.json(data, { status: res.status });
      if (res.status === 401) clearAuthCookies(errResp);
      return errResp;
    }

    const response = NextResponse.json(data);
    const cookieStore = await cookies();
    if (!cookieStore.get(CSRF_COOKIE_NAME)?.value) {
      response.cookies.set(CSRF_COOKIE_NAME, generateCsrfToken(), {
        httpOnly: false,
        sameSite: "lax",
        secure: process.env.NODE_ENV === "production",
        path: "/",
        maxAge: 60 * 60 * 12,
      });
    }
    return response;
  } catch {
    return NextResponse.json(
      { error: "backend_unavailable", detail: "Unable to reach TATTVA backend." },
      { status: 502 }
    );
  }
}
