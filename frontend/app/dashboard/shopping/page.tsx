'use client';

import { useEffect, useRef, useState } from 'react';
import Image from 'next/image';
import Link from 'next/link';
import { useTranslations } from 'next-intl';
import { toast } from 'sonner';
import {
  AlertTriangle,
  Camera,
  CheckCircle2,
  ImageIcon,
  Loader2,
  RotateCcw,
  Shirt,
  ShoppingBag,
  XCircle,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { useDescribeError } from '@/lib/errors';
import { useCreateItem } from '@/lib/hooks/use-items';
import {
  useShoppingCheck,
  type DetectedGarment,
  type OwnedItemRef,
  type ShoppingCheckResult,
  type ShoppingMatch,
  type ShoppingVerdict,
} from '@/lib/hooks/use-shopping';
import {
  useColorLabel,
  useFormalityLabel,
  useMaterialLabel,
  usePatternLabel,
  useSubtypeLabel,
  useTypeLabel,
} from '@/lib/hooks/use-translated-constants';
import { ACCEPTED_IMAGE_INPUT } from '@/lib/image-types';
import { cn } from '@/lib/utils';

// MIME types first so mobile browsers know a capture input wants the camera, then the shared
// extension list the backend accepts.
const PHOTO_ACCEPT = `image/jpeg,image/png,image/webp,image/heic,image/heif,${ACCEPTED_IMAGE_INPUT}`;

const VERDICT_STYLE: Record<ShoppingVerdict, { icon: typeof CheckCircle2; className: string }> = {
  skip: {
    icon: XCircle,
    className: 'border-red-500/40 bg-red-500/10 text-red-700 dark:text-red-300',
  },
  consider: {
    icon: AlertTriangle,
    className: 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300',
  },
  buy: {
    icon: CheckCircle2,
    className: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300',
  },
};

const LEVEL_BAR: Record<ShoppingMatch['level'], string> = {
  same: 'bg-red-500',
  similar: 'bg-amber-500',
  different: 'bg-emerald-500',
};

function useItemTitle() {
  const typeLabel = useTypeLabel();
  const colorLabel = useColorLabel();
  const t = useTranslations('shopping');
  return (item: { name?: string | null; type: string; primary_color?: string | null }) =>
    item.name ||
    (item.primary_color
      ? t('colorAndType', { color: colorLabel(item.primary_color), type: typeLabel(item.type) })
      : typeLabel(item.type));
}

function Thumb({ item, className }: { item: OwnedItemRef; className?: string }) {
  const title = useItemTitle();
  const src = item.thumbnail_url || item.image_url;
  return (
    <div className={cn('relative overflow-hidden rounded-md bg-muted', className)}>
      {src ? (
        <Image src={src} alt={title(item)} fill className="object-cover" unoptimized />
      ) : (
        <Shirt className="m-auto h-6 w-6 text-muted-foreground" aria-hidden="true" />
      )}
    </div>
  );
}

function DetectedSummary({ detected }: { detected: DetectedGarment }) {
  const t = useTranslations('shopping');
  const typeLabel = useTypeLabel();
  const subtypeLabel = useSubtypeLabel();
  const colorLabel = useColorLabel();
  const patternLabel = usePatternLabel();
  const materialLabel = useMaterialLabel();
  const formalityLabel = useFormalityLabel();

  const parts = [
    detected.subtype ? subtypeLabel(detected.subtype) : typeLabel(detected.type),
    ...(detected.colors.length ? detected.colors : detected.primary_color ? [detected.primary_color] : []).map(
      colorLabel
    ),
    detected.pattern ? patternLabel(detected.pattern) : null,
    detected.material ? materialLabel(detected.material) : null,
    detected.formality ? formalityLabel(detected.formality) : null,
  ].filter((part): part is string => !!part);

  return (
    <p className="text-sm text-muted-foreground">
      {t('detected', { description: parts.join(' · ') })}
    </p>
  );
}

function MatchRow({ match }: { match: ShoppingMatch }) {
  const t = useTranslations('shopping');
  const title = useItemTitle();
  return (
    <Link
      href={`/dashboard/wardrobe?item=${match.item.id}`}
      className="flex gap-3 rounded-lg p-2 transition-colors hover:bg-muted"
    >
      <Thumb item={match.item} className="h-20 w-20 shrink-0" />
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex items-center justify-between gap-2">
          <p className="truncate font-medium">{title(match.item)}</p>
          <Badge variant={match.level === 'same' ? 'destructive' : 'secondary'} className="shrink-0">
            {t(`level.${match.level}`)}
          </Badge>
        </div>
        <div className="flex items-center gap-2">
          <div
            className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted"
            role="progressbar"
            aria-valuenow={match.similarity}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-label={t('similarityLabel')}
          >
            <div
              className={cn('h-full rounded-full', LEVEL_BAR[match.level])}
              style={{ width: `${match.similarity}%` }}
            />
          </div>
          <span className="w-10 text-right text-xs tabular-nums text-muted-foreground">
            {t('percent', { value: match.similarity })}
          </span>
        </div>
        {match.reason && <p className="text-sm text-muted-foreground">{match.reason}</p>}
        <p className="text-xs text-muted-foreground">
          {match.item.wear_count > 0
            ? t('wornTimes', { count: match.item.wear_count })
            : t('neverWorn')}
        </p>
      </div>
    </Link>
  );
}

function Result({
  result,
  onReset,
  onAdd,
  adding,
  added,
}: {
  result: ShoppingCheckResult;
  onReset: () => void;
  onAdd: () => void;
  adding: boolean;
  added: boolean;
}) {
  const t = useTranslations('shopping');
  const title = useItemTitle();
  const style = VERDICT_STYLE[result.verdict];
  const VerdictIcon = style.icon;

  return (
    <div className="space-y-4">
      <div className={cn('flex gap-3 rounded-lg border p-4', style.className)}>
        <VerdictIcon className="mt-0.5 h-6 w-6 shrink-0" aria-hidden="true" />
        <div className="space-y-1">
          <p className="text-lg font-semibold">{t(`verdict.${result.verdict}`)}</p>
          {result.summary && <p className="text-sm text-foreground">{result.summary}</p>}
        </div>
      </div>

      <DetectedSummary detected={result.detected} />

      {result.wardrobe_size === 0 ? (
        <Alert>
          <AlertDescription>
            {t('emptyWardrobe')}{' '}
            <Link href="/dashboard/wardrobe" className="font-medium underline">
              {t('goToWardrobe')}
            </Link>
          </AlertDescription>
        </Alert>
      ) : (
        <Card>
          <CardContent className="space-y-2 p-3">
            <h2 className="px-1 pt-1 text-sm font-semibold">{t('matchesTitle')}</h2>
            {result.matches.length === 0 ? (
              <p className="px-1 pb-2 text-sm text-muted-foreground">{t('noMatches')}</p>
            ) : (
              result.matches.map((match) => <MatchRow key={match.item.id} match={match} />)
            )}
            {!result.visual_check && (
              <p className="px-1 pb-1 text-xs text-muted-foreground">{t('tagsOnly')}</p>
            )}
          </CardContent>
        </Card>
      )}

      {result.pairs_with.length > 0 && (
        <Card>
          <CardContent className="space-y-3 p-3">
            <h2 className="px-1 pt-1 text-sm font-semibold">{t('pairsTitle')}</h2>
            <div className="flex gap-3 overflow-x-auto pb-1">
              {result.pairs_with.map((item) => (
                <Link
                  key={item.id}
                  href={`/dashboard/wardrobe?item=${item.id}`}
                  className="w-20 shrink-0 space-y-1"
                >
                  <Thumb item={item} className="h-20 w-20" />
                  <p className="line-clamp-2 text-xs text-muted-foreground">{title(item)}</p>
                </Link>
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      <div className="flex flex-col gap-2 sm:flex-row">
        <Button className="flex-1" onClick={onReset}>
          <RotateCcw className="mr-2 h-4 w-4" aria-hidden="true" />
          {t('checkAnother')}
        </Button>
        <Button variant="outline" className="flex-1" onClick={onAdd} disabled={adding || added}>
          {adding ? (
            <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />
          ) : (
            <ShoppingBag className="mr-2 h-4 w-4" aria-hidden="true" />
          )}
          {added ? t('added') : t('boughtIt')}
        </Button>
      </div>
    </div>
  );
}

export default function ShoppingCheckPage() {
  const t = useTranslations('shopping');
  const describeError = useDescribeError();
  const check = useShoppingCheck();
  const createItem = useCreateItem();
  const cameraInput = useRef<HTMLInputElement>(null);
  const galleryInput = useRef<HTMLInputElement>(null);
  const [photo, setPhoto] = useState<File | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const [added, setAdded] = useState(false);

  useEffect(() => {
    if (!photo) {
      setPreview(null);
      return;
    }
    const url = URL.createObjectURL(photo);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [photo]);

  const onPick = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    setPhoto(file);
    setAdded(false);
    check.reset();
    check.mutate(file);
  };

  const reset = () => {
    setPhoto(null);
    setAdded(false);
    check.reset();
  };

  const addToWardrobe = () => {
    if (!photo) return;
    const formData = new FormData();
    formData.append('image', photo, photo.name || 'shop-photo.jpg');
    createItem.mutate(formData, {
      onSuccess: () => {
        setAdded(true);
        toast.success(t('addedToast'));
      },
      onError: (error) => toast.error(describeError(error, t('addFailed'))),
    });
  };

  return (
    <div className="mx-auto max-w-xl space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
          <ShoppingBag className="h-6 w-6 text-primary" aria-hidden="true" />
          {t('title')}
        </h1>
        <p className="text-muted-foreground">{t('subtitle')}</p>
      </div>

      <input
        ref={cameraInput}
        type="file"
        accept={PHOTO_ACCEPT}
        capture="environment"
        className="hidden"
        onChange={onPick}
      />
      <input
        ref={galleryInput}
        type="file"
        accept={PHOTO_ACCEPT}
        className="hidden"
        onChange={onPick}
      />

      {preview && (
        <div className="relative mx-auto aspect-[3/4] w-full max-w-xs overflow-hidden rounded-lg bg-muted">
          <Image src={preview} alt={t('photoAlt')} fill className="object-cover" unoptimized />
          {check.isPending && (
            <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-background/70 text-sm font-medium">
              <Loader2 className="h-8 w-8 animate-spin text-primary" aria-hidden="true" />
              {t('checking')}
            </div>
          )}
        </div>
      )}

      {check.isError && (
        <Alert variant="destructive">
          <AlertDescription>{describeError(check.error, t('failed'))}</AlertDescription>
        </Alert>
      )}

      {check.data ? (
        <Result
          result={check.data}
          onReset={reset}
          onAdd={addToWardrobe}
          adding={createItem.isPending}
          added={added}
        />
      ) : (
        !check.isPending && (
          <div className="flex flex-col gap-3">
            <Button size="lg" className="h-16 text-base" onClick={() => cameraInput.current?.click()}>
              <Camera className="mr-2 h-6 w-6" aria-hidden="true" />
              {t('takePhoto')}
            </Button>
            <Button variant="outline" onClick={() => galleryInput.current?.click()}>
              <ImageIcon className="mr-2 h-4 w-4" aria-hidden="true" />
              {t('choosePhoto')}
            </Button>
            <p className="text-center text-xs text-muted-foreground">{t('hint')}</p>
          </div>
        )
      )}
    </div>
  );
}
