/**
 * A10 step track (slide 10): the running item's five steps as five thin bars, the finished ones
 * green, the current one partly filled (the analyze sub-step's share) and named in ink. The
 * fill moves with `transform: scaleX` only.
 */

import { currentStepFill, PIPELINE_STEPS, stepIndex } from "@/components/queue/step-track";
import { cn } from "@/lib/utils";

export function StepTrack({ step, substep }: { step: string | null | undefined; substep: string | null }) {
  const current = stepIndex(step);
  const fill = currentStepFill(step, substep);
  return (
    <ol aria-label="Pipeline steps" className="mt-3.5 grid grid-cols-5 gap-1.5">
      {PIPELINE_STEPS.map(({ key, label }, index) => {
        const state = current < 0 ? "todo" : index < current ? "done" : index === current ? "current" : "todo";
        return (
          <li
            key={key}
            aria-current={state === "current" ? "step" : undefined}
            className={cn(
              "flex min-w-0 flex-col gap-1.5 text-xs",
              state === "current" ? "font-[560] text-ink" : "text-ink-2",
            )}
          >
            <span
              aria-hidden
              className={cn(
                "relative block h-1 overflow-hidden rounded-[2px]",
                state === "done" ? "bg-primary" : state === "current" ? "bg-accent-soft" : "bg-surface-sunk",
              )}
            >
              {state === "current" && (
                <span
                  className="absolute inset-0 origin-left rounded-[2px] bg-primary transition-transform duration-(--duration-unfold) ease-out"
                  style={{ transform: `scaleX(${fill})` }}
                />
              )}
            </span>
            <span className="truncate">
              {label}
              <span className="sr-only">
                {state === "done" ? ", done" : state === "current" ? ", in progress" : ", to do"}
              </span>
            </span>
          </li>
        );
      })}
    </ol>
  );
}
