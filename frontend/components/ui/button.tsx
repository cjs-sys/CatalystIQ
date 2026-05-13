import { cn } from "@/lib/cn";
import { forwardRef, type ButtonHTMLAttributes } from "react";

export type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost" | "outline" | "danger";
  size?: "sm" | "md" | "lg";
};

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { className, variant = "secondary", size = "md", type = "button", ...props },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      className={cn(
        "inline-flex items-center justify-center gap-2 font-semibold tracking-tight transition-all duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)] disabled:pointer-events-none disabled:opacity-45",
        size === "sm" && "rounded-lg px-3 py-1.5 text-xs",
        size === "md" && "rounded-xl px-4 py-2.5 text-sm",
        size === "lg" && "rounded-xl px-5 py-3 text-sm",
        variant === "primary" &&
          "bg-gradient-to-r from-[var(--accent)] to-[var(--accent-2)] text-[var(--accent-foreground)] shadow-lg shadow-[var(--accent-glow)] hover:brightness-110 active:scale-[0.99]",
        variant === "secondary" &&
          "border border-[var(--border-strong)] bg-[var(--surface-elevated)] text-[var(--foreground)] hover:border-[var(--border-hover)] hover:bg-[var(--surface-hover)] active:scale-[0.99]",
        variant === "outline" &&
          "border border-[var(--border)] bg-transparent text-zinc-300 hover:border-[var(--border-hover)] hover:bg-[var(--surface-hover)] hover:text-white",
        variant === "ghost" &&
          "text-zinc-400 hover:bg-[var(--surface-hover)] hover:text-white",
        variant === "danger" &&
          "border border-red-500/35 bg-red-950/25 text-red-100 hover:bg-red-950/40",
        className,
      )}
      {...props}
    />
  );
});
