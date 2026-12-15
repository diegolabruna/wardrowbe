"""What RembgProvider's child process runs.

The child imports this module by name, so it stays light: importing anything under app.services
would load that package's __init__ (SQLAlchemy models, the AI client...) into the child for
nothing. rembg is imported here and only here: it is an optional extra (requirements-extras.txt),
and importing it in the worker itself would pin its libraries in the worker's memory for good.
"""

from PIL import Image, ImageFilter, ImageOps

# The mask is cleaned up at this size: the models answer at 320-1024px anyway, so a full-size
# pass would cost time and memory for no detail.
REFINE_PX = 1024
# A detached piece of the mask smaller than this share of the largest one is background the model
# picked up (a fold of the bedspread, a corner of the floor), not a second garment.
MIN_PIECE_SHARE = 0.05
# Gaps narrower than this share of the photo's longer side are closed, so a thin dark trim the
# model missed does not cut a sleeve off the body.
CLOSE_SHARE = 0.01

_session = None


def load_session(model: str) -> None:
    global _session
    from rembg import new_session

    _session = new_session(model)


def refine_mask(mask: Image.Image) -> Image.Image:
    """Turn the model's soft mask into a solid one with a soft edge, at the mask's own size.

    Segmentation models answer "how sure am I this pixel is the subject", and on fabric that
    resembles its background they are unsure across whole regions of the garment. Used as alpha,
    those 0.3-0.7 values blend the fabric with the new background color, which washes out or
    stains the garment and can erase a printed logo. A garment laid flat is one solid piece, so
    every pixel the model leans towards (>= 50%) counts in full, thin gaps are closed, stray
    specks of background are dropped, holes inside the garment are filled, and only the outline
    keeps a pixel or two of softness so it does not look cut with scissors.
    """
    import numpy as np
    from scipy import ndimage

    size = mask.size
    work = mask.convert("L")
    work.thumbnail((REFINE_PX, REFINE_PX), Image.Resampling.BILINEAR)
    solid = np.asarray(work) >= 128

    reach = max(1, round(CLOSE_SHARE * max(solid.shape)))
    # Eroding with border_value=1 keeps a garment that runs off the edge of the photo whole.
    solid = ndimage.binary_erosion(
        ndimage.binary_dilation(solid, iterations=reach), iterations=reach, border_value=1
    )

    labels, count = ndimage.label(solid)
    if count:
        sizes = ndimage.sum(solid, labels, range(1, count + 1))
        kept = 1 + np.flatnonzero(sizes >= MIN_PIECE_SHARE * sizes.max())
        solid = ndimage.binary_fill_holes(np.isin(labels, kept))

    refined = Image.fromarray(solid.astype(np.uint8) * 255).resize(size, Image.Resampling.BILINEAR)
    return refined.filter(ImageFilter.GaussianBlur(max(1.0, max(size) / 1600)))


def remove(image: Image.Image) -> Image.Image:
    """Cut the garment out of `image`, returned as RGBA with its colors untouched.

    The model sees an equalized copy: phone photos of a light garment on a light bed or floor
    squeeze both into a few similar tones, and u2net then keeps only part of the garment and
    blends the rest. Spreading the tones over the full range separates them, and it leaves
    photos with good contrast as they were. The saved colors come from the original.
    """
    from rembg import remove as rembg_remove

    mask = rembg_remove(ImageOps.equalize(image.convert("RGB")), session=_session, only_mask=True)
    cutout = image.convert("RGB")
    cutout.putalpha(refine_mask(mask).resize(cutout.size, Image.Resampling.BILINEAR))
    cutout.info.update(mask.info)
    return cutout
