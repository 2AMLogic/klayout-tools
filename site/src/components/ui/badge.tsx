import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

/**
 * Crisp hardware-instrument `Badge` primitive aligned to the 11-token 2AM palette.
 */
const badgeVariants = cva(
  "inline-flex items-center gap-1 rounded-[3px] border px-1.5 py-0.5 font-mono text-[0.68rem] font-semibold tracking-wide",
  {
    variants: {
      variant: {
        default: "border-border bg-night text-fog",
        outline: "border-fog-dim/60 text-fog-dim",
        ok: "border-[#2aa8b0]/70 bg-[#3ee0e8]/15 text-[#3ee0e8]",
        partial: "border-[#cc7d1a]/70 bg-[#ffa028]/15 text-[#ffa028]",
        "no-artifacts": "border-border bg-night text-fog-dim",
        "in-design": "border-[#2aa8b0]/70 bg-[#3ee0e8]/15 text-[#3ee0e8]",
        warn: "border-red/80 bg-red/10 text-red",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}

export { Badge, badgeVariants };
