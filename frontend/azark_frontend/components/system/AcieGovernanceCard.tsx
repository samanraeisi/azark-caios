"use client";

import { useCallback, useEffect, useState } from "react";
import { RefreshCw, ShieldCheck } from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { bffFetch } from "@/lib/bff/clientFetch";
import { translateGatewayError, translateUiMessage } from "@/lib/ui/localeDictionary";
import { Button } from "@/components/ui/button";
import { ExpandableTable } from "@/components/expandable-table";
import { HoldToConfirm } from "@/components/hold-to-confirm";

type AcieStatus = Record<string, unknown> & {
  total?: number;
  pending?: number;
  verified?: number;
  promoted?: number;
  proposals?: unknown[];
};

type AcieProposal = Record<string, unknown> & {
  proposal_id?: string;
  id?: string;
  skill_name?: string;
  name?: string;
  version?: string;
  status?: string;
  verification_status?: string;
  verified?: boolean;
  manifest_sha256?: string;
};

type ProposalAction = "promote" | "revoke";

function validFounderArtifact(value: string): boolean {
  const trimmed = value.trim();
  if (!trimmed) return false;
  try {
    const parsed = JSON.parse(trimmed);
    return parsed !== null && typeof parsed === "object" && !Array.isArray(parsed);
  } catch {
    return false;
  }
}

function StatusPill({ label, value, tone = "muted" }: { label: string; value: string; tone?: "emerald" | "amber" | "muted" }) {
  const toneClass =
    tone === "emerald"
      ? "border-primary/40 bg-primary/10 text-primary"
      : tone === "amber"
        ? "border-accent-warning/40 bg-accent-warning/10 text-accent-warning"
        : "border-border-subtle bg-surface-elevated text-muted-foreground";
  return (
    <span className={`inline-flex min-h-8 items-center rounded-md border px-2.5 py-1 text-[11px] font-semibold ${toneClass}`}>
      <span>{label}: </span><span className="ms-1">{value}</span>
    </span>
  );
}

