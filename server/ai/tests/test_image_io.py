import io
import struct
import zlib
from pathlib import Path

import pytest
from PIL import Image

from screen_classifier import InvalidImageError, ScreenClassifierError
from screen_classifier.image_io import MAX_PIXELS, load_image


def encode(image: Image.Image, fmt: str = "PNG", **params: object) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **params)
    return buffer.getvalue()


def small_png(size: tuple[int, int] = (40, 30)) -> bytes:
    return encode(Image.new("RGB", size, (10, 120, 200)))


def png_claiming_size(width: int, height: int) -> bytes:
    """A tiny valid PNG whose header says it is width x height.

    Pillow reads only the header when it opens a file, so this tests the size
    check without making a huge image in memory.
    """
    data = bytearray(small_png((1, 1)))
    # Bytes 8-32 are the IHDR chunk: length (4), type (4), data (13), CRC (4).
    ihdr = bytearray(data[16:29])
    ihdr[0:8] = struct.pack(">II", width, height)
    data[16:29] = ihdr
    data[29:33] = struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    return bytes(data)


# --- accepted inputs --------------------------------------------------------


def test_path_object(tmp_path: Path) -> None:
    path = tmp_path / "shot.png"
    path.write_bytes(small_png())
    image = load_image(path)
    assert image.mode == "RGB"
    assert image.size == (40, 30)


def test_path_string(tmp_path: Path) -> None:
    path = tmp_path / "shot.png"
    path.write_bytes(small_png())
    assert load_image(str(path)).size == (40, 30)


def test_bytes() -> None:
    image = load_image(small_png())
    assert image.mode == "RGB"
    assert image.getpixel((0, 0)) == (10, 120, 200)


def test_bytearray() -> None:
    assert load_image(bytearray(small_png())).size == (40, 30)


def test_bytes_io() -> None:
    assert load_image(io.BytesIO(small_png())).size == (40, 30)


def test_file_opened_in_binary_mode(tmp_path: Path) -> None:
    path = tmp_path / "shot.png"
    path.write_bytes(small_png())
    with path.open("rb") as f:
        assert load_image(f).size == (40, 30)


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP", "BMP"])
def test_supported_formats(fmt: str) -> None:
    data = encode(Image.new("RGB", (16, 8), "white"), fmt)
    image = load_image(data)
    assert image.mode == "RGB"
    assert image.size == (16, 8)


def test_pil_image_is_converted_without_changing_the_original() -> None:
    original = Image.new("RGBA", (5, 4), (1, 2, 3, 0))
    image = load_image(original)
    assert image.mode == "RGB"
    assert image is not original
    assert original.mode == "RGBA"


def test_rgba_png_becomes_rgb() -> None:
    data = encode(Image.new("RGBA", (8, 8), (200, 100, 50, 128)))
    image = load_image(data)
    assert image.mode == "RGB"
    assert image.getpixel((0, 0)) == (200, 100, 50)


@pytest.mark.parametrize("mode", ["L", "P", "1"])
def test_other_modes_become_rgb(mode: str) -> None:
    assert load_image(encode(Image.new(mode, (8, 8)))).mode == "RGB"


def test_exif_rotation_is_applied() -> None:
    image = Image.new("RGB", (40, 20), "white")
    exif = image.getexif()
    exif[0x0112] = 6  # orientation: rotate 90 degrees to display
    data = encode(image, "JPEG", exif=exif)
    assert load_image(data).size == (20, 40)


def test_image_at_the_pixel_limit_header_is_accepted_up_to_decoding() -> None:
    # The header passes the size check; the fake file then fails to decode.
    # The message shows it got past the size check.
    with pytest.raises(InvalidImageError, match="cannot read"):
        load_image(png_claiming_size(10_000, MAX_PIXELS // 10_000))


# --- rejected inputs --------------------------------------------------------


def test_invalid_image_error_is_a_screen_classifier_error() -> None:
    assert issubclass(InvalidImageError, ScreenClassifierError)


@pytest.mark.parametrize(
    "src",
    [b"", bytearray(), io.BytesIO(b"")],
    ids=["bytes", "bytearray", "BytesIO"],
)
def test_empty_input(src: bytes | bytearray | io.BytesIO) -> None:
    with pytest.raises(InvalidImageError, match="empty"):
        load_image(src)


def test_empty_file(tmp_path: Path) -> None:
    path = tmp_path / "empty.png"
    path.write_bytes(b"")
    with pytest.raises(InvalidImageError, match="empty"):
        load_image(path)


def test_bytes_that_are_not_an_image() -> None:
    with pytest.raises(InvalidImageError, match="cannot read"):
        load_image(b"this is not an image at all")


def test_truncated_image() -> None:
    data = encode(Image.effect_noise((200, 200), 64).convert("RGB"))
    with pytest.raises(InvalidImageError, match="cannot read"):
        load_image(data[: len(data) // 2])


@pytest.mark.parametrize("fmt", ["GIF", "TIFF"])
def test_unsupported_format(fmt: str) -> None:
    with pytest.raises(InvalidImageError, match="cannot read"):
        load_image(encode(Image.new("RGB", (8, 8)), fmt))


def test_oversized_image_header_is_rejected_before_decoding() -> None:
    with pytest.raises(InvalidImageError, match="too large"):
        load_image(png_claiming_size(10_000, MAX_PIXELS // 10_000 + 1))


def test_decompression_bomb_header_is_rejected() -> None:
    # Pillow itself refuses this size when it opens the file.
    with pytest.raises(InvalidImageError):
        load_image(png_claiming_size(20_000, 20_000))


def test_oversized_pil_image() -> None:
    # Mode "1" uses one bit per pixel, so this stays about 6 MB in memory.
    image = Image.new("1", (10_000, MAX_PIXELS // 10_000 + 1))
    with pytest.raises(InvalidImageError, match="too large"):
        load_image(image)


def test_zero_size_pil_image() -> None:
    with pytest.raises(InvalidImageError, match="no pixels"):
        load_image(Image.new("RGB", (0, 0)))


def test_file_opened_in_text_mode(tmp_path: Path) -> None:
    path = tmp_path / "shot.txt"
    path.write_text("not binary", encoding="utf-8")
    with path.open(encoding="utf-8") as f, pytest.raises(InvalidImageError, match="binary"):
        load_image(f)  # type: ignore[arg-type]


def test_missing_file_raises_os_error(tmp_path: Path) -> None:
    # A missing file is a storage problem, not a bad image, so it is not wrapped.
    with pytest.raises(FileNotFoundError):
        load_image(tmp_path / "missing.png")


def test_wrong_input_type() -> None:
    with pytest.raises(TypeError, match="int"):
        load_image(42)  # type: ignore[arg-type]
