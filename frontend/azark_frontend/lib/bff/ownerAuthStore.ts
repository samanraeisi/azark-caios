import { createHmac, randomBytes, scryptSync, timingSafeEqual } from "crypto";
import { mkdirSync, readFileSync, writeFileSync } from "fs";
import { homedir } from "os";
import { dirname, isAbsolute, join } from "path";

export type OwnerAuthMode = "env" | "local_store";
export type OwnerAuthStatus = "configured" | "needs_setup" | "misconfigured";

export interface OwnerAuthConfiguration {
  principalId: string;
  passphrase?: string;
  passphraseHash?: string;
  signingSecret: string;
  revocationDirectory: string;
  source?: OwnerAuthMode;
}

export interface OwnerAuthState {
  status: OwnerAuthStatus;
  mode: OwnerAuthMode;
  config: OwnerAuthConfiguration | null;
}

export interface PassphrasePolicyCheck {
  ok: boolean;
  reason?: string;
}

interface StoredOwnerRecord {
  version: 1;
  principalId: string;
  passphraseHash: string;
  signingSecret: string;
  createdAt: string;
  updatedAt: string;
}

const PRINCIPAL_REGEX = /^[A-Za-z0-9][A-Za-z0-9._:@-]{2,127}$/;
const BANNED_PRINCIPAL_WORDS = /(replace|placeholder|example|sample|owner-id)/i;
const BANNED_SECRET_WORDS =
  /(replace|placeholder|change.?me|example|sample|dev(?:elopment)?|test|password)/i;

const SCRYPT_N = 16384;
const SCRYPT_R = 8;
const SCRYPT_P = 1;
const SCRYPT_KEYLEN = 64;

export function isConfiguredSecret(
  value: string | undefined,
  minimumLength: number
): value is string {
  if (!value || value.length < minimumLength || new Set(value).size < 10) return false;
  return !BANNED_SECRET_WORDS.test(value);
}

export function isValidPrincipalId(value: string): boolean {
  const trimmed = value.trim();
  if (!PRINCIPAL_REGEX.test(trimmed)) return false;
  return !BANNED_PRINCIPAL_WORDS.test(trimmed);
}

export function validateOwnerPassphrasePolicy(passphrase: string): PassphrasePolicyCheck {
  if (typeof passphrase !== "string" || passphrase.length < 16) {
    return { ok: false, reason: "Passphrase must be at least 16 characters long." };
  }
  if (passphrase.length > 1024) {
    return { ok: false, reason: "Passphrase must be at most 1024 characters long." };
  }
  if (new Set(passphrase).size < 10) {
    return { ok: false, reason: "Passphrase must include at least 10 distinct characters." };
  }
  if (BANNED_SECRET_WORDS.test(passphrase)) {
    return {
      ok: false,
      reason: "Passphrase must not contain placeholder or common words (e.g. password, test, dev).",
    };
  }
  const normalized = passphrase.toLowerCase();
  for (let start = 0; start <= normalized.length - 6; start += 1) {
    let ascending = true;
    let descending = true;
    for (let offset = 1; offset < 6; offset += 1) {
      const difference =
        normalized.charCodeAt(start + offset) - normalized.charCodeAt(start + offset - 1);
      if (difference !== 1) ascending = false;
      if (difference !== -1) descending = false;
    }
    if (ascending || descending) {
      return { ok: false, reason: "Passphrase must not contain a simple sequential character run." };
    }
  }
  return { ok: true };
}

export function hashPassphraseScrypt(passphrase: string): string {
  const salt = randomBytes(16);
  const derived = scryptSync(passphrase, salt, SCRYPT_KEYLEN, {
    N: SCRYPT_N,
    r: SCRYPT_R,
    p: SCRYPT_P,
  });
  return `scrypt$${SCRYPT_N}$${SCRYPT_R}$${SCRYPT_P}$${salt.toString("hex")}$${derived.toString("hex")}`;
}

export function verifyPassphraseScrypt(passphrase: string, encodedHash: string): boolean {
  if (!passphrase || passphrase.length > 1024) return false;
  const parts = encodedHash.split("$");
  if (parts.length !== 6 || parts[0] !== "scrypt") return false;
  const N = Number(parts[1]);
  const r = Number(parts[2]);
  const p = Number(parts[3]);
  if (!Number.isSafeInteger(N) || !Number.isSafeInteger(r) || !Number.isSafeInteger(p)) {
    return false;
  }
  if (N < 16384 || r < 8 || p < 1) return false;
  try {
    const salt = Buffer.from(parts[4], "hex");
    const expected = Buffer.from(parts[5], "hex");
    if (salt.length < 16 || expected.length < 32) return false;
    const derived = scryptSync(passphrase, salt, expected.length, { N, r, p });
    return derived.length === expected.length && timingSafeEqual(derived, expected);
  } catch {
    return false;
  }
}

export function getOwnerAuthStorePath(): string {
  const filePath =
    process.env.AZARK_OWNER_AUTH_FILE === undefined
      ? join(homedir(), ".local", "share", "azark", "owner_auth.json")
      : process.env.AZARK_OWNER_AUTH_FILE.trim();
  if (!isAbsolute(filePath)) {
    throw new Error("AZARK_OWNER_AUTH_FILE must be an absolute path on persistent local storage.");
  }
  return filePath;
}

function getRevocationDirectory(): string {
  const directory =
    process.env.AZARK_BFF_SESSION_REVOCATION_DIR === undefined
      ? join(homedir(), ".local", "share", "azark", "bff_sessions")
      : process.env.AZARK_BFF_SESSION_REVOCATION_DIR.trim();
  if (!isAbsolute(directory)) {
    throw new Error("AZARK_BFF_SESSION_REVOCATION_DIR must be an absolute local path.");
  }
  return directory;
}

