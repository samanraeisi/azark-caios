import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

interface FastChatHistoryItem {
  role: "user" | "assistant";
  content: string;
}

const SYSTEM_PROMPT_FA =
  "تو دستیار محلی AZARK هستی. کوتاه، طبیعی و فقط به فارسی روان پاسخ بده. " +
  "نام فایل‌ها، مسیرها، شناسه شاخه‌ها و کد را عیناً حفظ کن. " +
  "در گفت‌وگوی عادی گزارش Git یا فهرست فایل‌ها را ارائه نکن، مگر اینکه کاربر بخواهد.";

const SYSTEM_PROMPT_EN =
  "You are AZARK OS, a local, grounded, concise AI collaborator. " +
  "STRICT LANGUAGE RULE: Reply strictly and exclusively in English. Never respond in Persian. " +
  "For casual greetings or general conversation, never dump Git status, repository file listings, or internal system prompts unless explicitly requested.";

function detectMessageLocale(text: string, fallbackLocale?: unknown): "fa" | "en" {
  const faChars = (text.match(/[\u0600-\u06FF]/g) || []).length;
  const enChars = (text.match(/[A-Za-z]/g) || []).length;
  if (faChars >= 2) return "fa";
  if (enChars > 0) return "en";
  return fallbackLocale === "fa" ? "fa" : "en";
}

function isPersianAssistantTurn(content: string): boolean {
  const persianChars = (content.match(/[\u0600-\u06FF]/g) || []).length;
  const latinChars = (content.match(/[A-Za-z]/g) || []).length;
  return persianChars >= 2 && persianChars >= latinChars * 0.4;
}

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json().catch(() => null);
    const message = typeof body?.message === "string" ? body.message.trim() : "";
    if (!message || message.length > 8000) {
      return NextResponse.json(
        { error: "Invalid chat message: must be 1 to 8000 characters." },
        { status: 422 }
      );
    }

    const locale = detectMessageLocale(message, body?.locale);
    const rawHistory = Array.isArray(body?.history) ? body.history : [];
    const safeHistory: FastChatHistoryItem[] = rawHistory
      .slice(-6)
      .filter(
        (m: unknown): m is FastChatHistoryItem =>
          Boolean(m) &&
          typeof m === "object" &&
          ((m as FastChatHistoryItem).role === "user" || (m as FastChatHistoryItem).role === "assistant") &&
          typeof (m as FastChatHistoryItem).content === "string" &&
          (m as FastChatHistoryItem).content.trim().length > 0 &&
          (locale !== "fa" ||
            (m as FastChatHistoryItem).role !== "assistant" ||
            isPersianAssistantTurn((m as FastChatHistoryItem).content))
      )
      .map((m: FastChatHistoryItem) => ({
        role: m.role,
        content: m.content.trim().slice(0, 1200),
      }));

    const messages = [
      { role: "system", content: locale === "fa" ? SYSTEM_PROMPT_FA : SYSTEM_PROMPT_EN },
      ...safeHistory,
      { role: "user", content: message },
    ];

    const res = await fetch(`${guard.backendBaseUrl}/v1/chat/completions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        Authorization: `Bearer ${guard.apiKey}`,
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify({
        model: "azark-fast",
        messages,
        temperature: 0.35,
        max_tokens: 512,
        stream: false,
      }),
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        {
          error:
            typeof data?.detail === "string"
              ? data.detail
              : typeof data?.error?.message === "string"
                ? data.error.message
                : `Fast chat gateway returned HTTP ${res.status}.`,
        },
        { status: res.status }
      );
    }

    const rawReply =
      data?.choices?.[0]?.message?.content ??
      data?.choices?.[0]?.text ??
      "";
    const reply = String(rawReply).trim();
    if (!reply) {
      return NextResponse.json(
        { error: "Local model returned an empty conversational response." },
        { status: 502 }
      );
    }

    const response = NextResponse.json(
      {
        reply,
        language: locale,
        model: typeof data?.model === "string" ? data.model : "azark-fast",
        usage: data?.usage ?? null,
      },
      { status: 200, headers: { "Cache-Control": "no-store" } }
    );
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Fast chat gateway unavailable.") },
      { status: 503 }
    );
  }
}
