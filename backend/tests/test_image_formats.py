import pytest

from app.modules.catalog.infrastructure.image_processing import ImageFormat, detect_format


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01", ImageFormat.JPEG),
        (b"\x89PNG\r\n\x1a\n\x00\x00\x00\r", ImageFormat.PNG),
        (b"RIFF\x10\x00\x00\x00WEBP", ImageFormat.WEBP),
        *[
            (b"\x00\x00\x00\x18ftyp" + brand, ImageFormat.HEIF)
            for brand in (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1")
        ],
    ],
)
def test_allowed_formats_are_known_by_their_first_bytes(head: bytes, expected: ImageFormat) -> None:
    assert detect_format(head) is expected


@pytest.mark.parametrize(
    "head",
    [
        b"",
        b"\x00" * 12,
        b'<svg xmlns="',
        b"<?xml versio",
        b"<!DOCTYPE ht",
        b"GIF89a\x01\x00\x01\x00\x00\x00",
        b"%PDF-1.7\n%\xe2\xe3",
        b"II*\x00\x08\x00\x00\x00\x00\x00\x00\x00",
        b"\x00\x00\x00\x18ftypavif",
        b"\x00\x00\x00\x18ftypisom",
        b"RIFF\x10\x00\x00\x00WAVE",
        b"RIFF",
        b" \xff\xd8\xff\xe0\x00\x10JFIF\x00",
        b"\x89PNG\n\x1a\n\x00\x00\x00\r\x00",
    ],
)
def test_everything_else_is_unknown(head: bytes) -> None:
    assert detect_format(head) is None
