'use client';

import { useQuery, useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { api, ApiError } from '@/lib/api';
import { useSetTokenIfAvailable, applySessionToken } from '@/lib/hooks/use-session-token';
import { useUserProfile } from '@/lib/hooks/use-user';
import { Family, FamilyCreateResponse, JoinFamilyResponse, FamilyMember } from '@/lib/types';
import { queryKeys } from '@/lib/hooks/query-keys';

function invalidateFamily(queryClient: QueryClient) {
  queryClient.invalidateQueries({ queryKey: queryKeys.family });
  // Who you can check presents for follows family membership.
  queryClient.invalidateQueries({ queryKey: queryKeys.shoppingRecipients });
}

export function useFamily() {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.family,
    queryFn: () =>
      api.get<Family>('/families/me').catch((error) => {
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
      }),
    enabled: status !== 'loading',
  });
}

// Matched by user id because a member's email can change under them, for example when a
// verified sign-in reclaims it and parks this account on a placeholder address.
export function useCurrentFamilyMember(family: Family | null | undefined): {
  member: FamilyMember | undefined;
  isPending: boolean;
  isError: boolean;
} {
  const { data: profile, isPending, isError } = useUserProfile();
  return { member: family?.members.find((m) => m.id === profile?.id), isPending, isError };
}

export function useCreateFamily() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (name: string) => {
      applySessionToken(session);
      return api.post<FamilyCreateResponse>('/families', { name });
    },
    onSuccess: () => {
      invalidateFamily(queryClient);
    },
  });
}

export function useUpdateFamily() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (name: string) => {
      applySessionToken(session);
      return api.patch<Family>('/families/me', { name });
    },
    onSuccess: () => {
      invalidateFamily(queryClient);
    },
  });
}

export function useJoinFamily() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (inviteCode: string) => {
      applySessionToken(session);
      return api.post<JoinFamilyResponse>('/families/join', { invite_code: inviteCode });
    },
    onSuccess: () => {
      invalidateFamily(queryClient);
    },
  });
}

export function useJoinFamilyByToken() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (token: string) => {
      applySessionToken(session);
      return api.post<JoinFamilyResponse>('/families/join-by-token', { token });
    },
    onSuccess: () => {
      invalidateFamily(queryClient);
    },
  });
}

export function useLeaveFamily() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async () => {
      applySessionToken(session);
      return api.post<{ message: string }>('/families/me/leave');
    },
    onSuccess: () => {
      invalidateFamily(queryClient);
    },
  });
}

export function useRegenerateInviteCode() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async () => {
      applySessionToken(session);
      return api.post<{ invite_code: string }>('/families/me/regenerate-code');
    },
    onSuccess: () => {
      invalidateFamily(queryClient);
    },
  });
}

export function useInviteMember() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async ({ email, role }: { email: string; role?: string }) => {
      applySessionToken(session);
      return api.post<{ id: string; email: string; expires_at: string; email_sent: boolean }>(
        '/families/me/invite',
        { email, role: role || 'member' }
      );
    },
    onSuccess: () => {
      invalidateFamily(queryClient);
    },
  });
}

export function useCancelInvite() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (inviteId: string) => {
      applySessionToken(session);
      return api.delete(`/families/me/invites/${inviteId}`);
    },
    onSuccess: () => {
      invalidateFamily(queryClient);
    },
  });
}

export function useUpdateMemberRole() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async ({ memberId, role }: { memberId: string; role: string }) => {
      applySessionToken(session);
      return api.patch<FamilyMember>(`/families/me/members/${memberId}`, { role });
    },
    onSuccess: () => {
      invalidateFamily(queryClient);
    },
  });
}

export function useRemoveMember() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (memberId: string) => {
      applySessionToken(session);
      return api.delete(`/families/me/members/${memberId}`);
    },
    onSuccess: () => {
      invalidateFamily(queryClient);
    },
  });
}
