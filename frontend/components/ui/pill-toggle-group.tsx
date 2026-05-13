"use client";

import { cn } from "@/lib/cn";

export function PillToggleGroup<T extends string>({
  options,
  value,
  onChange,
  className,
  "aria-label": ariaLabel,
}: {
  options: readonly { value: T; label: string }[];
  value: T;
  onChange: (v: T) => void;
  className?: string;
  "aria-label"?: string;
}) {
  return (
    <div
      className={cn("flex flex-wrap gap-2", className)}
      role="group"
      aria-label={ariaLabel}
    >
      {options.map((o) => {
        const active = value === o.value;
        return (
          <button
            key={o.value}
            type="button"
            onClick={() => onChange(o.value)}
            className={cn(
              "rounded-xl px-3 py-2 text-xs font-semibold tracking-tight transition-all duration-200 active:scale-[0.97]",
              active
                ? "bg-[var(--accent-muted)] text-[var(--accent)] ring-1 ring-[var(--accent)]/45 shadow-[0_0_22px_-8px_var(--accent-glow)]"
                : "bg-[var(--surface-elevated)] text-zinc-500 hover:bg-[var(--surface-hover)] hover:text-zinc-200",
            )}
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}
