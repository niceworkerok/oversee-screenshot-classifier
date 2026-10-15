"""Turn the caller's input into an RGB Pillow image.

See specs/screenshot-classifier/design.md section 4.2. Nothing here writes to
disk (spec NFR-6).
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import BinaryIO

from PIL import Image, ImageOps

from screen_classifier.errors import InvalidImageError

ImageSource = str | Path | bytes | bytearray | BinaryIO | Image.Image

# Spec §5. Other formats are refused, which also keeps rarely used decoders away
# from untrusted bytes.
SUPPORTED_FORMATS = ("PNG", "JPEG", "WEBP", "BMP")

# Decompression bomb guard: a small file can claim a huge size and fill the
# memory when decoded. One 8K monitor is about 33 megapixels.
MAX_PIXELS = 50_000_000


def load_image(src: ImageSource) -> Image.Image:
    """Return src as an RGB image, or raise InvalidImageError.

    A file path that does not exist raises the normal OSError (for example
    FileNotFoundError), because that is a storage problem, not a bad image.
    """
    if isinstance(src, Image.Image):
        return _to_rgb(src)
    return _decode(_read_bytes(src))


def _read_bytes(src: object) -> bytes:
    if isinstance(src, (str, Path)):
        return Path(src).read_bytes()
    if isinstance(src, (bytes, bytearray)):
        return bytes(src)
    read = getattr(src, "read", None)
    if callable(read):
        data = read()
        if not isinstance(data, (bytes, bytearray)):
            raise InvalidImageError("the file must be opened in binary mode ('rb')")
        return bytes(data)
    raise TypeError(
        "expected a file path, bytes, a binary file object, or a PIL image, "
        f"got {type(src).__name__}"
    )


def _decode(data: bytes) -> Image.Image:
    if not data:
        raise InvalidImageError("the image is empty (0 bytes)")
    try:
        # open() reads only the header, so the size check below runs before
        # the pixels are decoded.
        image = Image.open(io.BytesIO(data), formats=SUPPORTED_FORMATS)
        _check_size(image)
        image.load()
    except InvalidImageError:
        raise
    except Exception as e:
        # Pillow raises many error types for bad data (OSError, ValueError,
        # SyntaxError, DecompressionBombError, ...). FR-6: all of them mean
        # "not a usable image" and must not crash the caller.
        raise InvalidImageError(f"cannot read the image: {e}") from e
    return _to_rgb(image)


def _to_rgb(image: Image.Image) -> Image.Image:
    _check_size(image)
    try:
        # Phone photos store their rotation in EXIF instead of turning the pixels.
        image = ImageOps.exif_transpose(image)
        # Always a new image, so the caller's image is never changed.
        # Converting drops the alpha channel, which PNG screenshots often have.
        return image.convert("RGB")
    except Exception as e:
        raise InvalidImageError(f"cannot convert the image to RGB: {e}") from e


def _check_size(image: Image.Image) -> None:
    width, height = image.size
    if width <= 0 or height <= 0:
        raise InvalidImageError(f"the image has no pixels ({width}x{height})")
    if width * height > MAX_PIXELS:
        raise InvalidImageError(
            f"the image is too large ({width}x{height}); the limit is {MAX_PIXELS:,} pixels"
        )
