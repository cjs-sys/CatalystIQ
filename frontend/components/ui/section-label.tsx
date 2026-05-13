import { cn } from "@/lib/cn";
import type { ReactNode } from "react";

export function SectionLabel({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <p
      className={cn(
        "text-[11px] font-semibold uppercase tracking-[0.16em] text-zinc-500",
        className,
      )}
    >
      {children}
    </p>
  );
}
