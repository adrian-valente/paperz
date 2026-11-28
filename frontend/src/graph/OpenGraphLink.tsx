/**
 * "Open graph" link for the paper page (design §9.2): jumps to `/graph` centered on this paper
 * (ego scope, 1 hop). T24 owns this component; T23 places it on the paper page.
 */

import { Link } from "@tanstack/react-router";
import { Network } from "lucide-react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function OpenGraphLink({
  paperId,
  hops = 1,
  className,
}: {
  paperId: string;
  hops?: 1 | 2;
  className?: string;
}) {
  return (
    <Button variant="outline" size="sm" asChild className={cn(className)}>
      <Link to="/graph" search={{ center: paperId, hops }}>
        <Network aria-hidden />
        Open graph
      </Link>
    </Button>
  );
}
