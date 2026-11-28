/**
 * Personal API tokens tab. Tokens are used as `Bearer` tokens by the browser extension and the
 * live .bib URLs (design §13). The full token is returned once, right after creation, and is
 * only ever shown in this dialog — the list stores just a prefix.
 */

import { useState, type FormEvent } from "react";

import type { ApiTokenCreated } from "@/api/auth-api";
import { useCreateToken, useRevokeToken, useTokens } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

export function ApiTokensSection() {
  const tokens = useTokens();
  const createToken = useCreateToken();
  const revokeToken = useRevokeToken();

  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [created, setCreated] = useState<ApiTokenCreated | null>(null);
  const [error, setError] = useState<string | null>(null);

  const onCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError(null);
    try {
      const token = await createToken.mutateAsync({ name: name.trim() });
      setCreated(token);
      setName("");
      setOpen(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not create the token.");
    }
  };

  const copy = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
    } catch {
      // Clipboard may be unavailable (permissions, non-secure context); the value stays selectable.
    }
  };

  return (
    <Card>
      <CardHeader className="flex flex-row items-start justify-between gap-4">
        <div className="flex flex-col gap-1">
          <CardTitle className="text-base">API tokens</CardTitle>
          <CardDescription>
            Personal tokens for the browser extension and live .bib URLs. Use them as{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-xs">Authorization: Bearer …</code>
          </CardDescription>
        </div>
        <Dialog open={open} onOpenChange={setOpen}>
          <DialogTrigger asChild>
            <Button variant="outline" size="sm">
              New token
            </Button>
          </DialogTrigger>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Create API token</DialogTitle>
              <DialogDescription>
                The token is shown once after creation. Give it a name you will recognise.
              </DialogDescription>
            </DialogHeader>
            <form onSubmit={onCreate} className="flex flex-col gap-4">
              {error !== null && (
                <Alert variant="destructive">
                  <AlertDescription>{error}</AlertDescription>
                </Alert>
              )}
              <div className="flex flex-col gap-2">
                <Label htmlFor="token-name">Name</Label>
                <Input
                  id="token-name"
                  required
                  placeholder="e.g. browser extension"
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                />
              </div>
              <DialogFooter>
                <Button type="submit" disabled={createToken.isPending}>
                  {createToken.isPending ? "Creating…" : "Create token"}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {created !== null && (
          <Alert>
            <AlertTitle>Copy your new token now — it is shown only once</AlertTitle>
            <AlertDescription className="flex flex-col gap-2">
              <span className="font-medium text-foreground">{created.name}</span>
              <div className="flex items-center gap-2">
                <Input readOnly value={created.token} className="font-mono text-xs" onFocus={(e) => e.target.select()} />
                <Button type="button" variant="outline" size="sm" onClick={() => void copy(created.token)}>
                  Copy
                </Button>
              </div>
            </AlertDescription>
          </Alert>
        )}
        {tokens.isPending ? (
          <Skeleton className="h-24 w-full" />
        ) : tokens.isError ? (
          <Alert variant="destructive">
            <AlertDescription>
              {tokens.error instanceof Error ? tokens.error.message : "Could not load tokens."}
            </AlertDescription>
          </Alert>
        ) : (tokens.data ?? []).length === 0 ? (
          <p className="text-sm text-muted-foreground">No tokens yet.</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Name</TableHead>
                <TableHead>Prefix</TableHead>
                <TableHead>Created</TableHead>
                <TableHead>Last used</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(tokens.data ?? []).map((token) => (
                <TableRow key={token.id}>
                  <TableCell className="font-medium">{token.name}</TableCell>
                  <TableCell className="font-mono text-xs">{token.prefix}…</TableCell>
                  <TableCell>{formatDateTime(token.created_at)}</TableCell>
                  <TableCell>{formatDateTime(token.last_used_at)}</TableCell>
                  <TableCell className="text-right">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={revokeToken.isPending}
                      onClick={() => void revokeToken.mutateAsync(token.id)}
                    >
                      Revoke
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}
