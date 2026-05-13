import { cn } from "@/lib/cn";
import type { HTMLAttributes } from "react";

export type BadgeProps = HTMLAttributes<HTMLSpanElement> & {
  tone?: "neutral" | "accent" | "success" | "warning" | "danger";
};

const tones: Record<NonNullable<BadgeProps["tone"]>, string> = {
  neutral: "bg-zinc-800/80 text-zinc-300 ring-zinc-600/60",
  accent: "bg-[var(--accent-muted)] text-[var(--accent)] ring-[var(--accent)]/35",
  success: "bg-emerald-500/12 text-emerald-300 ring-emerald-500/35",
  warning: "bg-amber-500/12 text-amber-200 ring-amber-500/35",
  danger: "bg-rose-500/12 text-rose-200 ring-rose-500/35",
};

export function Badge({
  className,
  tone = "neutral",
  ...props
}: BadgeProps) {
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-md px-2 py-1 text-[10px] font-semibold uppercase tracking-wide ring-1 ring-inset",
        tones[tone],
        className,
      )}
      {...props}
    />
  );
}
