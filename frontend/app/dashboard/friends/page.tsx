'use client';

import { useState } from 'react';
import Link from 'next/link';
import { toast } from 'sonner';
import { useLocale, useTranslations } from 'next-intl';
import {
  Check,
  Clock,
  Copy,
  HeartHandshake,
  Link2,
  Loader2,
  Lock,
  Share2,
  ShoppingBag,
  Trash2,
  UserMinus,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Avatar, AvatarFallback, AvatarImage } from '@/components/ui/avatar';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from '@/components/ui/alert-dialog';
import { useDescribeError } from '@/lib/errors';
import { useAiUiEnabled } from '@/lib/hooks/use-features';
import {
  friendInviteLink,
  useCancelFriendInvite,
  useCreateFriendInvite,
  useFriendInvites,
  useFriends,
  useRemoveFriend,
  type Friend,
  type FriendInvite,
} from '@/lib/hooks/use-friends';
import { formatDate } from '@/lib/utils';

function initials(name: string) {
  return name
    .split(' ')
    .map((part) => part[0])
    .join('')
    .toUpperCase()
    .slice(0, 2);
}

function InviteLinkRow({ invite }: { invite: FriendInvite }) {
  const t = useTranslations('friends');
  const locale = useLocale();
  const describeError = useDescribeError();
  const cancel = useCancelFriendInvite();
  const [copied, setCopied] = useState(false);
  const link = friendInviteLink(invite.token);
  const canShare = typeof navigator !== 'undefined' && typeof navigator.share === 'function';

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(link);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast.error(t('toasts.copyFailed'));
    }
  };

  const share = async () => {
    try {
      await navigator.share({ title: t('shareTitle'), text: t('shareText'), url: link });
    } catch {
      // Closing the share sheet rejects too; there is nothing to report.
    }
  };

  const remove = () =>
    cancel.mutate(invite.id, {
      onError: (error) => toast.error(describeError(error, t('toasts.cancelFailed'))),
    });

  return (
    <div className="space-y-2 rounded-lg border p-3">
      <div className="flex items-center gap-2">
        <code className="min-w-0 flex-1 truncate rounded bg-muted px-2 py-1 text-xs">{link}</code>
        <Button variant="outline" size="icon" onClick={copy} aria-label={t('copyLink')}>
          {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
        </Button>
        {canShare && (
          <Button variant="outline" size="icon" onClick={share} aria-label={t('shareLink')}>
            <Share2 className="h-4 w-4" />
          </Button>
        )}
        <Button
          variant="ghost"
          size="icon"
          onClick={remove}
          disabled={cancel.isPending}
          aria-label={t('cancelLink')}
        >
          <Trash2 className="h-4 w-4 text-destructive" />
        </Button>
      </div>
      <p className="flex items-center gap-1 text-xs text-muted-foreground">
        <Clock className="h-3 w-3" aria-hidden="true" />
        {t('expires', { date: formatDate(invite.expires_at, locale) })}
      </p>
    </div>
  );
}

function FriendRow({ friend }: { friend: Friend }) {
  const t = useTranslations('friends');
  const tc = useTranslations('common');
  const locale = useLocale();
  const describeError = useDescribeError();
  const removeFriend = useRemoveFriend();

  const remove = () =>
    removeFriend.mutate(friend.id, {
      onSuccess: () => toast.success(t('toasts.removed', { name: friend.display_name })),
      onError: (error) => toast.error(describeError(error, t('toasts.removeFailed'))),
    });

  return (
    <div className="flex items-center justify-between gap-3 rounded-lg border p-3">
      <div className="flex min-w-0 items-center gap-3">
        <Avatar>
          <AvatarImage src={friend.avatar_url ?? undefined} />
          <AvatarFallback>{initials(friend.display_name)}</AvatarFallback>
        </Avatar>
        <div className="min-w-0">
          <p className="truncate font-medium">{friend.display_name}</p>
          {friend.since && (
            <p className="text-xs text-muted-foreground">
              {t('since', { date: formatDate(friend.since, locale) })}
            </p>
          )}
        </div>
      </div>
      <AlertDialog>
        <AlertDialogTrigger asChild>
          <Button variant="ghost" size="icon" aria-label={t('remove', { name: friend.display_name })}>
            <UserMinus className="h-4 w-4 text-destructive" />
          </Button>
        </AlertDialogTrigger>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t('removeConfirm.title', { name: friend.display_name })}</AlertDialogTitle>
            <AlertDialogDescription>
              {t('removeConfirm.description', { name: friend.display_name })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{tc('cancel')}</AlertDialogCancel>
            <AlertDialogAction
              onClick={remove}
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            >
              {tc('remove')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

export default function FriendsPage() {
  const t = useTranslations('friends');
  const describeError = useDescribeError();
  const friends = useFriends();
  const invites = useFriendInvites();
  const createInvite = useCreateFriendInvite();
  const aiUiEnabled = useAiUiEnabled();

  const newLink = () =>
    createInvite.mutate(undefined, {
      onSuccess: () => toast.success(t('toasts.linkCreated')),
      onError: (error) => toast.error(describeError(error, t('toasts.linkFailed'))),
    });

  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
          <HeartHandshake className="h-6 w-6 text-primary" aria-hidden="true" />
          {t('title')}
        </h1>
        <p className="text-muted-foreground">{t('subtitle')}</p>
      </div>

      <div className="flex gap-2 rounded-lg bg-muted p-3 text-sm text-muted-foreground">
        <Lock className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
        <p>{t('privacy')}</p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Link2 className="h-5 w-5" aria-hidden="true" />
            {t('invite.title')}
          </CardTitle>
          <CardDescription>{t('invite.description')}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <Button onClick={newLink} disabled={createInvite.isPending} className="w-full sm:w-auto">
            {createInvite.isPending ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />
            ) : (
              <Link2 className="mr-2 h-4 w-4" aria-hidden="true" />
            )}
            {t('invite.create')}
          </Button>
          {invites.data?.map((invite) => <InviteLinkRow key={invite.id} invite={invite} />)}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t('list.title')}</CardTitle>
          <CardDescription>{t('list.description')}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          {friends.isLoading ? (
            <div className="flex justify-center py-6">
              <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" aria-hidden="true" />
            </div>
          ) : friends.isError ? (
            <p className="text-sm text-destructive">{describeError(friends.error)}</p>
          ) : friends.data && friends.data.length > 0 ? (
            friends.data.map((friend) => <FriendRow key={friend.id} friend={friend} />)
          ) : (
            <p className="text-sm text-muted-foreground">{t('list.empty')}</p>
          )}
          {aiUiEnabled && friends.data && friends.data.length > 0 && (
            <Button asChild variant="outline" className="w-full">
              <Link href="/dashboard/shopping">
                <ShoppingBag className="mr-2 h-4 w-4" aria-hidden="true" />
                {t('list.shopForThem')}
              </Link>
            </Button>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
