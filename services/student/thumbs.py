"""
A tiny picture of a scanned page, for the app's Home list (D-072).

Made on request from the stored photo rather than kept in storage: the phone
caches each one, so it is asked for once, and there is no second copy to
remember when a scan or an account is deleted.
"""

import io
import logging

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

#: The box on Home is 40 x 50 points, up to 120 x 150 pixels on a phone.
THUMB_SIZE = (120, 150)

#: Refuse to decode more than this. A page the app sends is about 4 megapixels;
#: the ceiling stops a small file that unpacks into gigabytes.
MAX_DECODED_PIXELS = 25_000_000

#: The only decoders reachable from a student's file. No HEIC: Pillow cannot
#: read it, and the app shows its icon instead.
_FORMATS = ("JPEG", "PNG", "WEBP")


def make_thumbnail(image_bytes):
    """JPEG bytes of the page's top, cropped to THUMB_SIZE, or None."""
    try:
        with Image.open(io.BytesIO(image_bytes), formats=_FORMATS) as img:
            # A JPEG can be decoded at a fraction of its size, which keeps a
            # web server worker from unpacking a full photo to draw 40 points.
            img.draft("RGB", (THUMB_SIZE[0] * 2, THUMB_SIZE[1] * 2))
            if img.width * img.height > MAX_DECODED_PIXELS:
                logger.warning("Page image too large to thumbnail: %sx%s", img.width, img.height)
                return None
            upright = ImageOps.exif_transpose(img).convert("RGB")
            small = ImageOps.fit(upright, THUMB_SIZE, centering=(0.5, 0.0))
        out = io.BytesIO()
        small.save(out, "JPEG", quality=78, optimize=True)
        return out.getvalue()
    except Exception:
        logger.warning("Could not make a page thumbnail", exc_info=True)
        return None
