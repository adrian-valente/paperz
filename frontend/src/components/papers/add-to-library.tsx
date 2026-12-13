/**
 * "Add to library" (`POST /api/v1/papers/{paper_id}/library`): the primary button of a paper
 * that is not in the library — the reference page's action row and the graph sheet's reference
 * node. It fires once (the button disables while the request is in flight, so pressing it twice
 * never double-submits), and a failure shows inline under the button. On success the response's
 * detail is already in the query cache (`useAddToLibrary`), so the page switches to the library
 * paper view in place; `onAdded` fires for the caller's toast.
 */

import { PlusIcon } from "lucide-react";

import { PRIMARY_BUTTON } from "@/components/papers/paper-ui";
import { useAddToLibrary } from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function AddToLibraryButton({
  paperId,
  onAdded,
  className,
  size = "default",
}: {
  paperId: string;
  /** Called once the server answered (the paper is in the library). */
  onAdded?: () => void;
  className?: string;
  size?: "default" | "sm";
}) {
  const mutation = useAddToLibrary(paperId);
  const submit = () => {
    if (mutation.isPending) return;
    void mutation.mutateAsync().then(
      () => onAdded?.(),
      () => undefined, // the error shows inline (`mutation.error`)
    );
  };
  return (
    <span className="flex flex-col items-start gap-1.5">
      <Button
        type="button"
        className={cn(PRIMARY_BUTTON, className)}
        size={size}
        onClick={submit}
        disabled={mutation.isPending}
        title="Add this paper to your library: it is processed like a paper you add"
      >
        <PlusIcon aria-hidden />
        {mutation.isPending ? "Adding…" : "Add to library"}
      </Button>
      {mutation.isError && (
        <p role="alert" className="text-[0.8125rem] text-danger">
          {mutation.error.message}
        </p>
      )}
    </span>
  );
}
