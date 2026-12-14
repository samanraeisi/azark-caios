import React from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { cn } from "@/lib/ui/cn";

export interface SurfaceCardProps extends React.HTMLAttributes<HTMLDivElement> {
  variant?: "default" | "elevated" | "subtle";
  padding?: "none" | "sm" | "md" | "lg";
}

/**
 * Editorial dark surface container with crisp 1px border discipline.
 */
export function SurfaceCard({
  variant = "default",
  padding = "md",
  className,
  children,
  ...props
}: SurfaceCardProps) {
  const variantClasses = {
    default: "bg-surface border border-border-subtle",
    elevated: "bg-surface-elevated border border-border-strong",
    subtle: "bg-surface-subtle border border-border-subtle",
  }[variant];

  const paddingClasses = {
    none: "",
    sm: "p-3",
    md: "p-4",
    lg: "p-5",
  }[padding];

  return (
    <div
      className={cn("rounded-md transition-colors", variantClasses, paddingClasses, className)}
      {...props}
    >
      {children}
    </div>
  );
}

export interface ActionButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "primary" | "secondary" | "ghost" | "danger";
  size?: "sm" | "md";
}

/**
 * Standardized accessible button primitive.
 */
export function ActionButton({
  variant = "secondary",
  size = "md",
  className,
  children,
  ...props
}: ActionButtonProps) {
  const variantClasses = {
    primary: "azark-action-primary",
    secondary:
      "bg-surface-elevated text-ink-primary border border-border-strong hover:bg-zinc-800/80",
    ghost:
      "bg-transparent text-ink-secondary border border-transparent hover:text-ink-primary hover:bg-surface-elevated/70",
    danger:
      "bg-rose-accent/15 text-rose-accent border border-rose-accent/40 hover:bg-rose-accent/25",
  }[variant];

  const sizeClasses = {
    sm: "px-2.5 py-1.5 text-xs rounded-lg gap-1.5",
    md: "px-3.5 py-2 text-xs gap-2",
  }[size];

  return (
    <button
      className={cn(
        "inline-flex items-center justify-center font-medium transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed",
        variantClasses,
        sizeClasses,
        className
      )}
      {...props}
    >
      {children}
    </button>
  );
}

export type StatusTone = "emerald" | "amber" | "rose" | "cyan" | "neutral";

export interface StatusBadgeProps {
  tone?: StatusTone;
  dot?: boolean;
  children: React.ReactNode;
  className?: string;
}

/**
 * Compact semantic status pill with optional indicator dot and tabular numerals.
 */
export function StatusBadge({
  tone = "neutral",
  dot = false,
  children,
  className,
}: StatusBadgeProps) {
  const toneStyles: Record<StatusTone, { wrapper: string; dot: string }> = {
    emerald: {
      wrapper: "bg-emerald-accent/10 text-emerald-accent border-emerald-accent/30",
      dot: "bg-emerald-accent",
    },
    amber: {
      wrapper: "bg-amber-accent/10 text-amber-accent border-amber-accent/30",
      dot: "bg-amber-accent",
    },
    rose: {
      wrapper: "bg-rose-accent/10 text-rose-accent border-rose-accent/30",
      dot: "bg-rose-accent",
    },
    cyan: {
      wrapper: "bg-cyan-accent/10 text-cyan-accent border-cyan-accent/30",
      dot: "bg-cyan-accent",
    },
    neutral: {
      wrapper: "bg-surface-elevated text-ink-secondary border-border-strong",
      dot: "bg-ink-muted",
    },
  };

  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md border text-[11px] font-mono font-medium tabular-nums",
        toneStyles[tone].wrapper,
        className
      )}
    >
      {dot && <span className={cn("w-1.5 h-1.5 rounded-full shrink-0", toneStyles[tone].dot)} />}
      {children}
    </span>
  );
}

export interface SectionHeaderProps {
  title: string;
  subtitle?: string;
  icon?: React.ReactNode;
  actions?: React.ReactNode;
  className?: string;
}

/**
 * Consistent section title bar for studio consoles and drawers.
 */
export function SectionHeader({
  title,
  subtitle,
  icon,
  actions,
  className,
}: SectionHeaderProps) {
  return (
    <div className={cn("flex flex-wrap items-center justify-between gap-3", className)}>
      <div className="flex items-center gap-2.5 min-w-0">
        {icon && <div className="shrink-0 text-emerald-accent">{icon}</div>}
        <div className="min-w-0">
          <h2 className="text-sm font-semibold tracking-tight text-ink-primary truncate">{title}</h2>
          {subtitle && <p className="text-xs text-ink-secondary truncate">{subtitle}</p>}
        </div>
      </div>
      {actions && <div className="flex items-center gap-2 shrink-0">{actions}</div>}
    </div>
  );
}

export interface InlineAlertProps {
  message: string;
  onRetry?: () => void;
  className?: string;
}

/**
 * Accessible alert banner with optional retry trigger.
 */
export function InlineAlert({ message, onRetry, className }: InlineAlertProps) {
  return (
    <div
      role="alert"
      className={cn(
        "p-3.5 rounded-md bg-rose-accent/10 border border-rose-accent/30 text-rose-accent text-xs flex items-center justify-between gap-3",
        className
      )}
    >
      <div className="flex items-center gap-2 min-w-0">
        <AlertTriangle className="w-4 h-4 shrink-0" />
        <span className="min-w-0 break-words leading-5">{message}</span>
      </div>
      {onRetry && (
        <ActionButton variant="danger" size="sm" onClick={onRetry} className="shrink-0 font-mono">
          <RefreshCw className="w-3 h-3" />
          Retry
        </ActionButton>
      )}
    </div>
  );
}

export interface EmptyPlaceholderProps {
  icon?: React.ReactNode;
  title: string;
  description?: string;
  action?: React.ReactNode;
  className?: string;
}

/**
 * Calm empty state container for modules and lists.
 */
export function EmptyPlaceholder({
  icon,
  title,
  description,
  action,
  className,
}: EmptyPlaceholderProps) {
  return (
    <div
      className={cn(
        "p-6 rounded-md border border-dashed border-border-strong bg-surface-subtle/60 flex flex-col items-center justify-center text-center gap-2",
        className
      )}
    >
      {icon && <div className="text-ink-muted mb-1">{icon}</div>}
      <p className="text-xs font-medium text-ink-primary">{title}</p>
      {description && <p className="text-xs text-ink-secondary max-w-sm">{description}</p>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  );
}
