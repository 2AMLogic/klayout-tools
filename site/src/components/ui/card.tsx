import * as React from "react";
import { cn } from "@/lib/utils";

/**
 * Crisp Teenage-Engineering instrument `Card` primitives (2-4px bezel, zero blur).
 */
function Card({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={cn(
        "flex flex-col overflow-hidden rounded-[3px] border border-border bg-panel text-fog",
        className,
      )}
      {...props}
    />
  );
}

function CardContent({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("flex flex-col gap-1.5 px-3 pt-2.5 pb-3", className)} {...props} />;
}

function CardTitle({ className, ...props }: React.HTMLAttributes<HTMLHeadingElement>) {
  return (
    <h2
      className={cn("font-mono text-[0.9rem] font-semibold leading-tight break-words text-fog", className)}
      {...props}
    />
  );
}

function CardDescription({ className, ...props }: React.HTMLAttributes<HTMLParagraphElement>) {
  return (
    <p
      className={cn(
        "line-clamp-2 text-[0.78rem] leading-snug text-fog-dim [display:-webkit-box] [-webkit-box-orient:vertical]",
        className,
      )}
      {...props}
    />
  );
}

export { Card, CardContent, CardTitle, CardDescription };
