/**
 * AZARK OS - Pure WebAuthn helpers for PolicyGate Tier 3 step-up.
 *
 * Offline-first, React-free, and SSR-safe. The only side effect is the
 * single navigator.credentials.get call inside requestWebAuthnAssertion,
 * and every failure is returned as a structured result so the UI can
 * cleanly degrade to the TOTP + Typed Confirmation fallback.
 */

export type RiskTier = 1 | 2 | 3 | 4;

export interface WebAuthnAssertionSuccess {
  ok: true;
  credential_id: string;
  authenticator_data: string;
  client_data_json: string;
  signature: string;
}

export interface WebAuthnAssertionFailure {
  ok: false;
  error:
    | "webauthn_unsupported"
    | "webauthn_not_a_credential"
    | "webauthn_cancelled"
    | "webauthn_assertion_failed";
  message: string;
}

export type WebAuthnAssertionResult = WebAuthnAssertionSuccess | WebAuthnAssertionFailure;

export interface SecurityChallenge {
  challenge_id: string;
  challenge: string;
  action_fingerprint: string;
  short_fingerprint: string;
  expires_in_seconds: number;
  allowed_methods: string[];
  typed_prompt: string;
}

export interface WebAuthnStepUpInputs {
  challengeId: string;
  actionFingerprint: string;
  credential_id: string;
  authenticator_data: string;
  client_data_json: string;
  signature: string;
}

export interface TotpTypedStepUpInputs {
  challengeId: string;
  actionFingerprint: string;
  totpCode: string;
  typedConfirmation: string;
}

export type StepUpPayload =
  | {
      method: "webauthn";
      challenge_id: string;
      action_fingerprint: string;
      credential_id: string;
      authenticator_data: string;
      client_data_json: string;
      signature: string;
    }
  | {
      method: "totp_typed";
      challenge_id: string;
      action_fingerprint: string;
      totp_code: string;
      typed_confirmation: string;
    };

export interface TierConfig {
  label: string;
  variant: "amber" | "rose" | "crimson";
  locked: boolean;
  directApproval: boolean;
  stepUp: boolean;
}

export function base64urlEncode(bytes: Uint8Array): string {
  if (typeof globalThis.Buffer !== "undefined") {
    return globalThis.Buffer.from(bytes).toString("base64url");
  }
  let binary = "";
  for (let i = 0; i < bytes.length; i++) {
    binary += String.fromCharCode(bytes[i]);
  }
  return globalThis.atob(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function base64urlDecode(input: string): Uint8Array {
  let b64 = input.replace(/-/g, "+").replace(/_/g, "/");
  while (b64.length % 4) {
    b64 += "=";
  }
  if (typeof globalThis.Buffer !== "undefined") {
    return new Uint8Array(globalThis.Buffer.from(b64, "base64"));
  }
  const binary = globalThis.atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

export function isWebAuthnSupported(): boolean {
  const navigator = (globalThis as { navigator?: unknown }).navigator;
  return (
    typeof navigator === "object" &&
    navigator !== null &&
    typeof (navigator as { credentials?: unknown }).credentials === "object" &&
    (navigator as { credentials?: unknown }).credentials !== null &&
    typeof (navigator as { credentials?: { get?: unknown } }).credentials?.get === "function" &&
    typeof globalThis.PublicKeyCredential !== "undefined"
  );
}

export async function requestWebAuthnAssertion(
  challengeB64Url: string,
  allowCredentialIds?: string[]
): Promise<WebAuthnAssertionResult> {
  if (!isWebAuthnSupported()) {
    return { ok: false, error: "webauthn_unsupported", message: "WebAuthn is not supported on this device." };
  }
  try {
    const challenge: BufferSource = base64urlDecode(challengeB64Url) as unknown as BufferSource;
    const allowCredentials =
      allowCredentialIds?.map((id) => ({
        id: base64urlDecode(id) as unknown as BufferSource,
        type: "public-key" as const,
      })) ?? [];

    const credential = await (globalThis.navigator as { credentials: CredentialsContainer }).credentials.get({
      publicKey: {
        challenge,
        allowCredentials,
        userVerification: "preferred",
        timeout: 300000,
      },
    });

    if (!(credential instanceof PublicKeyCredential)) {
      return { ok: false, error: "webauthn_not_a_credential", message: "No WebAuthn credential was returned." };
    }

    const response = credential.response as AuthenticatorAssertionResponse;
    return {
      ok: true,
      credential_id: base64urlEncode(new Uint8Array(credential.rawId) as Uint8Array),
      authenticator_data: base64urlEncode(new Uint8Array(response.authenticatorData) as Uint8Array),
      client_data_json: base64urlEncode(new Uint8Array(response.clientDataJSON) as Uint8Array),
      signature: base64urlEncode(new Uint8Array(response.signature) as Uint8Array),
    };
  } catch (err: unknown) {
    if (err instanceof DOMException) {
      if (err.name === "NotAllowedError" || err.name === "SecurityError") {
        return {
          ok: false,
          error: "webauthn_cancelled",
          message: "Security-key verification was cancelled or not available.",
        };
      }
      if (err.name === "NotSupportedError") {
        return {
          ok: false,
          error: "webauthn_unsupported",
          message: "The requested WebAuthn operation is not supported.",
        };
      }
    }
    return {
      ok: false,
      error: "webauthn_assertion_failed",
      message: err instanceof Error ? err.message : "WebAuthn assertion failed.",
    };
  }
}

export function buildStepUpPayload(
  mode: "webauthn",
  inputs: WebAuthnStepUpInputs
): StepUpPayload;
export function buildStepUpPayload(
  mode: "totp_typed",
  inputs: TotpTypedStepUpInputs
): StepUpPayload;
export function buildStepUpPayload(
  mode: "webauthn" | "totp_typed",
  inputs: WebAuthnStepUpInputs | TotpTypedStepUpInputs
): StepUpPayload {
  if (mode === "webauthn") {
    const web = inputs as WebAuthnStepUpInputs;
    return {
      method: "webauthn",
      challenge_id: web.challengeId,
      action_fingerprint: web.actionFingerprint,
      credential_id: web.credential_id,
      authenticator_data: web.authenticator_data,
      client_data_json: web.client_data_json,
      signature: web.signature,
    };
  }
  const totp = inputs as TotpTypedStepUpInputs;
  return {
    method: "totp_typed",
    challenge_id: totp.challengeId,
    action_fingerprint: totp.actionFingerprint,
    totp_code: totp.totpCode,
    typed_confirmation: totp.typedConfirmation,
  };
}

export function classifyRiskTier(
  step: { risk_tier?: RiskTier | null; requires_step_up?: boolean } | null | undefined
): RiskTier {
  const tier = step?.risk_tier;
  if (tier === 1 || tier === 2 || tier === 3 || tier === 4) {
    return tier;
  }
  return 2;
}

export function tierConfig(tier: RiskTier): TierConfig {
  switch (tier) {
    case 1:
      return {
        label: "Tier 1 · Standard Write",
        variant: "amber",
        locked: false,
        directApproval: true,
        stepUp: false,
      };
    case 2:
      return {
        label: "Tier 2 · PolicyGate Approval",
        variant: "amber",
        locked: false,
        directApproval: true,
        stepUp: false,
      };
    case 3:
      return {
        label: "Tier 3 · High-Impact Step-Up Required",
        variant: "rose",
        locked: false,
        directApproval: false,
        stepUp: true,
      };
    case 4:
      return {
        label: "Tier 4 · Permanently Denied by PolicyGate",
        variant: "crimson",
        locked: true,
        directApproval: false,
        stepUp: false,
      };
  }
}
