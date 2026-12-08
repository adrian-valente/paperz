/**
 * First-user setup page (`/setup`). Open only while no admin account exists
 * (`GET /auth/setup-required` → `{ setup_required: true }`); `POST /auth/setup` creates the
 * admin and starts a session. Once an admin exists this page redirects to `/login`.
 */

import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useState, type FormEvent } from "react";

import { AuthApiError } from "@/api/auth-api";
import { useSession, useSetup, useSetupRequired } from "@/lib/auth";
import { MIN_PASSWORD_LENGTH } from "@/lib/password";
import { AuthCard, AuthField, FormError, SubmitButton } from "@/routes/auth/auth-card";
import { validateNewPassword, type PasswordErrors } from "@/routes/auth/password-errors";

type FormProblem = { kind: "admin-exists" } | { kind: "other"; message: string };

export function SetupPage() {
  const navigate = useNavigate();
  const session = useSession();
  const setupRequired = useSetupRequired();
  const setup = useSetup();

  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [passwordErrors, setPasswordErrors] = useState<PasswordErrors>({});
  const [problem, setProblem] = useState<FormProblem | null>(null);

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
    setProblem(null);
    const errors = validateNewPassword(password, confirm);
    setPasswordErrors(errors);
    if (errors.password !== undefined || errors.confirm !== undefined) return;
    try {
      await setup.mutateAsync({ name, email, password });
      await navigate({ to: "/library", replace: true });
    } catch (cause) {
      setProblem(
        cause instanceof AuthApiError && cause.status === 403
          ? { kind: "admin-exists" }
          : { kind: "other", message: cause instanceof Error ? cause.message : "Setup failed." },
      );
    }
  };

  return (
    <AuthCard
      title="Create the admin account"
      description="paperz is empty so far: the first account becomes the admin. Everyone else joins later through an invite link."
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        <AuthField
          id="name"
          label="Name"
          autoComplete="name"
          required
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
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
          autoComplete="new-password"
          required
          minLength={MIN_PASSWORD_LENGTH}
          value={password}
          error={passwordErrors.password}
          hint={`At least ${MIN_PASSWORD_LENGTH} characters.`}
          onChange={(event) => setPassword(event.target.value)}
        />
        <AuthField
          id="confirm"
          label="Repeat password"
          type="password"
          autoComplete="new-password"
          required
          minLength={MIN_PASSWORD_LENGTH}
          value={confirm}
          error={passwordErrors.confirm}
          onChange={(event) => setConfirm(event.target.value)}
        />
        {problem?.kind === "admin-exists" && (
          <FormError>
            An admin account already exists.{" "}
            <Link to="/login" className="font-[560] underline underline-offset-2">
              Log in instead
            </Link>
          </FormError>
        )}
        {problem?.kind === "other" && <FormError>{problem.message}</FormError>}
        <SubmitButton pending={setup.isPending} label="Create admin account" pendingLabel="Creating account…" />
      </form>
    </AuthCard>
  );
}
