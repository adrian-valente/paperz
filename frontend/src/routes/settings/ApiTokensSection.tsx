/**
 * Personal API tokens (settings, "You"). Tokens are used as `Bearer` tokens by the browser
 * extension and the live .bib URLs (design §13). The full token is returned once, right after
 * creation, and is only ever shown in the callout — the list stores just a prefix. Revoking asks
 * for confirmation first.
 */

import { Check, Copy, Plus } from "lucide-react";
import { useState, type FormEvent } from "react";

import type { ApiTokenCreated, ApiTokenMeta } from "@/api/auth-api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useCreateToken, useRevokeToken, useTokens } from "@/lib/auth";
import { formatDay, relativeTime } from "@/routes/settings/settings-format";
import { ConfirmDialog, PanelError, PanelList, PanelNote, ShowOnceCallout } from "@/routes/settings/settings-ui";

function TokenRow({ token, onRevoke }: { token: ApiTokenMeta; onRevoke: () => void }) {
  return (
    <li className="flex min-h-14 items-center gap-3 py-2">
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="truncate text-[0.875rem] font-[560] text-ink">{token.name}</span>
        <span className="truncate text-xs text-ink-2">
          <span className="font-mono">{token.prefix}…</span> · created {formatDay(token.created_at)} ·{" "}
          {token.last_used_at === null ? "never used" : `last used ${relativeTime(token.last_used_at)}`}
        </span>
      </div>
      <Button type="button" variant="outline" size="sm" className="h-7" onClick={onRevoke}>
        Revoke
      </Button>
    </li>
  );
}

/** The quiet "Connect an agent" block: the MCP endpoint of this paperz, with a copy button, the
 * Bearer-header line, the host-name note, and a pointer to the README's agent setup. */
function ConnectAgentHint() {
  const mcpUrl = `${window.location.origin}/api/v1/mcp`;
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(mcpUrl);
      setCopied(true);
    } catch {
      // Clipboard may be unavailable (permissions, non-secure context); the URL stays selectable.
    }
  };
  return (
    <div role="group" aria-label="Connect an agent" className="flex flex-col gap-2 rounded-sm bg-surface-2 px-3.5 py-3">
      <p className="text-[0.8125rem] font-[560] text-ink">Connect an agent</p>
      <p className="text-xs leading-[18px] text-ink-2">
        Agents (Mistral Vibe, Claude Desktop) read your library through the MCP server at this URL,
        with one of your tokens as{" "}
        <code className="rounded-xs bg-surface px-1 py-px font-mono text-[0.75rem] whitespace-nowrap text-ink">
          Authorization: Bearer …
        </code>
        . If paperz runs on another host name, that host must be listed in{" "}
        <code className="rounded-xs bg-surface px-1 py-px font-mono text-[0.75rem] whitespace-nowrap text-ink">
          PAPERZ_MCP_ALLOWED_HOSTS
        </code>
        .
      </p>
      <div className="flex items-center gap-2">
        <Input
          readOnly
          aria-label="MCP server URL"
          value={mcpUrl}
          className="h-8 bg-surface font-mono text-xs dark:bg-surface"
          onFocus={(event) => event.target.select()}
        />
        <Button type="button" variant="outline" size="sm" onClick={() => void copy()}>
          {copied ? <Check aria-hidden /> : <Copy aria-hidden />}
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
      <p className="text-xs text-ink-2">Config snippets: see “Use paperz from an agent” in the README.</p>
    </div>
  );
}

export function ApiTokensSection() {
  const tokens = useTokens();
  const createToken = useCreateToken();
  const revokeToken = useRevokeToken();

  const [createOpen, setCreateOpen] = useState(false);
  const [name, setName] = useState("");
  const [created, setCreated] = useState<ApiTokenCreated | null>(null);
  const [createError, setCreateError] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<ApiTokenMeta | null>(null);
  const [revokeError, setRevokeError] = useState<string | null>(null);

  const onCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setCreateError(null);
    try {
      const token = await createToken.mutateAsync({ name: name.trim() });
      setCreated(token);
      setName("");
      setCreateOpen(false);
    } catch (cause) {
      setCreateError(cause instanceof Error ? cause.message : "Could not create the token.");
    }
  };

  const onRevoke = async () => {
    if (revoking === null) return;
    setRevokeError(null);
    try {
      await revokeToken.mutateAsync(revoking.id);
      if (created?.id === revoking.id) setCreated(null);
      setRevoking(null);
    } catch (cause) {
      setRevokeError(cause instanceof Error ? cause.message : "Could not revoke the token.");
    }
  };

  const list = tokens.data ?? [];

  return (
    <div className="flex flex-col gap-4">
      <PanelNote>
        Personal tokens for the browser extension and live .bib URLs, sent as{" "}
        <code className="rounded-xs bg-surface-2 px-1 py-px font-mono text-[0.75rem] whitespace-nowrap text-ink">
          Authorization: Bearer …
        </code>
      </PanelNote>

      {created !== null && (
        <ShowOnceCallout
          title={`Copy your new token “${created.name}” now: it is shown only once`}
          value={created.token}
          valueLabel="New API token"
        />
      )}

      {tokens.isPending ? (
        <div role="status" aria-label="Loading tokens" className="h-14 rounded-sm bg-surface-2 motion-safe:animate-pulse" />
      ) : tokens.isError ? (
        <PanelError
          message={tokens.error instanceof Error ? tokens.error.message : "Could not load tokens."}
          onRetry={() => void tokens.refetch()}
        />
      ) : list.length === 0 ? (
        <PanelNote className="text-ink">No tokens yet. Create one for the browser extension or a script.</PanelNote>
      ) : (
        <PanelList label="API tokens">
          {list.map((token) => (
            <TokenRow
              key={token.id}
              token={token}
              onRevoke={() => {
                setRevokeError(null);
                setRevoking(token);
              }}
            />
          ))}
        </PanelList>
      )}

      <ConnectAgentHint />

      <div>
        <Button type="button" variant="outline" size="sm" onClick={() => setCreateOpen(true)}>
          <Plus aria-hidden />
          New token
        </Button>
      </div>

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="bg-popover sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Create API token</DialogTitle>
            <DialogDescription>
              The token is shown once after creation. Give it a name you will recognise.
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={onCreate} className="flex flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="token-name">Name</Label>
              <Input
                id="token-name"
                required
                placeholder="e.g. browser extension"
                value={name}
                aria-invalid={createError !== null ? true : undefined}
                aria-describedby={createError !== null ? "token-name-error" : undefined}
                onChange={(event) => setName(event.target.value)}
              />
              {createError !== null && (
                <p id="token-name-error" role="alert" className="text-[0.8125rem] text-danger">
                  {createError}
                </p>
              )}
            </div>
            <DialogFooter>
              <Button type="submit" disabled={createToken.isPending}>
                {createToken.isPending ? "Creating…" : "Create token"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(open) => {
          if (!open) setRevoking(null);
        }}
        title={`Revoke “${revoking?.name ?? ""}”?`}
        description="The browser extension, scripts and .bib URLs using this token stop working at once. This cannot be undone."
        confirmLabel="Revoke token"
        pending={revokeToken.isPending}
        error={revokeError}
        onConfirm={() => void onRevoke()}
      />
    </div>
  );
}
