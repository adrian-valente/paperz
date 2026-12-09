/**
 * Login page (`/login`). Submits to `POST /api/v1/auth/login` via `useLogin` (`lib/auth.ts`),
 * then goes to the library. Already-signed-in users are forwarded to `/library`, and while no
 * admin exists yet everyone is forwarded to `/setup`.
 */

import { useNavigate } from "@tanstack/react-router";
import { useEffect, useState, type FormEvent } from "react";

import { AuthApiError } from "@/api/auth-api";
import { useLogin, useSession, useSetupRequired } from "@/lib/auth";
import { AuthCard, AuthField, FormError, SubmitButton } from "@/routes/auth/auth-card";

export function LoginPage() {
  const navigate = useNavigate();
  const session = useSession();
  const setupRequired = useSetupRequired();
  const login = useLogin();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  /** Wrong credentials: shown under the password field. */
  const [credentialsError, setCredentialsError] = useState<string | null>(null);
  /** Anything else (server, network): shown above the button. */
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    if (session.data) void navigate({ to: "/library", replace: true });
  }, [session.data, navigate]);

  useEffect(() => {
    if (setupRequired.data?.setup_required) void navigate({ to: "/setup", replace: true });
  }, [setupRequired.data, navigate]);

  const onSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setCredentialsError(null);
    setFormError(null);
    try {
      await login.mutateAsync({ email, password });
      await navigate({ to: "/library", replace: true });
    } catch (cause) {
      if (cause instanceof AuthApiError && cause.status === 401) {
        setCredentialsError("Wrong email or password.");
      } else {
        setFormError(cause instanceof Error ? cause.message : "Login failed.");
      }
    }
  };

  return (
    <AuthCard
      title="Log in"
      description="Sign in to your paperz library."
      note="New here? Ask an admin for an invite link."
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        <AuthField
          id="email"
          label="Email"
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
        <AuthField
          id="password"
          label="Password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          error={credentialsError}
          onChange={(event) => setPassword(event.target.value)}
        />
        {formError !== null && <FormError>{formError}</FormError>}
        <SubmitButton pending={login.isPending} label="Log in" pendingLabel="Logging in…" />
      </form>
    </AuthCard>
  );
}
