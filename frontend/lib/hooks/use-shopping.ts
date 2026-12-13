import { useMutation } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { API_BASE_PATH, apiErrorFromBody, getAccessToken, networkErrorNow } from '@/lib/api';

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

export interface ShoppingCheckResult {
  detected: DetectedGarment;
  matches: ShoppingMatch[];
  pairs_with: OwnedItemRef[];
  verdict: ShoppingVerdict;
  summary: string | null;
  visual_check: boolean;
  wardrobe_size: number;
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

/** Compares a photo taken in a shop with the wardrobe. The server stores nothing. */
export function useShoppingCheck() {
  const { data: session } = useSession();

  return useMutation({
    meta: { toastsOwnErrors: true },
    mutationFn: async (photo: File): Promise<ShoppingCheckResult> => {
      const upload = await shrinkPhoto(photo);
      const formData = new FormData();
      formData.append('image', upload, upload.name || 'shop-photo.jpg');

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
