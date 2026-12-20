"use client";

import { FormEvent, ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import {
  Check,
  CheckCircle2,
  Circle,
  Copy,
  Eye,
  EyeOff,
  Globe,
  LockKeyhole,
  ShieldPlus,
  Sparkles,
} from "lucide-react";
import {
  peekPendingPrompt,
  sessionExpiredNotice,
  subscribeSessionExpired,
} from "@/lib/bff/authExpired";

type GateState = "checking" | "setup" | "locked" | "unavailable" | "authenticated";
type GateLocale = "fa" | "en";

interface SessionResponse {
  authenticated?: boolean;
  setupRequired?: boolean;
  error?: string;
}

interface OwnerLoginGateProps {
  children: (onLogout: () => Promise<void>) => ReactNode;
}

const csrfHeaders = { "x-azark-requested-with": "AzarkStudioBFF" };
const BANNED_SECRET_WORDS =
  /(replace|placeholder|change.?me|example|sample|dev(?:elopment)?|test|password)/i;

function generateStrongPassphrase(): string {
  const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$-_";
  const bytes = new Uint8Array(24);
  window.crypto.getRandomValues(bytes);
  const chars = Array.from(bytes, (b) => alphabet[b % alphabet.length]);
  return `Azrk-${chars.slice(0, 6).join("")}-${chars.slice(6, 12).join("")}-${chars.slice(12, 18).join("")}`;
}

export default function OwnerLoginGate({ children }: OwnerLoginGateProps) {
  const [gateState, setGateState] = useState<GateState>("checking");
  const [locale, setLocale] = useState<GateLocale>("fa");
  const [principalId, setPrincipalId] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [confirmPassphrase, setConfirmPassphrase] = useState("");
  const [showPassphrase, setShowPassphrase] = useState(false);
  const [copiedGenerated, setCopiedGenerated] = useState(false);
  const [errorMessage, setErrorMessage] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [sessionExpired, setSessionExpired] = useState(false);
  const [hasPreservedPrompt, setHasPreservedPrompt] = useState(false);

  const isFa = locale === "fa";

  useEffect(() => {
    const timer = window.setTimeout(() => {
      try {
        const saved = window.localStorage.getItem("azark_ui_locale");
        if (saved === "en" || saved === "fa") {
          setLocale(saved);
          document.documentElement.lang = saved;
          document.documentElement.dir = saved === "fa" ? "rtl" : "ltr";
        }
      } catch {
        return;
      }
    }, 0);
    return () => window.clearTimeout(timer);
  }, []);

  const toggleLocale = () => {
    setLocale((prev) => {
      const next: GateLocale = prev === "fa" ? "en" : "fa";
      document.documentElement.lang = next;
      document.documentElement.dir = next === "fa" ? "rtl" : "ltr";
      try {
        window.localStorage.setItem("azark_ui_locale", next);
      } catch {
        // Ignore
      }
      return next;
    });
  };

  const checkSession = useCallback(async () => {
    try {
      const response = await fetch("/api/auth/session", {
        cache: "no-store",
        credentials: "same-origin",
      });
      const data = (await response.json().catch(() => ({}))) as SessionResponse;
      if (response.ok && data.authenticated) {
        setGateState("authenticated");
        setSessionExpired(false);
        setHasPreservedPrompt(false);
        setErrorMessage("");
        return;
      }
      if (response.status === 503 && data.setupRequired) {
        setGateState("setup");
        setErrorMessage("");
        return;
      }
      if (response.status === 503) {
        setGateState("unavailable");
        setErrorMessage(data.error || "");
        return;
      }
      setGateState("locked");
      setErrorMessage("");
    } catch {
      setGateState("unavailable");
      setErrorMessage("The local authentication service is unavailable.");
    }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => void checkSession(), 0);
    return () => window.clearTimeout(timer);
  }, [checkSession]);

  // Mid-session owner expiry: any protected BFF 401 (centralized in
  // bffFetch) transitions straight back to the locked gate with a calm
  // notice. This never bypasses the BFF cookie check — unlocking still
  // requires a successful POST /api/auth/login.
  useEffect(
    () =>
      subscribeSessionExpired(() => {
        setSessionExpired(true);
        setHasPreservedPrompt(peekPendingPrompt() !== null);
        setPassphrase("");
        setConfirmPassphrase("");
        setShowPassphrase(false);
        setErrorMessage("");
        setGateState("locked");
      }),
    []
  );

  const policyChecks = useMemo(() => {
    const minLen = passphrase.length >= 16;
    const distinct = new Set(passphrase).size >= 10;
    const noBanned = passphrase.length > 0 && !BANNED_SECRET_WORDS.test(passphrase);
    const matches = passphrase.length > 0 && passphrase === confirmPassphrase;
    return {
      minLen,
      distinct,
      noBanned,
      matches,
      allPassed: minLen && distinct && noBanned && matches && principalId.trim().length >= 3,
    };
  }, [passphrase, confirmPassphrase, principalId]);

  const handleGeneratePassphrase = () => {
    const generated = generateStrongPassphrase();
    setPassphrase(generated);
    setConfirmPassphrase(generated);
    setShowPassphrase(true);
    setCopiedGenerated(false);
    setErrorMessage("");
  };

  const handleCopyPassphrase = async () => {
    if (!passphrase) return;
    try {
      await navigator.clipboard.writeText(passphrase);
      setCopiedGenerated(true);
      setTimeout(() => setCopiedGenerated(false), 1800);
    } catch {
      // Clipboard may be restricted
    }
  };

  const handleSetup = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!policyChecks.allPassed) return;
    setIsSubmitting(true);
    setErrorMessage("");
    try {
      const response = await fetch("/api/auth/setup", {
        method: "POST",
        headers: { "content-type": "application/json", ...csrfHeaders },
        credentials: "same-origin",
        body: JSON.stringify({
          principalId: principalId.trim(),
          passphrase,
          confirmPassphrase,
        }),
      });
      const data = (await response.json().catch(() => ({}))) as SessionResponse;
      if (!response.ok) {
        if (response.status === 409) {
          setGateState("locked");
        }
        setErrorMessage(data.error || (isFa ? "راه‌اندازی اولیه ناموفق بود." : "Initial setup failed."));
        return;
      }
      setPassphrase("");
      setConfirmPassphrase("");
      setShowPassphrase(false);
      setSessionExpired(false);
      setHasPreservedPrompt(false);
      setGateState("authenticated");
    } catch {
      setErrorMessage(
        isFa ? "سرویس احراز هویت محلی در دسترس نیست." : "The local authentication service is unavailable."
      );
      setGateState("unavailable");
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleLogin = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setIsSubmitting(true);
    setErrorMessage("");
    try {
      const response = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "content-type": "application/json", ...csrfHeaders },
        credentials: "same-origin",
        body: JSON.stringify({ passphrase }),
      });
      const data = (await response.json().catch(() => ({}))) as SessionResponse;
      if (!response.ok) {
        setGateState(response.status === 503 ? "unavailable" : "locked");
        setErrorMessage(
          data.error || (isFa ? "عبارت عبور نامعتبر است." : "Owner login failed.")
        );
        return;
      }
      setPassphrase("");
      setShowPassphrase(false);
      setSessionExpired(false);
      setHasPreservedPrompt(false);
      setGateState("authenticated");
    } catch {
      setErrorMessage(
        isFa ? "سرویس احراز هویت محلی در دسترس نیست." : "The local authentication service is unavailable."
      );
      setGateState("unavailable");
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleLogout = useCallback(async () => {
    const response = await fetch("/api/auth/logout", {
      method: "POST",
      headers: csrfHeaders,
      credentials: "same-origin",
    });
    if (!response.ok) throw new Error("Unable to clear the owner session.");
    setPassphrase("");
    setConfirmPassphrase("");
    setSessionExpired(false);
    setHasPreservedPrompt(false);
    setGateState("locked");
    setErrorMessage("");
  }, []);

  if (gateState === "authenticated") return children(handleLogout);

  return (
    <main
      dir={isFa ? "rtl" : "ltr"}
      className="flex min-h-dvh items-center justify-center bg-canvas px-5 py-10 text-foreground"
    >
      <section className="w-full max-w-md rounded-2xl border border-border-subtle bg-surface p-7 shadow-2xl">
        <div className="mb-6 flex items-start justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-primary/35 bg-primary/10 text-primary">
              {gateState === "setup" ? (
                <ShieldPlus className="h-5 w-5" />
              ) : (
                <LockKeyhole className="h-5 w-5" />
              )}
            </div>
            <div>
              <p className="font-mono text-[10px] tracking-[0.18em] text-primary">
                {gateState === "setup"
                  ? isFa
                    ? "راه‌اندازی اولیه اپلیکیشن"
                    : "FIRST-RUN SETUP"
                  : isFa
                    ? "دسترسی امن مالک"
                    : "LOCAL OWNER ACCESS"}
              </p>
              <h1 className="mt-0.5 text-lg font-semibold">
                {gateState === "setup"
                  ? isFa
                    ? "ایجاد حساب مالک آذارک"
                    : "Initialize AZARK Owner"
                  : isFa
                    ? "ورود به آذارک"
                    : "Sign in to AZARK"}
              </h1>
            </div>
          </div>

          <button
            type="button"
            onClick={toggleLocale}
            className="inline-flex min-h-8 min-w-8 items-center justify-center gap-1 rounded-lg border border-border-subtle bg-canvas px-2.5 py-1 font-mono text-[10px] text-muted-foreground hover:border-primary/40 hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer"
          >
            <Globe className="h-3 w-3" />
            <span>{isFa ? "EN" : "فا"}</span>
          </button>
        </div>

        {gateState === "checking" ? (
          <p role="status" className="text-sm text-muted-foreground">
            {isFa ? "در حال بررسی نشست محلی..." : "Checking the local owner session…"}
          </p>
        ) : gateState === "unavailable" ? (
          <div className="space-y-3">
            <p
              role="alert"
              className="rounded-lg border border-amber-400/25 bg-amber-400/5 p-3 text-sm leading-6 text-accent-warning"
            >
              {errorMessage ||
                (isFa
                  ? "تنظیمات امنیتی احراز هویت مالک ناقص یا نامعتبر است."
                  : "Owner login is not securely configured. Configure the local owner credentials and session secret before access can be enabled.")}
            </p>
            <button
              type="button"
              onClick={() => void checkSession()}
              className="inline-flex h-9 w-full items-center justify-center rounded-lg border border-border-subtle bg-canvas px-4 text-xs text-foreground hover:border-primary/40 cursor-pointer"
            >
              {isFa ? "تلاش مجدد" : "Retry check"}
            </button>
          </div>
        ) : gateState === "setup" ? (
          <form onSubmit={handleSetup} className="space-y-4">
            <p className="text-xs leading-5 text-muted-foreground">
              {isFa
                ? "برای اولین اجرا، یک عبارت عبور اختصاصی بسازید. کلید نشست ۲۵۶بیتی به‌صورت خودکار تولید و رمز شما به‌شکل هش‌شده (scrypt) روی همین دستگاه ذخیره می‌شود."
                : "Set your master owner passphrase for first-run initialization. A 256-bit session key is generated automatically and your passphrase is stored locally using scrypt."}
            </p>

            <div className="space-y-1.5">
              <label htmlFor="owner-principal" className="block text-xs text-muted-foreground">
                {isFa ? "شناسه مالک (لاتین)" : "Owner ID"}
              </label>
              <input
                id="owner-principal"
                type="text"
                dir="ltr"
                required
                minLength={3}
                maxLength={128}
                value={principalId}
                onChange={(e) => setPrincipalId(e.target.value)}
                className="h-10 w-full rounded-lg border border-border-subtle bg-canvas px-3 font-mono text-xs outline-none transition focus:border-primary/60"
                placeholder="azark-owner"
              />
            </div>

            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <label htmlFor="setup-passphrase" className="block text-xs text-muted-foreground">
                  {isFa ? "عبارت عبور مالک" : "Master passphrase"}
                </label>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={handleGeneratePassphrase}
                    className="inline-flex items-center gap-1 rounded border border-primary/35 bg-primary/10 px-2 py-0.5 font-mono text-[10px] text-primary hover:bg-primary/20 cursor-pointer"
                  >
                    <Sparkles className="h-2.5 w-2.5" />
                    <span>{isFa ? "تولید خودکار" : "Generate"}</span>
                  </button>
                  {passphrase && (
                    <button
                      type="button"
                      onClick={() => void handleCopyPassphrase()}
                      className="inline-flex items-center gap-1 rounded border border-border-subtle bg-canvas px-2 py-0.5 font-mono text-[10px] text-muted-foreground hover:text-foreground cursor-pointer"
                    >
                      {copiedGenerated ? (
                        <Check className="h-2.5 w-2.5 text-primary" />
                      ) : (
                        <Copy className="h-2.5 w-2.5" />
                      )}
                      <span>{copiedGenerated ? (isFa ? "کپی شد" : "Copied") : isFa ? "کپی" : "Copy"}</span>
                    </button>
                  )}
                </div>
              </div>
              <div className="relative">
                <input
                  id="setup-passphrase"
                  type={showPassphrase ? "text" : "password"}
                  dir={isFa ? "rtl" : "ltr"}
                  autoComplete="new-password"
                  minLength={16}
                  maxLength={1024}
                  required
                  value={passphrase}
                  onChange={(e) => setPassphrase(e.target.value)}
                  className="h-10 w-full rounded-lg border border-border-subtle bg-canvas pe-11 ps-3 text-start font-mono text-xs outline-none transition focus:border-primary/60"
                  placeholder={isFa ? "حداقل ۱۶ کاراکتر متنوع" : "Minimum 16 distinct characters"}
                />
                <button
                  type="button"
                  onClick={() => setShowPassphrase((v) => !v)}
                  className="absolute end-1.5 top-1/2 -translate-y-1/2 flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-surface-elevated hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer"
                  aria-label={isFa ? "نمایش یا پنهان‌سازی عبارت عبور" : "Toggle passphrase visibility"}
                >
                  {showPassphrase ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                </button>
              </div>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="setup-confirm" className="block text-xs text-muted-foreground">
                {isFa ? "تکرار عبارت عبور" : "Confirm passphrase"}
              </label>
              <input
                id="setup-confirm"
                type={showPassphrase ? "text" : "password"}
                dir="ltr"
                autoComplete="new-password"
                minLength={16}
                maxLength={1024}
                required
                value={confirmPassphrase}
                onChange={(e) => setConfirmPassphrase(e.target.value)}
                className="h-10 w-full rounded-lg border border-border-subtle bg-canvas px-3 font-mono text-xs outline-none transition focus:border-primary/60"
                placeholder={isFa ? "عبارت عبور را دوباره وارد کنید" : "Re-enter passphrase"}
              />
            </div>

            {/* Live Security Policy Checklist */}
            <ul className="space-y-1 rounded-lg border border-border-subtle bg-canvas/80 p-3 text-[11px]">
              {[
                {
                  ok: policyChecks.minLen,
                  fa: "حداقل ۱۶ کاراکتر",
                  en: "At least 16 characters",
                },
                {
                  ok: policyChecks.distinct,
                  fa: "حداقل ۱۰ کاراکتر متفاوت",
                  en: "At least 10 unique characters",
                },
                {
                  ok: policyChecks.noBanned,
                  fa: "بدون کلمات ضعیف مثل password / test / dev",
                  en: "No weak/placeholder words (password, test, dev)",
                },
                {
                  ok: policyChecks.matches,
                  fa: "تطابق تکرار عبارت عبور",
                  en: "Passphrases match",
                },
              ].map((item) => (
                <li
                  key={item.en}
                  className={`flex items-center gap-2 ${item.ok ? "text-primary" : "text-muted-foreground"}`}
                >
                  {item.ok ? (
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
                  ) : (
                    <Circle className="h-3.5 w-3.5 shrink-0" />
                  )}
                  <span>{isFa ? item.fa : item.en}</span>
                </li>
              ))}
            </ul>

            {errorMessage && (
              <p role="alert" className="text-xs text-rose-300">
                {errorMessage}
              </p>
            )}

            <button
              type="submit"
              disabled={isSubmitting || !policyChecks.allPassed}
              className="inline-flex h-10 w-full items-center justify-center rounded-lg border border-primary/40 bg-primary/15 px-4 text-sm font-medium text-primary transition hover:bg-primary/22 disabled:cursor-not-allowed disabled:opacity-45 cursor-pointer"
            >
              {isSubmitting
                ? isFa
                  ? "در حال مهروموم‌کردن حساب..."
                  : "Sealing owner store…"
                : isFa
                  ? "ثبت و ورود به آذارک"
                  : "Create Owner Account & Enter"}
            </button>
          </form>
        ) : (
          <form onSubmit={handleLogin} className="space-y-4">
            {sessionExpired && (
              <div
                role="status"
                className="space-y-1 rounded-lg border border-amber-400/25 bg-amber-400/5 p-3 text-sm leading-6 text-accent-warning"
              >
                <p>{sessionExpiredNotice(locale)}</p>
                {hasPreservedPrompt && (
                  <p className="text-xs text-accent-warning">
                    {isFa
                      ? "متن پیام شما ذخیره شده است و پس از بازگشایی نشست، در کادر فرماندهی بازیابی می‌شود."
                      : "Your unsent prompt was saved and will be restored in the command box after you unlock."}
                  </p>
                )}
              </div>
            )}
            <label htmlFor="owner-passphrase" className="block text-sm text-muted-foreground">
              {isFa ? "عبارت عبور مالک" : "Owner passphrase"}
            </label>
            <div className="relative">
              <input
                id="owner-passphrase"
                type={showPassphrase ? "text" : "password"}
                dir={isFa ? "rtl" : "ltr"}
                autoComplete="current-password"
                minLength={16}
                maxLength={1024}
                required
                value={passphrase}
                onChange={(event) => setPassphrase(event.target.value)}
                className="h-11 w-full rounded-lg border border-border-subtle bg-canvas pe-11 ps-3 text-start text-sm outline-none transition focus:border-primary/60 focus:ring-2 focus:ring-primary/15"
                placeholder={isFa ? "عبارت عبور ثبت‌شده را وارد کنید" : "Enter the configured local passphrase"}
              />
              <button
                type="button"
                onClick={() => setShowPassphrase((v) => !v)}
                className="absolute end-1.5 top-1/2 -translate-y-1/2 flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-surface-elevated hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer"
                aria-label={isFa ? "نمایش یا پنهان‌سازی عبارت عبور" : "Toggle passphrase visibility"}
              >
                {showPassphrase ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
            {errorMessage && (
              <p role="alert" className="text-sm text-rose-300">
                {errorMessage}
              </p>
            )}
            <button
              type="submit"
              disabled={isSubmitting || passphrase.length < 16}
              className="inline-flex h-10 w-full items-center justify-center rounded-lg border border-primary/40 bg-primary/10 px-4 text-sm font-medium text-primary transition hover:bg-primary/15 disabled:cursor-not-allowed disabled:opacity-45 cursor-pointer"
            >
              {isSubmitting
                ? isFa
                  ? "در حال بررسی..."
                  : "Verifying…"
                : isFa
                  ? "بازگشایی فضای کاری"
                  : "Unlock workspace"}
            </button>
            <p className="text-xs leading-5 text-muted-foreground">
              {isFa
                ? "دسترسی کاملاً محلی و اختصاصی روی همین نمونه AZARK است؛ هیچ سرویس خارجی درگیر نیست."
                : "Access is local to this AZARK instance. No external identity provider is used."}
            </p>
          </form>
        )}
      </section>
    </main>
  );
}
