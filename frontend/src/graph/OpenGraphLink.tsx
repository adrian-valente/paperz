/**
 * The paper page's Graph action (design §9.2; A2, slide 04): jumps to `/graph` centered on this
 * paper (ego scope, 1 hop). It reads "Graph" with the sidebar's graph icon and is named "Graph of
 * this paper" for assistive technology (the sidebar's Graph is the whole library's).
 */

import { Link } from "@tanstack/react-router";
import { Waypoints } from "lucide-react";

import { Button } from "@/components/ui/button";
import { preloadCytoscapeAdapter } from "@/graph/load-adapter";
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
      <Link
        to="/graph"
        search={{ center: paperId, hops }}
        // Fetch the graph's Cytoscape chunk as soon as the user shows intent.
        onPointerEnter={preloadCytoscapeAdapter}
        onFocus={preloadCytoscapeAdapter}
        aria-label="Graph of this paper"
      >
        <Waypoints aria-hidden />
        Graph
      </Link>
    </Button>
  );
}
