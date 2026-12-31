import * as React from "react";
import { cn } from "./cn";

export function Input({ className, ...props }: React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      className={cn(
        "h-8 w-full rounded-md border border-[var(--border)] bg-[var(--bg)] px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-[var(--border)] disabled:opacity-50",
        className,
      )}
      {...props}
    />
  );
}

export function Textarea({ className, ...props }: React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return (
    <textarea
      className={cn(
        "min-h-20 w-full rounded-md border border-[var(--border)] bg-[var(--bg)] px-2 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-[var(--border)]",
        className,
      )}
      {...props}
    />
  );
}

export function Select({ className, children, ...props }: React.SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select
      className={cn(
        "h-8 w-full rounded-md border border-[var(--border)] bg-[var(--bg)] px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-[var(--border)]",
        className,
      )}
      {...props}
    >
      {children}
    </select>
  );
}

export function Label({ className, ...props }: React.LabelHTMLAttributes<HTMLLabelElement>) {
  return <label className={cn("text-xs font-medium text-[var(--muted-fg)]", className)} {...props} />;
}

export function Field({
  label,
  error,
  hint,
  children,
  className,
}: {
  label: string;
  error?: string;
  hint?: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("flex flex-col gap-1", className)}>
      <Label>{label}</Label>
      {children}
      {hint && !error && <p className="text-xs text-[var(--muted-fg)]">{hint}</p>}
      {error && <p className="text-xs text-[var(--destructive)]">{error}</p>}
    </div>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("animate-pulse rounded bg-[var(--muted)]", className)} />;
}

export function Empty({ title, description }: { title: string; description?: string }) {
  return (
    <div className="flex flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-[var(--border)] p-8 text-center">
      <p className="text-sm font-medium">{title}</p>
      {description && <p className="text-xs text-[var(--muted-fg)]">{description}</p>}
    </div>
  );
}

export function Alert({
  tone = "default",
  title,
  children,
  className,
}: {
  tone?: "default" | "destructive" | "warning" | "success";
  title?: string;
  children?: React.ReactNode;
  className?: string;
}) {
  const tones = {
    default: "border-[var(--border)] bg-[var(--muted)]",
    destructive: "border-[var(--destructive)]/40 bg-[var(--destructive)]/10 text-[var(--destructive)]",
    warning: "border-[var(--warning)]/40 bg-[var(--warning)]/10 text-[var(--warning)]",
    success: "border-[var(--success)]/40 bg-[var(--success)]/10 text-[var(--success)]",
  };
  return (
    <div role="alert" className={cn("rounded-md border px-3 py-2 text-sm", tones[tone], className)}>
      {title && <p className="font-medium">{title}</p>}
      {children && <div className="text-xs opacity-90">{children}</div>}
    </div>
  );
}

export function Sheet({
  open,
  onOpenChange,
  title,
  children,
  side = "right",
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  title: string;
  children: React.ReactNode;
  side?: "right" | "left";
}) {
  React.useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onOpenChange(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onOpenChange]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex" role="dialog" aria-modal="true" aria-label={title}>
      <div className="flex-1 bg-black/40" onClick={() => onOpenChange(false)} />
      <div
        className={cn(
          "flex h-full w-full max-w-xl flex-col overflow-auto border-l border-[var(--border)] bg-[var(--card)] shadow-xl",
          side === "left" && "border-r border-l-0",
        )}
      >
        <div className="flex items-center justify-between border-b border-[var(--border)] px-4 py-3">
          <h2 className="text-sm font-semibold">{title}</h2>
          <button className="text-xs text-[var(--muted-fg)] hover:underline" onClick={() => onOpenChange(false)}>
            关闭
          </button>
        </div>
        <div className="flex-1 overflow-auto p-4">{children}</div>
      </div>
    </div>
  );
}

export function AlertDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel = "确认",
  onConfirm,
  destructive,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  title: string;
  description?: React.ReactNode;
  confirmLabel?: string;
  onConfirm: () => void;
  destructive?: boolean;
}) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40" role="alertdialog" aria-modal="true" aria-label={title}>
      <div className="w-full max-w-md rounded-lg border border-[var(--border)] bg-[var(--card)] p-4 shadow-xl">
        <h2 className="text-sm font-semibold">{title}</h2>
        {description && <div className="mt-2 text-sm text-[var(--muted-fg)]">{description}</div>}
        <div className="mt-4 flex justify-end gap-2">
          <button className="h-8 rounded-md px-3 text-sm hover:bg-[var(--muted)]" onClick={() => onOpenChange(false)}>
            取消
          </button>
          <button
            className={cn(
              "h-8 rounded-md px-3 text-sm text-white",
              destructive ? "bg-[var(--destructive)]" : "bg-[var(--primary)] text-[var(--primary-fg)]",
            )}
            onClick={onConfirm}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

export function Tabs({
  value,
  onValueChange,
  items,
}: {
  value: string;
  onValueChange: (v: string) => void;
  items: { value: string; label: string }[];
}) {
  return (
    <div className="flex gap-1 border-b border-[var(--border)]" role="tablist">
      {items.map((item) => (
        <button
          key={item.value}
          role="tab"
          aria-selected={value === item.value}
          className={cn(
            "border-b-2 px-3 py-1.5 text-sm",
            value === item.value
              ? "border-[var(--primary)] font-medium"
              : "border-transparent text-[var(--muted-fg)] hover:text-[var(--fg)]",
          )}
          onClick={() => onValueChange(item.value)}
        >
          {item.label}
        </button>
      ))}
    </div>
  );
}
