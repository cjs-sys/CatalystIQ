import { cn } from "@/lib/cn";
import type { InputHTMLAttributes } from "react";

export type InputProps = InputHTMLAttributes<HTMLInputElement>;

export function Input({ className, ...props }: InputProps) {
  return (
    <input
      className={cn(
        "w-full rounded-xl border border-[var(--border-strong)] bg-black/35 px-3.5 py-2.5 text-sm text-[var(--foreground)] shadow-inner shadow-black/25 placeholder:text-zinc-600 transition-colors focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--ring)]/35",
        className,
      )}
      {...props}
    />
  );
}
