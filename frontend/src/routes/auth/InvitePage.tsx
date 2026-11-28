/**
 * Accept-invite signup page (`/invite/$token`). Loads the public invite info
 * (`GET /auth/invites/{token}`) and submits `POST /auth/signup` with the token, then goes to the
 * library. Invalid, used, or expired tokens show an error and no form.
 */

import { useNavigate, useParams } from "@tanstack/react-router";
import { useEffect, useState, type FormEvent } from "react";

import { AuthApiError } from "@/api/auth-api";
import { useInviteInfo, useSession, useSignup } from "@/lib/auth";
import { MIN_PASSWORD_LENGTH } from "@/lib/password";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";

export function InvitePage() {
  const { token } = useParams({ from: "/invite/$token" });
  const navigate = useNavigate();
  const session = useSession();
  const invite = useInviteInfo(token);
  const signup = useSignup();

  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);

  // Already signed in? An invite link is only for creating a new account.
  useEffect(() => {
    if (session.data) void navigate({ to: "/library", replace: true });
  }, [session.data, navigate]);

  const onSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError(null);
    if (password.length < MIN_PASSWORD_LENGTH) {
      setError(`Password must be at least ${MIN_PASSWORD_LENGTH} characters.`);
      return;
    }
    if (password !== confirm) {
      setError("Passwords do not match.");
      return;
    }
    try {
      await signup.mutateAsync({ token, name, password });
      await navigate({ to: "/library", replace: true });
    } catch (cause) {
      setError(
        cause instanceof AuthApiError && (cause.status === 404 || cause.status === 410)
          ? "This invite link is invalid or has expired."
          : cause instanceof Error
            ? cause.message
            : "Sign up failed.",
      );
    }
  };

  const inviteData = invite.data;
  const showForm = !invite.isPending && !invite.isError && inviteData?.valid === true;

  return (
    <section className="flex flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold">Accept invite</h1>
        <p className="text-sm text-muted-foreground">
          {invite.isPending
            ? "Checking the invite link…"
            : inviteData
              ? `Invitation for ${inviteData.email}`
              : "This invite link could not be checked."}
          {inviteData && (
            <Badge variant="secondary" className="ml-2 align-middle">
              {inviteData.role}
            </Badge>
          )}
        </p>
      </div>
      {invite.isPending ? (
        <Skeleton className="h-64 w-full" />
      ) : invite.isError || !inviteData?.valid ? (
        <Alert variant="destructive">
          <AlertDescription>
            This invite link is invalid, already used, or has expired. Ask an admin for a new one.
          </AlertDescription>
        </Alert>
      ) : showForm ? (
        <Card>
          <CardContent className="pt-6">
            <form onSubmit={onSubmit} className="flex flex-col gap-4">
              {error !== null && (
                <Alert variant="destructive">
                  <AlertDescription>{error}</AlertDescription>
                </Alert>
              )}
              <div className="flex flex-col gap-2">
                <Label htmlFor="name">Name</Label>
                <Input
                  id="name"
                  autoComplete="name"
                  required
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                />
              </div>
              <div className="flex flex-col gap-2">
                <Label htmlFor="password">Password</Label>
                <Input
                  id="password"
                  type="password"
                  autoComplete="new-password"
                  required
                  minLength={MIN_PASSWORD_LENGTH}
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                />
              </div>
              <div className="flex flex-col gap-2">
                <Label htmlFor="confirm">Repeat password</Label>
                <Input
                  id="confirm"
                  type="password"
                  autoComplete="new-password"
                  required
                  minLength={MIN_PASSWORD_LENGTH}
                  value={confirm}
                  onChange={(event) => setConfirm(event.target.value)}
                />
              </div>
              <Button type="submit" disabled={signup.isPending}>
                {signup.isPending ? "Creating account…" : "Create account"}
              </Button>
            </form>
          </CardContent>
        </Card>
      ) : null}
    </section>
  );
}
