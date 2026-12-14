import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json();
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/voice/speak`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify(body),
      cache: "no-store",
    });

    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      return NextResponse.json({ error: data?.detail || "Speech synthesis failed." }, { status: res.status });
    }

    const audioBuffer = await res.arrayBuffer();
    const audioResp = new NextResponse(audioBuffer, {
      status: 200,
      headers: {
        "Content-Type": res.headers.get("content-type") || "audio/wav",
        "Cache-Control": "no-store",
        "X-AZARK-Voice-Model": res.headers.get("x-azark-voice-model") || "",
        "X-AZARK-Voice-Lang": res.headers.get("x-azark-voice-lang") || "",
        "X-AZARK-Voice-Provider": res.headers.get("x-azark-voice-provider") || "speaches",
        "X-AZARK-Voice-Fallback": res.headers.get("x-azark-voice-fallback") || "",
      },
    });
    return attachSessionCookie(audioResp, guard.sessionToken);
  } catch (err) {
    return NextResponse.json({ error: sanitizeErrorMessage(err, "Voice TTS gateway unavailable.") }, { status: 503 });
  }
}
