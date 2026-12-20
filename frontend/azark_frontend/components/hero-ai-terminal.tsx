import type { ReactNode } from "react";

export type AgentLine =
  | { kind: "think"; text: string }
  | { kind: "tool"; name: string; arg: string; meta?: string }
  | { kind: "diff"; file: string; add: number; del: number }
  | { kind: "ok"; text: string };

export interface HeroAiTerminalProps {
  eyebrow?: ReactNode;
  title: ReactNode;
  lede: ReactNode;
  prompt: string;
  plan: AgentLine[];
  primaryCta: { label: string; href: string };
  secondaryCta?: { label: string; href: string };
}

export function HeroAiTerminal({
  eyebrow,
  title,
  lede,
  prompt,
  plan,
  primaryCta,
  secondaryCta,
}: HeroAiTerminalProps) {
  return (
    <section className="az-hero-terminal" aria-label="AZARK OS architecture preview">
      <style>{styles}</style>
      <div className="az-hero-copy">
        {eyebrow && <p className="az-hero-eyebrow">{eyebrow}</p>}
        <h1>{title}</h1>
        <p className="az-hero-lede">{lede}</p>
        <div className="az-hero-actions">
          <a className="az-hero-primary" href={primaryCta.href}>{primaryCta.label}</a>
          {secondaryCta && <a className="az-hero-secondary" href={secondaryCta.href}>{secondaryCta.label}</a>}
        </div>
      </div>
      <div className="az-hero-preview">
        <div className="az-hero-frame-head">
          <span aria-hidden="true">AZ</span>
          <span>Architecture preview · not live system state</span>
        </div>
        <div className="az-hero-prompt">
          <span aria-hidden="true">›</span>
          <span>{prompt}</span>
        </div>
        <ol className="az-hero-steps">
          {plan.map((item, index) => (
            <li key={`${item.kind}-${index}`}>
              <span className="az-hero-step-index">{String(index + 1).padStart(2, "0")}</span>
              <span className="az-hero-step-kind">{item.kind}</span>
              <span className="az-hero-step-text">
                {item.kind === "tool" ? `${item.name}: ${item.arg}` : item.kind === "diff" ? `Review ${item.file}` : item.text}
              </span>
              {item.kind === "tool" && item.meta && <span className="az-hero-step-meta">{item.meta}</span>}
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}

const styles = `
.az-hero-terminal,.az-hero-terminal *{box-sizing:border-box}
.az-hero-terminal{display:grid;grid-template-columns:minmax(0,1fr) minmax(280px,1.05fr);align-items:center;gap:clamp(32px,6vw,80px);max-width:80rem;margin-inline:auto;padding:clamp(48px,8vw,104px) clamp(16px,4vw,48px);color:var(--text-primary)}
.az-hero-copy{max-width:44rem}
.az-hero-eyebrow{margin:0 0 20px;color:var(--text-secondary);font:600 .75rem/1.4 var(--font-mono,ui-monospace,monospace);letter-spacing:.08em;text-transform:uppercase}
.az-hero-copy h1{margin:0;color:var(--text-primary);font-size:clamp(2.5rem,6vw,5rem);line-height:1.04;letter-spacing:-.045em;text-wrap:balance}
.az-hero-lede{max-width:42rem;margin-block:20px 0;color:var(--text-secondary);font-size:clamp(1rem,1.5vw,1.2rem);line-height:1.65}
.az-hero-actions{display:flex;flex-wrap:wrap;gap:10px;margin-block-start:28px}
.az-hero-primary,.az-hero-secondary{display:inline-flex;min-height:44px;align-items:center;justify-content:center;padding-inline:18px;border:1px solid var(--border-strong);border-radius:10px;color:var(--text-primary);background:var(--bg-surface);font-weight:650;text-decoration:none}
.az-hero-primary{border-color:var(--accent-primary);color:var(--accent-primary-foreground);background:var(--accent-primary)}
.az-hero-primary:hover,.az-hero-secondary:hover{filter:brightness(.96)}
.az-hero-terminal :is(a,button):focus-visible{outline:2px solid var(--accent-primary);outline-offset:3px}
.az-hero-preview{min-width:0;padding:16px;border:1px solid var(--border-strong);border-radius:16px;background:var(--bg-surface);box-shadow:0 18px 48px -36px var(--text-primary)}
.az-hero-frame-head{display:flex;align-items:center;gap:12px;padding-block-end:14px;border-block-end:1px solid var(--border-subtle);color:var(--text-muted);font:500 .7rem/1.4 var(--font-mono,ui-monospace,monospace)}
.az-hero-frame-head span:first-child{display:grid;width:28px;height:28px;place-items:center;border:1px solid var(--border-subtle);border-radius:8px;color:var(--accent-primary);background:var(--bg-surface-elevated);font-weight:700}
.az-hero-prompt{display:flex;gap:10px;margin-block:14px;padding:12px;border:1px solid var(--border-subtle);border-radius:10px;background:var(--bg-surface-subtle);color:var(--text-primary);font:500 .8rem/1.5 var(--font-mono,ui-monospace,monospace)}
.az-hero-prompt span:first-child{color:var(--accent-primary)}
.az-hero-steps{display:grid;gap:8px;margin:0;padding:0;list-style:none}
.az-hero-steps li{display:grid;grid-template-columns:30px minmax(56px,auto) minmax(0,1fr);align-items:start;gap:8px;padding:10px;border-block-start:1px solid var(--border-subtle);color:var(--text-secondary);font-size:.8rem}
.az-hero-step-index,.az-hero-step-kind,.az-hero-step-meta{font:500 .68rem/1.5 var(--font-mono,ui-monospace,monospace);color:var(--text-muted)}
.az-hero-step-kind{text-transform:uppercase}
.az-hero-step-text{min-width:0;overflow-wrap:anywhere;color:var(--text-primary)}
.az-hero-step-meta{grid-column:3;color:var(--text-muted)}
@media(max-width:760px){.az-hero-terminal{grid-template-columns:minmax(0,1fr);gap:28px}.az-hero-steps li{grid-template-columns:28px minmax(54px,auto) minmax(0,1fr)}}
@media(prefers-reduced-motion:reduce){.az-hero-terminal *{scroll-behavior:auto!important;transition:none!important;animation:none!important}}
`;