function hasEnvManagedOwnerVars(): boolean {
  return (
    process.env.AZARK_OWNER_PRINCIPAL_ID !== undefined ||
    process.env.AZARK_OWNER_PASSPHRASE !== undefined ||
    process.env.AZARK_BFF_SESSION_SECRET !== undefined
  );
}

function readEnvOwnerAuth(): OwnerAuthConfiguration | null {
  const principalId = (process.env.AZARK_OWNER_PRINCIPAL_ID || "").trim();
  const passphrase = process.env.AZARK_OWNER_PASSPHRASE;
  const signingSecret = process.env.AZARK_BFF_SESSION_SECRET;
  let revocationDirectory: string;
  try {
    revocationDirectory = getRevocationDirectory();
  } catch {
    return null;
  }
  if (!isValidPrincipalId(principalId)) return null;
  if (typeof passphrase !== "string" || !validateOwnerPassphrasePolicy(passphrase).ok) return null;
  if (!isConfiguredSecret(signingSecret, 32)) return null;
  if (!revocationDirectory || !isAbsolute(revocationDirectory)) return null;
  return { principalId, passphrase, signingSecret, revocationDirectory, source: "env" };
}

function readLocalOwnerStore(): OwnerAuthState {
  let filePath: string;
  let revocationDirectory: string;
  try {
    filePath = getOwnerAuthStorePath();
    revocationDirectory = getRevocationDirectory();
  } catch {
    return { status: "misconfigured", mode: "local_store", config: null };
  }
  let raw: string;
  try {
    raw = readFileSync(filePath, "utf8");
  } catch (err) {
    if ((err as NodeJS.ErrnoException)?.code === "ENOENT") {
      return { status: "needs_setup", mode: "local_store", config: null };
    }
    return { status: "misconfigured", mode: "local_store", config: null };
  }

  try {
    const parsed = JSON.parse(raw) as Partial<StoredOwnerRecord>;
    if (
      parsed.version !== 1 ||
      typeof parsed.principalId !== "string" ||
      !isValidPrincipalId(parsed.principalId) ||
      typeof parsed.passphraseHash !== "string" ||
      !parsed.passphraseHash.startsWith("scrypt$") ||
      typeof parsed.signingSecret !== "string" ||
      !isConfiguredSecret(parsed.signingSecret, 32)
    ) {
      return { status: "misconfigured", mode: "local_store", config: null };
    }
    return {
      status: "configured",
      mode: "local_store",
      config: {
        principalId: parsed.principalId.trim(),
        passphraseHash: parsed.passphraseHash,
        signingSecret: parsed.signingSecret,
        revocationDirectory,
        source: "local_store",
      },
    };
  } catch {
    return { status: "misconfigured", mode: "local_store", config: null };
  }
}

export function resolveOwnerAuthState(): OwnerAuthState {
  if (
    process.env.AZARK_BFF_SESSION_REVOCATION_DIR !== undefined &&
    !process.env.AZARK_BFF_SESSION_REVOCATION_DIR.trim()
  ) {
    return {
      status: "misconfigured",
      mode: hasEnvManagedOwnerVars() ? "env" : "local_store",
      config: null,
    };
  }
  if (hasEnvManagedOwnerVars()) {
    const envConfig = readEnvOwnerAuth();
    return envConfig
      ? { status: "configured", mode: "env", config: envConfig }
      : { status: "misconfigured", mode: "env", config: null };
  }
  return readLocalOwnerStore();
}

export function initializeLocalOwnerAccount(input: {
  principalId: string;
  passphrase: string;
}): OwnerAuthConfiguration {
  const principalId = input.principalId.trim();
  if (!isValidPrincipalId(principalId)) {
    throw new Error("Invalid owner identifier.");
  }
  const policy = validateOwnerPassphrasePolicy(input.passphrase);
  if (!policy.ok) {
    throw new Error(policy.reason || "Passphrase does not meet security policy.");
  }

  const filePath = getOwnerAuthStorePath();
  const revocationDirectory = getRevocationDirectory();
  mkdirSync(dirname(filePath), { recursive: true, mode: 0o700 });
  mkdirSync(revocationDirectory, { recursive: true, mode: 0o700 });

  const now = new Date().toISOString();
  const record: StoredOwnerRecord = {
    version: 1,
    principalId,
    passphraseHash: hashPassphraseScrypt(input.passphrase),
    signingSecret: randomBytes(32).toString("hex"),
    createdAt: now,
    updatedAt: now,
  };

  // Atomic create-exclusive: prevents overwriting an already initialized owner store
  writeFileSync(filePath, `${JSON.stringify(record, null, 2)}\n`, {
    flag: "wx",
    mode: 0o600,
  });

  return {
    principalId: record.principalId,
    passphraseHash: record.passphraseHash,
    signingSecret: record.signingSecret,
    revocationDirectory,
    source: "local_store",
  };
}

export function verifyConfiguredOwnerPassphrase(
  providedPassphrase: string,
  config: OwnerAuthConfiguration
): boolean {
  if (typeof providedPassphrase !== "string" || providedPassphrase.length > 1024) return false;
  if (config.passphraseHash) {
    return verifyPassphraseScrypt(providedPassphrase, config.passphraseHash);
  }
  if (typeof config.passphrase === "string") {
    const expected = createHmac("sha256", config.signingSecret).update(config.passphrase).digest();
    const provided = createHmac("sha256", config.signingSecret).update(providedPassphrase).digest();
    return timingSafeEqual(expected, provided);
  }
  return false;
}
