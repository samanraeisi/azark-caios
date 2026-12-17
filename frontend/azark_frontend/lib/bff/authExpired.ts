/**
 * Centralized owner-session expiration handling for the BFF client.
 *
 * Fail-closed contract: detecting a 401 / owner-auth-required payload only
 * ever transitions the UI back to the Owner Login gate. It never grants
 * access, never retries the protected request, and never bypasses the BFF
 * cookie check — the user must re-enter the Owner Passphrase.
 */

export const SESSION_EXPIRED_EVENT = "azark:auth:session-expired";
export const PENDING_PROMPT_STORAGE_KEY = "azark.pendingPromptAfterReauth";

export const SESSION_EXPIRED_NOTICE_EN =
  "Session expired — re-enter Owner Passphrase to continue";
export const SESSION_EXPIRED_NOTICE_FA =
  "نشست منقضی شده است — برای ادامه، عبارت عبور مالک را دوباره وارد کنید";

export function sessionExpiredNotice(locale?: string | null): string {
  return locale === "fa" ? SESSION_EXPIRED_NOTICE_FA : SESSION_EXPIRED_NOTICE_EN;
}

export class OwnerAuthRequiredError extends Error {
  readonly status = 401;
  readonly code = "OWNER_AUTH_REQUIRED";
  readonly isOwnerAuthRequired = true as const;

  constructor(message = "Owner authentication is required.") {
    super(message);
    this.name = "OwnerAuthRequiredError";
  }
}

/** Narrow, fail-closed matching for auth-expired detail strings. */
export function isAuthExpiredDetail(detail: unknown): boolean {
  if (typeof detail !== "string") return false;
  const text = detail.trim();
  if (!text) return false;
  return (
    /owner authentication is required/i.test(text) ||
    /authentication is required/i.test(text) ||
    /session (?:has )?expired/i.test(text) ||
    /owner session.*(?:expired|required|invalid)/i.test(text) ||
    /re-?authenticate.*owner|owner.*re-?authenticate/i.test(text)
  );
}

export function isAuthExpiredStatus(status: unknown): boolean {
  return status === 401;
}

function detailFromPayload(body: Record<string, unknown>): string | undefined {
  for (const key of ["error", "detail", "message"] as const) {
    const value = body[key];
    if (typeof value === "string" && value.trim()) return value;
  }
  return undefined;
}

/** True when a parsed error payload (any HTTP status) signals auth expiry. */
export function isAuthExpiredPayload(body: unknown): boolean {
  if (!body || typeof body !== "object" || Array.isArray(body)) return false;
  const record = body as Record<string, unknown>;
  if (record.status === 401) return true;
  if (
    typeof record.code === "string" &&
    /^(?:OWNER_AUTH_REQUIRED|SESSION_EXPIRED)$/i.test(record.code)
  ) {
    return true;
  }
  return ["error", "detail", "message"].some((key) =>
    isAuthExpiredDetail(record[key])
  );
}

export function isOwnerAuthRequiredError(err: unknown): boolean {
  if (err instanceof OwnerAuthRequiredError) return true;
  if (!err || typeof err !== "object") return false;
  const record = err as Record<string, unknown>;
  if (record.isOwnerAuthRequired === true) return true;
  if (record.code === "OWNER_AUTH_REQUIRED") return true;
  if (record.status === 401) return true;
  return err instanceof Error && isAuthExpiredDetail(err.message);
}

/**
 * Build the typed auth error for a failed BFF response, or null when the
 * failure is not an owner-session expiration (e.g. 403 PolicyGate denial,
 * 422 validation, 5xx) and must keep its original handling.
 */
export function ownerAuthErrorFromResponse(
  status: number,
  body: unknown
): OwnerAuthRequiredError | null {
  if (!isAuthExpiredStatus(status) && !isAuthExpiredPayload(body)) return null;
  const detail =
    body && typeof body === "object" && !Array.isArray(body)
      ? detailFromPayload(body as Record<string, unknown>)
      : undefined;
  return new OwnerAuthRequiredError(detail ?? "Owner authentication is required.");
}

export interface PendingPromptStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

let memoryPendingPrompt: string | null = null;

function defaultPendingPromptStorage(): PendingPromptStorage | null {
  try {
    if (typeof window !== "undefined" && window.sessionStorage) {
      return window.sessionStorage;
    }
  } catch {
    return null;
  }
  return null;
}

/**
 * Preserve an unsent / just-attempted prompt across the re-authentication
 * round-trip (the chat shell unmounts while the login gate is shown).
 * sessionStorage survives the gate transition within the same tab; the
 * in-memory fallback keeps the flow working where storage is unavailable.
 */
export function preservePendingPrompt(
  text: string,
  storage: PendingPromptStorage | null = defaultPendingPromptStorage()
): void {
  if (!text || !text.trim()) {
    clearPendingPrompt(storage);
    return;
  }
  memoryPendingPrompt = text;
  try {
    storage?.setItem(PENDING_PROMPT_STORAGE_KEY, text);
  } catch {
    // Storage may be unavailable; the in-memory copy above still applies.
  }
}

export function peekPendingPrompt(
  storage: PendingPromptStorage | null = defaultPendingPromptStorage()
): string | null {
  let stored: string | null = null;
  try {
    stored = storage?.getItem(PENDING_PROMPT_STORAGE_KEY) ?? null;
  } catch {
    stored = null;
  }
  const value = stored ?? memoryPendingPrompt;
  return value && value.trim() ? value : null;
}

export function clearPendingPrompt(
  storage: PendingPromptStorage | null = defaultPendingPromptStorage()
): void {
  memoryPendingPrompt = null;
  try {
    storage?.removeItem(PENDING_PROMPT_STORAGE_KEY);
  } catch {
    // Ignore unavailable storage.
  }
}

export function consumePendingPrompt(
  storage: PendingPromptStorage | null = defaultPendingPromptStorage()
): string | null {
  const value = peekPendingPrompt(storage);
  clearPendingPrompt(storage);
  return value;
}

export interface SessionExpiredDetail {
  message?: string;
  prompt?: string;
}

/**
 * Notify the app shell that the owner session expired. When a prompt is
 * supplied it is preserved BEFORE the event fires, so the login gate (and
 * the remounted chat input after unlock) can immediately recover it.
 * Returns true when a DOM event was dispatched.
 */
export function notifySessionExpired(detail: SessionExpiredDetail = {}): boolean {
  if (detail.prompt) {
    preservePendingPrompt(detail.prompt);
  }
  if (typeof window === "undefined" || typeof window.dispatchEvent !== "function") {
    return false;
  }
  try {
    const event =
      typeof CustomEvent !== "undefined"
        ? new CustomEvent(SESSION_EXPIRED_EVENT, { detail })
        : new Event(SESSION_EXPIRED_EVENT);
    window.dispatchEvent(event);
    return true;
  } catch {
    return false;
  }
}

export function subscribeSessionExpired(
  handler: (detail: SessionExpiredDetail) => void
): () => void {
  if (typeof window === "undefined" || typeof window.addEventListener !== "function") {
    return () => {};
  }
  const listener = (ev: Event) => {
    const detail = (ev as CustomEvent<SessionExpiredDetail>).detail;
    handler(detail ?? {});
  };
  window.addEventListener(SESSION_EXPIRED_EVENT, listener);
  return () => {
    window.removeEventListener(SESSION_EXPIRED_EVENT, listener);
  };
}
