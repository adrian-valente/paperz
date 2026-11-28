/**
 * React Query hooks for auth and user management. Every HTTP call goes through
 * `lib/auth-api.ts` (the single module that will be switched to the generated client when T2
 * lands); these hooks only add caching, invalidation and mutations.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  createInvite,
  createToken,
  fetchInvite,
  fetchMe,
  fetchSetupRequired,
  listInvites,
  listTokens,
  listUsers,
  login,
  logout,
  revokeInvite,
  revokeToken,
  setupAccount,
  signup,
  type CreateInviteRequest,
  type CreateTokenRequest,
  type InviteInfo,
  type LoginRequest,
  type SetupRequest,
  type SignupRequest,
  type User,
} from "@/api/auth-api";
import { queryKeys } from "@/lib/query-keys";

/**
 * The current session. `data` is `User` when logged in, `null` when the API answered 401/403,
 * and `undefined` while loading or on network errors (which are NOT treated as logged out).
 */
export function useSession() {
  return useQuery({
    queryKey: queryKeys.session(),
    queryFn: fetchMe,
    retry: false,
    staleTime: 60_000,
  });
}

/** `GET /auth/setup-required` — true while no admin exists, i.e. `/setup` is open. */
export function useSetupRequired() {
  return useQuery({
    queryKey: queryKeys.setupRequired(),
    queryFn: fetchSetupRequired,
    retry: false,
    staleTime: Infinity,
  });
}

/** Public invite info for the accept-invite page. */
export function useInviteInfo(token: string) {
  return useQuery({
    queryKey: queryKeys.invite(token),
    queryFn: () => fetchInvite(token),
    retry: false,
    staleTime: 60_000,
  });
}

export function useLogin() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: LoginRequest) => login(body),
    onSuccess: (user) => {
      queryClient.setQueryData(queryKeys.session(), user);
    },
  });
}

export function useLogout() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => logout(),
    onSuccess: () => {
      // Drop every cached query (papers, queue, ...) and mark the session anonymous.
      queryClient.clear();
      queryClient.setQueryData(queryKeys.session(), null);
    },
  });
}

export function useSetup() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: SetupRequest) => setupAccount(body),
    onSuccess: (user) => {
      queryClient.setQueryData(queryKeys.session(), user);
      queryClient.setQueryData(queryKeys.setupRequired(), { setup_required: false });
    },
  });
}

export function useSignup() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: SignupRequest) => signup(body),
    onSuccess: (user) => {
      queryClient.setQueryData(queryKeys.session(), user);
    },
  });
}

export function useTokens() {
  return useQuery({
    queryKey: queryKeys.tokens(),
    queryFn: listTokens,
    retry: false,
  });
}

export function useCreateToken() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateTokenRequest) => createToken(body),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.tokens() });
    },
  });
}

export function useRevokeToken() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => revokeToken(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.tokens() });
    },
  });
}

export function useInvites() {
  return useQuery({
    queryKey: queryKeys.invites(),
    queryFn: listInvites,
    retry: false,
  });
}

export function useCreateInvite() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateInviteRequest) => createInvite(body),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.invites() });
    },
  });
}

export function useRevokeInvite() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => revokeInvite(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.invites() });
    },
  });
}

export function useUsers() {
  return useQuery({
    queryKey: queryKeys.users(),
    queryFn: listUsers,
    retry: false,
  });
}

/** Convenience: the logged-in user, or null while unknown/anonymous. */
export function useCurrentUser(): User | null {
  const { data } = useSession();
  return data ?? null;
}

export type { InviteInfo };
