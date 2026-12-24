import { NextRequest, NextResponse } from "next/server";
import {
  clearAuthCookies,
  getBackendBaseUrl,
  getSessionTokenFromCookies,
  makeRequestId,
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
    const body = await request.json();
    const res = await fetch(`${getBackendBaseUrl()}/api/v1/auth/change-password`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
        "X-Request-ID": makeRequestId(),
      },
      body: JSON.stringify(body),
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({ detail: "Password change failed" }));
    const response = NextResponse.json(data, { status: res.status });
    if (res.ok) {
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
