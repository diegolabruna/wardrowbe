'use client';

import { Suspense, useEffect } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { useSession } from 'next-auth/react';
import { useTranslations } from 'next-intl';
import { toast } from 'sonner';
import { HeartHandshake, Loader2, Lock } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { useDescribeError } from '@/lib/errors';
import { useAcceptFriendInvite, useFriendInvitePreview } from '@/lib/hooks/use-friends';

function Spinner() {
  return (
    <div className="flex min-h-screen items-center justify-center">
      <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
    </div>
  );
}

function FriendInviteContent() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const { status } = useSession();
  const token = searchParams.get('token');
  const t = useTranslations('friends');
  const describeError = useDescribeError();
  const preview = useFriendInvitePreview(token);
  const accept = useAcceptFriendInvite();

  useEffect(() => {
    if (!token) {
      router.replace('/dashboard/friends');
    } else if (status === 'unauthenticated') {
      router.replace(`/login?callbackUrl=${encodeURIComponent(`/invite/friend?token=${token}`)}`);
    }
  }, [status, router, token]);

  if (!token) return null;
  if (status !== 'authenticated' || preview.isLoading) return <Spinner />;

  const inviter = preview.data?.inviter;
  const handleAccept = () =>
    accept.mutate(token, {
      onSuccess: (friend) => {
        toast.success(t('accept.done', { name: friend.display_name }));
        router.push('/dashboard/friends');
      },
    });

  let body: React.ReactNode;
  if (preview.isError || !inviter) {
    body = <p className="text-sm text-destructive">{describeError(preview.error)}</p>;
  } else if (preview.data?.own_invite) {
    body = <p className="text-sm text-muted-foreground">{t('accept.ownLink')}</p>;
  } else if (preview.data?.already_friends) {
    body = (
      <>
        <p className="text-sm text-muted-foreground">
          {t('accept.alreadyFriends', { name: inviter.display_name })}
        </p>
        <Button className="w-full" onClick={() => router.push('/dashboard/friends')}>
          {t('accept.goToFriends')}
        </Button>
      </>
    );
  } else {
    body = (
      <>
        <div className="flex gap-2 rounded-lg bg-muted p-3 text-sm text-muted-foreground">
          <Lock className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <p>{t('accept.whatItMeans', { name: inviter.display_name })}</p>
        </div>
        {accept.isError && (
          <p className="text-sm text-destructive">{describeError(accept.error)}</p>
        )}
        <Button
          onClick={handleAccept}
          className="w-full"
          disabled={accept.isPending || accept.isSuccess}
        >
          {accept.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
          {t('accept.button')}
        </Button>
      </>
    );
  }

  return (
    <div className="flex min-h-screen items-center justify-center p-4">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <HeartHandshake className="h-5 w-5" aria-hidden="true" />
            {inviter ? t('accept.title', { name: inviter.display_name }) : t('accept.invalidTitle')}
          </CardTitle>
          {inviter && <CardDescription>{t('accept.description')}</CardDescription>}
        </CardHeader>
        <CardContent className="space-y-4">{body}</CardContent>
      </Card>
    </div>
  );
}

export default function FriendInvitePage() {
  return (
    <Suspense fallback={<Spinner />}>
      <FriendInviteContent />
    </Suspense>
  );
}
