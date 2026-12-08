/**
 * Accept-invite signup page (`/invite/$token`). Loads the public invite info
 * (`GET /auth/invites/{token}`) and submits `POST /auth/signup` with the token, then goes to the
 * library. An expired invite (`valid: false`) and an unknown, used or revoked one (404) show
 * why and no form.
 */

import { Link, useNavigate, useParams } from "@tanstack/react-router";
import { useEffect, useState, type FormEvent } from "react";

import { AuthApiError } from "@/api/auth-api";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { Button } from "@/components/ui/button";
import { useInviteInfo, useSession, useSignup } from "@/lib/auth";
import { MIN_PASSWORD_LENGTH } from "@/lib/password";
import { AuthCard, AuthField, FormError, SubmitButton } from "@/routes/auth/auth-card";
import { validateNewPassword, type PasswordErrors } from "@/routes/auth/password-errors";

const LOGIN_NOTE = (
  <>
    Already have an account?{" "}
    <Link to="/login" className="font-[560] text-accent-text underline-offset-2 hover:underline">
      Log in
    </Link>
  </>
);

function formatDay(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

/** The card while the invite is checked: the form's place is reserved. */
function InviteSkeleton() {
  return (
    <AuthCard title="Accept invite" description="Checking the invite link…">
      <div role="status" aria-label="Loading the invite" className="flex flex-col gap-4 motion-safe:animate-pulse">
        {[0, 1, 2].map((index) => (
          <div key={index} className="flex flex-col gap-2">
            <SkeletonBlock className="h-3 w-24" />
            <SkeletonBlock className="h-10 w-full" />
          </div>
        ))}
        <SkeletonBlock className="mt-2 h-10 w-full" />
      </div>
    </AuthCard>
  );
}

export function InvitePage() {
  const { token } = useParams({ from: "/invite/$token" });
  const navigate = useNavigate();
  const session = useSession();
  const invite = useInviteInfo(token);
  const signup = useSignup();

  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [passwordErrors, setPasswordErrors] = useState<PasswordErrors>({});
  const [formError, setFormError] = useState<string | null>(null);

  // Already signed in? An invite link is only for creating a new account.
  useEffect(() => {
    if (session.data) void navigate({ to: "/library", replace: true });
  }, [session.data, navigate]);

  const onSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setFormError(null);
    const errors = validateNewPassword(password, confirm);
    setPasswordErrors(errors);
    if (errors.password !== undefined || errors.confirm !== undefined) return;
    try {
      await signup.mutateAsync({ token, name, password });
      await navigate({ to: "/library", replace: true });
    } catch (cause) {
      setFormError(
        cause instanceof AuthApiError && (cause.status === 404 || cause.status === 410)
          ? "This invite link is invalid or has expired. Ask an admin for a new one."
          : cause instanceof Error
            ? cause.message
            : "Sign up failed.",
      );
    }
  };

  if (invite.isPending) return <InviteSkeleton />;

  if (invite.isError) {
    const unknown = invite.error instanceof AuthApiError && invite.error.status === 404;
    if (unknown) {
      return (
        <AuthCard
          title="This invite link does not work"
          description="It was already used, revoked, or never existed. Ask an admin for a new link."
          note={LOGIN_NOTE}
        />
      );
    }
    return (
      <AuthCard
        title="Could not check this invite"
        description={invite.error instanceof Error ? invite.error.message : "The invite could not be loaded."}
        note={LOGIN_NOTE}
      >
        <Button type="button" variant="outline" className="h-10 w-full" onClick={() => void invite.refetch()}>
          Try again
        </Button>
      </AuthCard>
    );
  }

  const info = invite.data;
  if (!info.valid) {
    return (
      <AuthCard
        title="This invite has expired"
        description={`The invitation for ${info.email} expired on ${formatDay(info.expires_at)}. Ask an admin for a new link.`}
        note={LOGIN_NOTE}
      />
    );
  }

  return (
    <AuthCard
      title="Accept invite"
      description={
        <>
          Invitation for <span className="font-[560] text-ink">{info.email}</span> as {info.role === "admin" ? "an admin" : "a member"}
          {" · "}expires {formatDay(info.expires_at)}
        </>
      }
      note={LOGIN_NOTE}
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
        {formError !== null && <FormError>{formError}</FormError>}
        <SubmitButton pending={signup.isPending} label="Create account" pendingLabel="Creating account…" />
      </form>
    </AuthCard>
  );
}
