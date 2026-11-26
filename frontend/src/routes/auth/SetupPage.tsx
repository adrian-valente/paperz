/**
 * First-user setup page (`/setup`). Open only while no admin account exists
 * (`GET /auth/setup-required` → `{ setup_required: true }`); `POST /auth/setup` creates the
 * admin and starts a session. Once an admin exists this page redirects to `/login`.
 */

import { useNavigate } from "@tanstack/react-router";
import { useEffect, useState, type FormEvent } from "react";

import { AuthApiError } from "@/lib/auth-api";
import { useSession, useSetup, useSetupRequired } from "@/lib/auth";
import { MIN_PASSWORD_LENGTH } from "@/lib/password";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export function SetupPage() {
  const navigate = useNavigate();
  const session = useSession();
  const setupRequired = useSetupRequired();
  const setup = useSetup();

  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (session.data) void navigate({ to: "/library", replace: true });
  }, [session.data, navigate]);

  useEffect(() => {
    if (setupRequired.data && !setupRequired.data.setup_required) {
      void navigate({ to: "/login", replace: true });
    }
  }, [setupRequired.data, navigate]);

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
      await setup.mutateAsync({ name, email, password });
      await navigate({ to: "/library", replace: true });
    } catch (cause) {
      setError(
        cause instanceof AuthApiError && cause.status === 403
          ? "An admin account already exists. Log in instead."
          : cause instanceof Error
            ? cause.message
            : "Setup failed.",
      );
    }
  };

  return (
    <section className="flex flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold">Create the admin account</h1>
        <p className="text-sm text-muted-foreground">
          paperz is empty so far — the first account becomes the admin.
        </p>
      </div>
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
              <Label htmlFor="email">Email</Label>
              <Input
                id="email"
                type="email"
                autoComplete="email"
                required
                value={email}
                onChange={(event) => setEmail(event.target.value)}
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
            <Button type="submit" disabled={setup.isPending}>
              {setup.isPending ? "Creating account…" : "Create admin account"}
            </Button>
          </form>
        </CardContent>
      </Card>
    </section>
  );
}
