import { NextRequest, NextResponse } from "next/server";
import { getBackendBaseUrl, makeRequestId } from "@/lib/server-bff";

export async function POST(request: NextRequest) {
  try {
    const body = await request.json();
    const res = await fetch(`${getBackendBaseUrl()}/api/v1/auth/register`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Request-ID": makeRequestId(),
      },
      body: JSON.stringify(body),
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({ detail: "Invalid backend response" }));
    return NextResponse.json(data, { status: res.status });
  } catch {
    return NextResponse.json(
      { error: "backend_unavailable", detail: "Unable to reach TATTVA backend." },
      { status: 502 }
    );
  }
}
