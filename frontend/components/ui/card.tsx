import { cn } from "@/lib/cn";
import type { HTMLAttributes } from "react";

export type CardProps = HTMLAttributes<HTMLDivElement> & {
  variant?: "default" | "muted" | "inset";
  interactive?: boolean;
};

export function Card({
  className,
  variant = "default",
  interactive = false,
  ...props
}: CardProps) {
  return (
    <div
      className={cn(
        "relative overflow-hidden rounded-2xl border p-6",
        variant === "default" &&
          "border-[var(--border)] bg-[var(--surface)] shadow-[var(--shadow-card)] backdrop-blur-xl",
        variant === "muted" &&
          "border-[var(--border)] bg-[var(--surface-muted)] backdrop-blur-md",
        variant === "inset" &&
          "border-[var(--border)] bg-black/30 backdrop-blur-sm",
        interactive &&
          "transition-all duration-300 hover:-translate-y-0.5 hover:border-[var(--border-hover)] hover:shadow-[var(--shadow-card-hover)]",
        className,
      )}
      {...props}
    />
  );
}
