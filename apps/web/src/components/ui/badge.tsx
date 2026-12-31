import * as React from "react";
import { cn } from "./cn";

type Tone = "default" | "success" | "warning" | "destructive" | "muted" | "outline";

const tones: Record<Tone, string> = {
  default: "bg-[var(--primary)] text-[var(--primary-fg)]",
  success: "bg-[var(--success)]/15 text-[var(--success)]",
  warning: "bg-[var(--warning)]/15 text-[var(--warning)]",
  destructive: "bg-[var(--destructive)]/15 text-[var(--destructive)]",
  muted: "bg-[var(--muted)] text-[var(--muted-fg)]",
  outline: "border border-[var(--border)] text-[var(--fg)]",
};

export function Badge({
  className,
  tone = "default",
  children,
  ...props
}: React.HTMLAttributes<HTMLSpanElement> & { tone?: Tone }) {
  return (
    <span
      className={cn("inline-flex items-center rounded px-1.5 py-0.5 text-xs font-medium", tones[tone], className)}
      {...props}
    >
      {children}
    </span>
  );
}
