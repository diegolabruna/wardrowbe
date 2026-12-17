'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { api } from '@/lib/api';
import { applySessionToken, useSetTokenIfAvailable } from '@/lib/hooks/use-session-token';
import { queryKeys } from '@/lib/hooks/query-keys';

export interface Friend {
  id: string;
  display_name: string;
  avatar_url: string | null;
  since: string | null;
}

export interface FriendInvite {
  id: string;
  token: string;
  expires_at: string;
  created_at: string;
}

export interface FriendInvitePreview {
  inviter: Friend;
  already_friends: boolean;
  own_invite: boolean;
}

/** The link a friend opens to accept an invite. */
export function friendInviteLink(token: string): string {
  const origin = typeof window === 'undefined' ? '' : window.location.origin;
  return `${origin}/invite/friend?token=${encodeURIComponent(token)}`;
}

export function useFriends() {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.friends,
    queryFn: () => api.get<Friend[]>('/friends'),
    enabled: status !== 'loading',
  });
}

export function useFriendInvites() {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.friendInvites,
    queryFn: () => api.get<FriendInvite[]>('/friends/invites'),
    enabled: status !== 'loading',
  });
}

export function useCreateFriendInvite() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async () => {
      applySessionToken(session);
      return api.post<FriendInvite>('/friends/invites');
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.friendInvites });
    },
  });
}

export function useCancelFriendInvite() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (inviteId: string) => {
      applySessionToken(session);
      return api.delete(`/friends/invites/${inviteId}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.friendInvites });
    },
  });
}

export function useRemoveFriend() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (friendId: string) => {
      applySessionToken(session);
      return api.delete(`/friends/${friendId}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.friends });
      queryClient.invalidateQueries({ queryKey: queryKeys.shoppingRecipients });
    },
  });
}

export function useFriendInvitePreview(token: string | null) {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.friendInvitePreview(token ?? ''),
    queryFn: () => api.post<FriendInvitePreview>('/friends/invites/preview', { token }),
    enabled: !!token && status === 'authenticated',
    retry: false,
  });
}

export function useAcceptFriendInvite() {
  const queryClient = useQueryClient();
  const { data: session } = useSession();

  return useMutation({
    mutationFn: async (token: string) => {
      applySessionToken(session);
      return api.post<Friend>('/friends/accept', { token });
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.friends });
      queryClient.invalidateQueries({ queryKey: queryKeys.shoppingRecipients });
    },
  });
}
