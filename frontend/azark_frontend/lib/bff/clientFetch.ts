export async function bffFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers || {});
  headers.set("Accept", "application/json");
  headers.set("X-AZARK-Requested-With", "AzarkStudioBFF");

  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(path, {
    ...init,
    headers,
    credentials: "same-origin",
    cache: "no-store",
  });

  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    const detail =
      typeof errBody?.error === "string"
        ? errBody.error
        : typeof errBody?.detail === "string"
        ? errBody.detail
        : `Request failed (HTTP ${res.status})`;
    throw new Error(detail);
  }

  return res.json() as Promise<T>;
}
