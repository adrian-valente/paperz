/**
 * Per-paper PDF upload (needs-PDF page rows and available on the paper page): multipart
 * `POST /api/v1/papers/{id}/pdf`. Shows progress while the request is in flight, a success
 * note when the paper resumes processing, and the API's error message on failure. The fetch
 * API has no upload-progress events, so the progress bar is indeterminate while uploading.
 */

import { useRef, useState } from "react";
import { UploadIcon } from "lucide-react";

import { useUploadPdf } from "@/components/papers/use-papers";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

export type PdfUploadPhase = "idle" | "uploading" | "success" | "error";

export function PdfUpload({ paperId, className }: { paperId: string; className?: string }) {
  const upload = useUploadPdf(paperId);
  const [fileName, setFileName] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const phase: PdfUploadPhase = upload.isPending
    ? "uploading"
    : upload.isSuccess
      ? "success"
      : upload.isError
        ? "error"
        : "idle";

  const onFileChosen = (file: File | undefined) => {
    if (file == null) return;
    setFileName(file.name);
    upload.reset();
    upload.mutate(file);
  };

  return (
    <div className={cn("flex flex-col gap-2", className)}>
      <div className="flex items-center gap-2">
        <Input
          ref={inputRef}
          type="file"
          accept="application/pdf,.pdf"
          className="w-auto max-w-64"
          aria-label="Choose a PDF file"
          disabled={phase === "uploading"}
          onChange={(event) => {
            onFileChosen(event.target.files?.[0]);
            // Allow choosing the same file again after a failure.
            event.target.value = "";
          }}
        />
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={phase === "uploading"}
          onClick={() => inputRef.current?.click()}
        >
          <UploadIcon className="size-3.5" aria-hidden />
          {phase === "uploading" ? "Uploading…" : "Upload PDF"}
        </Button>
      </div>
      {phase === "uploading" && (
        <div className="flex flex-col gap-1">
          <div
            role="progressbar"
            aria-label="PDF upload progress"
            aria-valuemin={0}
            aria-valuemax={100}
            className="h-1.5 w-full overflow-hidden rounded-full bg-muted"
          >
            <div className="h-full w-1/3 animate-pulse rounded-full bg-primary" />
          </div>
          <p className="text-xs text-muted-foreground">
            Uploading {fileName ?? "PDF"}…
          </p>
        </div>
      )}
      {phase === "success" && (
        <p className="text-xs text-green-700 dark:text-green-400">
          {fileName ?? "PDF"} uploaded — the paper resumes processing.
        </p>
      )}
      {phase === "error" && (
        <Alert variant="destructive">
          <AlertDescription>
            Upload failed{fileName != null ? ` for ${fileName}` : ""}: {upload.error?.message}
          </AlertDescription>
        </Alert>
      )}
      {phase === "idle" && <Label className="text-xs font-normal text-muted-foreground">Attach the publisher or author PDF.</Label>}
    </div>
  );
}
