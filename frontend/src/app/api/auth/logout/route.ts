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
  if (token) {
    await fetch(`${getBackendBaseUrl()}/api/v1/auth/logout`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "X-Request-ID": makeRequestId(),
      },
      cache: "no-store",
    }).catch(() => null);
  }

  const response = NextResponse.json({ logged_out: true });
  clearAuthCookies(response);
  return response;
}
