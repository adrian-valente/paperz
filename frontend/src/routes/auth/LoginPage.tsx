/**
 * Login page (`/login`). Submits to `POST /api/v1/auth/login` via `lib/auth-api.ts`, then goes
 * to the library. Already-signed-in users are forwarded to `/library`, and while no admin
 * exists yet everyone is forwarded to `/setup`.
 */

import { useNavigate } from "@tanstack/react-router";
import { useEffect, useState, type FormEvent } from "react";

import { AuthApiError } from "@/api/auth-api";
import { useLogin, useSession, useSetupRequired } from "@/lib/auth";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export function LoginPage() {
  const navigate = useNavigate();
  const session = useSession();
  const setupRequired = useSetupRequired();
  const login = useLogin();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (session.data) void navigate({ to: "/library", replace: true });
  }, [session.data, navigate]);

  useEffect(() => {
    if (setupRequired.data?.setup_required) void navigate({ to: "/setup", replace: true });
  }, [setupRequired.data, navigate]);

  const onSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError(null);
    try {
      await login.mutateAsync({ email, password });
      await navigate({ to: "/library", replace: true });
    } catch (cause) {
      setError(
        cause instanceof AuthApiError && cause.status === 401
          ? "Wrong email or password."
          : cause instanceof Error
            ? cause.message
            : "Login failed.",
      );
    }
  };

  return (
    <section className="flex flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold">Log in</h1>
        <p className="text-sm text-muted-foreground">Sign in to your paperz library.</p>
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
                autoComplete="current-password"
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </div>
            <Button type="submit" disabled={login.isPending}>
              {login.isPending ? "Logging in…" : "Log in"}
            </Button>
          </form>
        </CardContent>
      </Card>
    </section>
  );
}