export default function AcieGovernanceCard() {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const [status, setStatus] = useState<AcieStatus | null>(null);
  const [proposals, setProposals] = useState<AcieProposal[]>([]);
  const [statusFilter, setStatusFilter] = useState("ALL");
  const [loading, setLoading] = useState(true);
  const [mutatingId, setMutatingId] = useState<string | null>(null);
  const [founderArtifacts, setFounderArtifacts] = useState<Record<string, string>>({});
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const nextStatus = await bffFetch<AcieStatus>("/api/acie/status", { method: "GET" });
      setStatus(nextStatus);
    } catch (requestError) {
      setStatus(null);
      setError(translateGatewayError(requestError instanceof Error ? requestError.message : "Unavailable", isFa ? "fa" : "en"));
    }

    try {
      const params = statusFilter === "ALL" ? "" : `?status=${encodeURIComponent(statusFilter)}`;
      const response = await bffFetch<{ proposals?: AcieProposal[]; items?: AcieProposal[] }>(
        `/api/acie/proposals${params}`,
        { method: "GET" }
      );
      setProposals(Array.isArray(response.proposals) ? response.proposals : Array.isArray(response.items) ? response.items : []);
    } catch (requestError) {
      setProposals([]);
      setError(translateGatewayError(requestError instanceof Error ? requestError.message : "Unavailable", isFa ? "fa" : "en"));
    } finally {
      setLoading(false);
    }
  }, [isFa, statusFilter]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void load();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [load]);

  const proposalId = (proposal: AcieProposal) => String(proposal.proposal_id ?? proposal.id ?? "");
  const proposalName = (proposal: AcieProposal) => String(proposal.skill_name ?? proposal.name ?? "Unknown skill");
  const proposalStatus = (proposal: AcieProposal) =>
    String(proposal.status ?? proposal.verification_status ?? (proposal.verified ? "VERIFIED" : "PENDING"));
  const isPromoted = (proposal: AcieProposal) => proposalStatus(proposal).trim().toLowerCase().includes("promot");
  const filteredProposals =
    statusFilter === "ALL"
      ? proposals
      : proposals.filter((proposal) => proposalStatus(proposal).trim().toLowerCase() === statusFilter.toLowerCase());

  const submitAction = async (proposal: AcieProposal, action: ProposalAction) => {
    const id = proposalId(proposal);
    const artifactText = founderArtifacts[id]?.trim() ?? "";
    if (!id || !validFounderArtifact(artifactText) || mutatingId) return;
    const manifestSha256 =
      typeof proposal.manifest_sha256 === "string" && /^[0-9a-fA-F]{64}$/.test(proposal.manifest_sha256)
        ? proposal.manifest_sha256
        : undefined;
    let founderArtifact: Record<string, unknown>;
    try {
      founderArtifact = JSON.parse(artifactText) as Record<string, unknown>;
    } catch {
      setError(isFa ? "Founder Artifact JSON معتبر نیست." : "Founder Artifact JSON is invalid.");
      return;
    }
    if (founderArtifact === null || typeof founderArtifact !== "object" || Array.isArray(founderArtifact)) {
      setError(isFa ? "Founder Artifact باید یک JSON object باشد." : "Founder Artifact must be a JSON object.");
      return;
    }

    setMutatingId(id);
    setError(null);
    setFeedback((current) => ({ ...current, [id]: "" }));
    try {
      const response = await bffFetch<Record<string, unknown>>(
        `/api/acie/proposals/${encodeURIComponent(id)}/${action}`,
        {
          method: "POST",
          headers: { "X-AZARK-Requested-With": "AzarkStudioBFF" },
          body: JSON.stringify({
            confirmed: true,
            manifest_sha256: manifestSha256,
            founder_artifact: founderArtifact,
            owner_approved: false,
            reason: reasons[id]?.trim() || undefined,
          }),
        }
      );
      const verified = response.founder_verified === true;
      setFeedback((current) => ({
        ...current,
        [id]: verified
          ? isFa ? "FounderGate تأیید شد؛ قرارداد تأیید Founder تایید شد." : "FounderGate verified; founder approval confirmed."
          : isFa ? "اقدام پذیرفته شد اما تأیید Founder به‌صورت صریح گزارش نشد." : "Action accepted, but founder verification was not explicitly reported.",
      }));
      setFounderArtifacts((current) => ({ ...current, [id]: "" }));
      await load();
    } catch (requestError) {
      setError(translateGatewayError(requestError instanceof Error ? requestError.message : "FounderGate action failed.", isFa ? "fa" : "en"));
    } finally {
      setMutatingId(null);
    }
  };

  const total = typeof status?.total === "number" ? status.total : Array.isArray(status?.proposals) ? status.proposals.length : null;
  const pending = typeof status?.pending === "number" ? status.pending : null;
  const verified = typeof status?.verified === "number" ? status.verified : null;
  const promoted = typeof status?.promoted === "number" ? status.promoted : null;
  const unavailable = isFa ? "دردسترس نیست" : "Unavailable";

  const filters = ["ALL", "PENDING", "VERIFIED", "PROMOTED"];

  return (
    <section
      aria-labelledby="acie-governance-heading"
      className="rounded-xl border border-border-subtle bg-surface p-3 text-foreground shadow-sm"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-3">
        <div className="flex min-w-0 items-center gap-2">
          <ShieldCheck className="size-4 shrink-0 text-primary" aria-hidden="true" />
          <h3 id="acie-governance-heading" className="text-sm font-semibold">
            {isFa ? "حاکمیت پیشنهادهای ACIE" : "ACIE Proposal Governance"}
          </h3>
        </div>
        <Button type="button" variant="outline" size="sm" onClick={() => void load()} disabled={loading} className="min-h-9 gap-1.5">
          <RefreshCw className={`size-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
          {isFa ? "به‌روزرسانی" : "Refresh"}
        </Button>
      </div>

      <div className="mt-3 flex flex-wrap gap-2" aria-label={isFa ? "وضعیت ACIE" : "ACIE status"}>
        <StatusPill label={isFa ? "کل" : "Total"} value={total === null ? unavailable : String(total)} />
        {pending !== null && <StatusPill label={isFa ? "در انتظار" : "Pending"} value={String(pending)} tone="amber" />}
        {verified !== null && <StatusPill label={isFa ? "تأییدشده" : "Verified"} value={String(verified)} tone="emerald" />}
        {promoted !== null && <StatusPill label={isFa ? "ارتقا یافته" : "Promoted"} value={String(promoted)} tone="emerald" />}
      </div>

      <div className="mt-3 flex flex-wrap gap-2" aria-label={isFa ? "فیلتر وضعیت پیشنهاد" : "Proposal status filter"}>
        {filters.map((filter) => (
          <button
            key={filter}
            type="button"
            aria-pressed={statusFilter === filter}
            onClick={() => setStatusFilter(filter)}
            className={`min-h-9 rounded-md border px-3 text-xs font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${
              statusFilter === filter
                ? "border-primary/50 bg-primary/10 text-primary"
                : "border-border-subtle bg-surface-elevated text-muted-foreground hover:border-border-strong hover:text-foreground"
            }`}
          >
            {translateUiMessage(filter, isFa ? "fa" : "en")}
          </button>
        ))}
      </div>

      {error && (
        <div role="alert" className="mt-3 rounded-md border border-accent-danger/40 bg-accent-danger/10 px-3 py-2 text-xs text-accent-danger">
          {error}
        </div>
      )}

      <div className="mt-3">
        <ExpandableTable<AcieProposal>
          data={filteredProposals}
          caption={isFa ? "فهرست پیشنهادهای ACIE" : "ACIE proposals registry"}
          getRowId={(proposal) => proposalId(proposal)}
          rowLabel={(proposal) => `${proposalName(proposal)} ${proposalStatus(proposal)}`}
          columns={[
            {
              key: "skill",
              header: isFa ? "مهارت" : "Skill",
              width: "32%",
              render: (proposal) => (
                <span dir="auto" className="font-semibold">
                  {proposalName(proposal)} <span className="text-muted-foreground">{proposal.version ? `v${proposal.version}` : ""}</span>
                </span>
              ),
            },
            {
              key: "status",
              header: isFa ? "وضعیت" : "Status",
              width: "24%",
              render: (proposal) => (
                <span className={`rounded-md border px-2 py-1 text-[10px] font-semibold ${
                  isPromoted(proposal)
                    ? "border-primary/40 bg-primary/10 text-primary"
                    : "border-border-subtle bg-surface-elevated text-muted-foreground"
                }`}>
                  {translateUiMessage(proposalStatus(proposal).toUpperCase(), isFa ? "fa" : "en")}
                </span>
              ),
            },
            {
              key: "manifest",
              header: "Manifest SHA-256",
              render: (proposal) => (
                <span className="font-mono text-xs">
                  {typeof proposal.manifest_sha256 === "string"
                    ? `${proposal.manifest_sha256.slice(0, 12)}…`
                    : "—"}
                </span>
              ),
            },
          ]}
          renderDetail={(proposal) => {
            const id = proposalId(proposal);
            const artifactText = founderArtifacts[id] ?? "";
            const artifactValid = validFounderArtifact(artifactText);
            const action: ProposalAction = isPromoted(proposal) ? "revoke" : "promote";
            return (
              <div className="grid gap-3 lg:grid-cols-2">
                <dl className="grid gap-2 text-xs">
                  <div className="rounded-md border border-border-subtle bg-surface px-2.5 py-2">
                    <dt className="text-[10px] uppercase text-muted-foreground">{isFa ? "manifest کامل" : "Full manifest SHA-256"}</dt>
                    <dd className="mt-1 break-all font-mono text-foreground">{typeof proposal.manifest_sha256 === "string" ? proposal.manifest_sha256 : "—"}</dd>
                  </div>
                  {Object.entries(proposal).filter(([key]) => key !== "manifest_sha256").map(([key, value]) => (
                    <div key={key} className="rounded-md border border-border-subtle bg-surface px-2.5 py-2">
                      <dt className="text-[10px] uppercase text-muted-foreground">{key}</dt>
                      <dd className="mt-1 break-all whitespace-pre-wrap text-foreground">
                        {typeof value === "string" ? value : JSON.stringify(value)}
                      </dd>
                    </div>
                  ))}
                </dl>

                <div className="rounded-lg border border-border-subtle bg-surface p-3">
                  <div className="mb-2 text-xs font-semibold">
                    {isFa ? "FounderGate" : "FounderGate"} · {action === "promote" ? isFa ? "ارتقا" : "Promote" : isFa ? "لغو" : "Revoke"}
                  </div>
                  <p className="mb-2 text-[11px] leading-relaxed text-muted-foreground">
                    {isFa
                      ? "Founder Artifact امضاشده Ed25519 را به‌صورت JSON object وارد کنید. تأیید boolean-only توسط FounderGate رد می‌شود."
                      : "Paste the signed Ed25519 Founder Artifact as a JSON object. Boolean-only approval is rejected fail-closed by FounderGate."}
                  </p>
                  <label className="block text-xs text-muted-foreground">
                    Founder Artifact JSON
                    <textarea
                      value={artifactText}
                      onChange={(event) => setFounderArtifacts((current) => ({ ...current, [id]: event.target.value }))}
                      rows={5}
                      spellCheck={false}
                      dir="ltr"
                      className="mt-1 w-full resize-y rounded-md border border-border-strong bg-background p-2 font-mono text-xs text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                    />
                  </label>
                  {!artifactText || artifactValid ? null : (
                    <p className="mt-1 text-xs text-accent-danger">
                      {isFa ? "JSON object معتبر لازم است." : "A valid JSON object is required."}
                    </p>
                  )}
                  {action === "revoke" && (
                    <label className="mt-2 block text-xs text-muted-foreground">
                      {isFa ? "دلیل لغو" : "Revoke reason"}
                      <input
                        value={reasons[id] ?? ""}
                        onChange={(event) => setReasons((current) => ({ ...current, [id]: event.target.value }))}
                        maxLength={500}
                        className="mt-1 min-h-11 w-full rounded-md border border-border-strong bg-background px-3 text-sm text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                      />
                    </label>
                  )}
                  {feedback[id] && (
                    <p role="status" className="mt-2 rounded-md border border-primary/40 bg-primary/10 px-2.5 py-2 text-xs text-primary">
                      {feedback[id]}
                    </p>
                  )}
                  <div className="mt-3">
                    <HoldToConfirm
                      tone={action === "revoke" ? "danger" : "accent"}
                      disabled={!artifactValid || mutatingId === id}
                      onConfirm={() => void submitAction(proposal, action)}
                      label={action === "promote" ? isFa ? "تأیید ارتقا" : "Confirm Promote" : isFa ? "تأیید لغو" : "Confirm Revoke"}
                      holdingLabel={isFa ? "ادامه دهید" : "Keep holding"}
                      doneLabel={isFa ? "تأیید شد" : "Confirmed"}
                      resetAfter={1200}
                    />
                  </div>
                </div>
              </div>
            );
          }}
        />
      </div>
    </section>
  );
}
