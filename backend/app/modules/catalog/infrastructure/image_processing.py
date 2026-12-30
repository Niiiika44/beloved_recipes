import asyncio
import json
import os
import stat
import subprocess
import sys
import tempfile
from enum import StrEnum
from pathlib import Path

from app.modules.catalog.domain.enums import ImageSize
from app.modules.catalog.service.dto import ProcessedImageDTO
from app.modules.catalog.service.exceptions import ImageRejectedError

PROCESS_TIMEOUT_SECONDS = 30.0
CHILD_SCRIPT = Path(__file__).with_name("image_processing_child.py")
CHILD_ENVIRONMENT = {"VIPS_CONCURRENCY": "1"}
SIGNATURE_BYTES = 12
RESULT_MAX_BYTES = 1024
VARIANT_MAX_BYTES = 10 * 1024 * 1024
HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}


class ImageFormat(StrEnum):
    JPEG = "jpeg"
    PNG = "png"
    WEBP = "webp"
    HEIF = "heif"


def detect_format(head: bytes) -> ImageFormat | None:
    if head.startswith(b"\xff\xd8\xff"):
        return ImageFormat.JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ImageFormat.PNG
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ImageFormat.WEBP
    if head[4:8] == b"ftyp" and head[8:12] in HEIF_BRANDS:
        return ImageFormat.HEIF
    return None


def _read_output(path: Path, max_bytes: int) -> bytes:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise ImageRejectedError("decode_error") from exc
    with open(descriptor, "rb") as file:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ImageRejectedError("decode_error")
        content = file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ImageRejectedError("decode_error")
    return content


def _read_variant(path: Path) -> bytes:
    content = _read_output(path, VARIANT_MAX_BYTES)
    if detect_format(content[:SIGNATURE_BYTES]) is not ImageFormat.WEBP:
        raise ImageRejectedError("decode_error")
    return content


class VipsImageProcessor:
    def __init__(
        self, timeout_seconds: float = PROCESS_TIMEOUT_SECONDS, script: Path = CHILD_SCRIPT
    ):
        self._timeout_seconds = timeout_seconds
        self._script = script

    async def process(self, source: Path) -> ProcessedImageDTO:
        return await asyncio.to_thread(self._process, source)

    def _process(self, source: Path) -> ProcessedImageDTO:
        with source.open("rb") as file:
            image_format = detect_format(file.read(SIGNATURE_BYTES))
        if image_format is None:
            raise ImageRejectedError("unsupported_format")
        with tempfile.TemporaryDirectory() as directory:
            out_dir = Path(directory)
            self._run_child(source, image_format, out_dir)
            return self._collect(out_dir)

    def _run_child(self, source: Path, image_format: ImageFormat, out_dir: Path) -> None:
        sizes = ",".join(size.value for size in ImageSize)
        try:
            subprocess.run(  # noqa: S603
                [sys.executable, "-I", self._script, source, image_format.value, sizes, out_dir],
                env=CHILD_ENVIRONMENT,
                cwd=out_dir,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=self._timeout_seconds,
                check=True,
            )
        except subprocess.TimeoutExpired as exc:
            raise ImageRejectedError("timeout") from exc
        except subprocess.CalledProcessError as exc:
            raise ImageRejectedError("decode_error") from exc

    def _collect(self, out_dir: Path) -> ProcessedImageDTO:
        content = _read_output(out_dir / "result.json", RESULT_MAX_BYTES)
        try:
            result = json.loads(content)
            if result.get("rejected") == "too_many_pixels":
                raise ImageRejectedError("too_many_pixels")
            width, height = int(result["width"]), int(result["height"])
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ImageRejectedError("decode_error") from exc
        longest = max(int(size.value) for size in ImageSize)
        if not (1 <= width <= longest and 1 <= height <= longest):
            raise ImageRejectedError("decode_error")
        return ProcessedImageDTO(
            width=width,
            height=height,
            variants={size: _read_variant(out_dir / f"{size.value}.webp") for size in ImageSize},
        )
