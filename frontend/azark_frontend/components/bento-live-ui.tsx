import type { ReactNode } from "react";

export interface BentoPillar {
  title: string;
  description: string;
  label?: string;
  icon?: ReactNode;
}

export interface BentoLiveUiProps {
  eyebrow: string;
  title: ReactNode;
  lede: string;
  items: BentoPillar[];
}

export function BentoLiveUi({ eyebrow, title, lede, items }: BentoLiveUiProps) {
  return (
    <section className="az-bento" aria-labelledby="az-bento-title">
      <style>{styles}</style>
      <header className="az-bento-heading">
        <div>
          <p className="az-bento-eyebrow">{eyebrow}</p>
          <h2 id="az-bento-title">{title}</h2>
        </div>
        <p className="az-bento-lede">{lede}</p>
      </header>
      <div className="az-bento-grid">
        {items.map((item, index) => (
          <article className="az-bento-card" key={item.title}>
            <div className="az-bento-card-head">
              <span className="az-bento-icon" aria-hidden="true">{item.icon ?? "◇"}</span>
              <span className="az-bento-index">{item.label ?? `0${index + 1}`}</span>
            </div>
            <h3>{item.title}</h3>
            <p>{item.description}</p>
          </article>
        ))}
      </div>
      <p className="az-bento-note">Architecture overview · No live telemetry shown</p>
    </section>
  );
}

const styles = `
.az-bento,.az-bento *{box-sizing:border-box}
.az-bento{padding:clamp(48px,7vw,88px) clamp(16px,4vw,48px);color:var(--text-primary);background:var(--bg-surface-subtle);border-block:1px solid var(--border-subtle)}
.az-bento-heading,.az-bento-grid{max-width:80rem;margin-inline:auto}
.az-bento-heading{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(240px,.8fr);align-items:end;gap:32px;margin-block-end:32px}
.az-bento-eyebrow{margin:0 0 12px;color:var(--text-muted);font:600 .72rem/1.4 var(--font-mono,ui-monospace,monospace);letter-spacing:.08em;text-transform:uppercase}
.az-bento-heading h2{margin:0;color:var(--text-primary);font-size:clamp(1.75rem,4vw,3rem);line-height:1.12;letter-spacing:-.035em;text-wrap:balance}
.az-bento-lede{max-width:36rem;margin:0;color:var(--text-secondary);line-height:1.65}
.az-bento-grid{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:12px}
.az-bento-card{grid-column:span 2;min-width:0;padding:20px;border:1px solid var(--border-subtle);border-radius:14px;background:var(--bg-surface)}
.az-bento-card:nth-child(-n+2){grid-column:span 3}
.az-bento-card-head{display:flex;align-items:center;justify-content:space-between;gap:12px}
.az-bento-icon{display:grid;width:36px;height:36px;place-items:center;border:1px solid var(--border-subtle);border-radius:10px;color:var(--accent-primary);background:var(--bg-surface-elevated);font-size:1.1rem}
.az-bento-index{color:var(--text-muted);font:500 .7rem/1.4 var(--font-mono,ui-monospace,monospace)}
.az-bento-card h3{margin:22px 0 8px;color:var(--text-primary);font-size:1.05rem;line-height:1.3}
.az-bento-card p{margin:0;color:var(--text-secondary);font-size:.9rem;line-height:1.6}
.az-bento-note{max-width:80rem;margin:16px auto 0;color:var(--text-muted);font:500 .68rem/1.5 var(--font-mono,ui-monospace,monospace)}
@media(max-width:760px){.az-bento-heading{grid-template-columns:minmax(0,1fr);gap:12px}.az-bento-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.az-bento-card,.az-bento-card:nth-child(-n+2){grid-column:span 1}}
@media(max-width:480px){.az-bento-grid{grid-template-columns:minmax(0,1fr)}}
@media(prefers-reduced-motion:reduce){.az-bento *{transition:none!important;animation:none!important}}
`;
