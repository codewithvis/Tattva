import { NextRequest, NextResponse } from "next/server";
import {
  clearAuthCookies,
  getBackendBaseUrl,
  getSessionTokenFromCookies,
  makeRequestId,
  setAuthCookies,
  verifyCsrf,
} from "@/lib/server-bff";

export async function POST(request: NextRequest) {
  const csrfErr = await verifyCsrf(request);
  if (csrfErr) return csrfErr;

  const token = await getSessionTokenFromCookies();
  if (!token) {
    return NextResponse.json({ error: "unauthorized", detail: "Not authenticated." }, { status: 401 });
  }

  try {
    const res = await fetch(`${getBackendBaseUrl()}/api/v1/auth/refresh`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "X-Request-ID": makeRequestId(),
      },
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({ detail: "Session refresh failed" }));
    if (!res.ok) {
      const errResp = NextResponse.json(data, { status: res.status });
      if (res.status === 401) clearAuthCookies(errResp);
      return errResp;
    }

    const response = NextResponse.json({
      user: data.user,
      expires_in_hours: data.expires_in_hours,
    });
    setAuthCookies(response, data.access_token);
    return response;
  } catch {
    return NextResponse.json(
      { error: "backend_unavailable", detail: "Unable to reach TATTVA backend." },
      { status: 502 }
    );
  }
}
