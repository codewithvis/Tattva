import { NextRequest, NextResponse } from "next/server";
import { getBackendBaseUrl, makeRequestId, setAuthCookies } from "@/lib/server-bff";

export async function POST(request: NextRequest) {
  try {
    const body = await request.json();
    const res = await fetch(`${getBackendBaseUrl()}/api/v1/auth/login`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Request-ID": makeRequestId(),
      },
      body: JSON.stringify(body),
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({ detail: "Invalid backend response" }));
    if (!res.ok) {
      return NextResponse.json(data, { status: res.status });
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
