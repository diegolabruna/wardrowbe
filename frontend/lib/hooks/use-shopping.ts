import { useMutation, useQuery } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { API_BASE_PATH, api, apiErrorFromBody, getAccessToken, networkErrorNow } from '@/lib/api';
import { useSetTokenIfAvailable } from '@/lib/hooks/use-session-token';
import { queryKeys } from '@/lib/hooks/query-keys';

export type ShoppingVerdict = 'skip' | 'consider' | 'buy';
export type ShoppingMatchLevel = 'same' | 'similar' | 'different';

export interface OwnedItemRef {
  id: string;
  type: string;
  subtype: string | null;
  name: string | null;
  brand: string | null;
  primary_color: string | null;
  image_url: string;
  thumbnail_url: string | null;
  wear_count: number;
  last_worn_at: string | null;
}

export interface ShoppingMatch {
  item: OwnedItemRef;
  similarity: number;
  level: ShoppingMatchLevel;
  reason: string | null;
}

export interface DetectedGarment {
  type: string;
  subtype: string | null;
  primary_color: string | null;
  colors: string[];
  pattern: string | null;
  material: string | null;
  style: string[];
  formality: string | null;
  season: string[];
}

export type RecipientRelation = 'family' | 'friend';

/** Someone the shopper can check a present for. */
export interface ShoppingRecipient {
  id: string;
  display_name: string;
  avatar_url: string | null;
  relation: RecipientRelation;
}

export interface ShoppingCheckResult {
  detected: DetectedGarment;
  /** Empty for a friend: their garments stay hidden. */
  matches: ShoppingMatch[];
  pairs_with: OwnedItemRef[];
  verdict: ShoppingVerdict;
  summary: string | null;
  visual_check: boolean;
  /** null for a friend whose wardrobe has garments; 0 when there was nothing to compare with. */
  wardrobe_size: number | null;
  /** Whose wardrobe was checked; null for your own. */
  recipient: ShoppingRecipient | null;
}

export interface ShoppingCheckInput {
  photo: File;
  /** Check a present for this family member or friend; omitted for yourself. */
  forUserId?: string | null;
}

// Phone photos are 3-8 MB; the server shrinks them to 512 px for the model anyway, so sending
// a 1600 px JPEG keeps the check fast on a shop's patchy mobile signal.
const UPLOAD_MAX_PX = 1600;
const UPLOAD_QUALITY = 0.85;

export async function shrinkPhoto(file: File): Promise<File> {
  if (typeof createImageBitmap !== 'function' || typeof document === 'undefined') return file;
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' });
    const scale = Math.min(1, UPLOAD_MAX_PX / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    const context = canvas.getContext('2d');
    if (!context) return file;
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    const blob = await new Promise<Blob | null>((resolve) =>
      canvas.toBlob(resolve, 'image/jpeg', UPLOAD_QUALITY)
    );
    if (!blob || blob.size >= file.size) return file;
    return new File([blob], 'shop-photo.jpg', { type: 'image/jpeg' });
  } catch {
    // A format the browser cannot decode (HEIC outside Safari) goes up as it is; the server reads it.
    return file;
  }
}

/** Family members, then friends, the shopper can check a present for. */
export function useShoppingRecipients() {
  const { status } = useSession();
  useSetTokenIfAvailable();

  return useQuery({
    queryKey: queryKeys.shoppingRecipients,
    queryFn: () => api.get<ShoppingRecipient[]>('/shopping/recipients'),
    enabled: status !== 'loading',
  });
}

/** Compares a photo taken in a shop with a wardrobe. The server stores nothing. */
export function useShoppingCheck() {
  const { data: session } = useSession();

  return useMutation({
    meta: { toastsOwnErrors: true },
    mutationFn: async ({ photo, forUserId }: ShoppingCheckInput): Promise<ShoppingCheckResult> => {
      const upload = await shrinkPhoto(photo);
      const formData = new FormData();
      formData.append('image', upload, upload.name || 'shop-photo.jpg');
      if (forUserId) formData.append('for_user_id', forUserId);

      const token = session?.accessToken || getAccessToken();
      let response: Response;
      try {
        response = await fetch(`${API_BASE_PATH}/shopping/check`, {
          method: 'POST',
          body: formData,
          credentials: 'include',
          headers: token ? { Authorization: `Bearer ${token}` } : undefined,
        });
      } catch {
        throw networkErrorNow();
      }

      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw apiErrorFromBody(response.status, data);
      }
      return response.json();
    },
  });
}
