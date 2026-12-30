import json
import os
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import Any

import pytest
from libvips import require_libvips

from app.modules.catalog.domain.enums import ImageSize
from app.modules.catalog.infrastructure.image_processing import VipsImageProcessor
from app.modules.catalog.service.dto import ProcessedImageDTO
from app.modules.catalog.service.exceptions import ImageRejectedError

BACKEND = Path(__file__).resolve().parents[1]
PHOTOS = BACKEND / "tests" / "photos"
JPEG_HEAD = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01"
RED, GREEN = (200, 30, 30), (30, 200, 30)


@pytest.fixture
def vips() -> Any:
    require_libvips()
    import pyvips

    return pyvips


def _halves(vips: Any, width: int, height: int) -> Any:
    left = vips.Image.black(width // 2, height, bands=3) + list(GREEN)
    right = vips.Image.black(width - width // 2, height, bands=3) + list(RED)
    return left.join(right, "horizontal").cast("uchar").copy(interpretation="srgb")


def _open(vips: Any, content: bytes) -> Any:
    return vips.Image.webpload_buffer(content)


def _near(pixel: list[float], colour: tuple[int, int, int], tolerance: int = 12) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(pixel[:3], colour, strict=True))


async def _process(source: Path) -> ProcessedImageDTO:
    return await VipsImageProcessor().process(source)


async def _reason(source: Path, processor: VipsImageProcessor | None = None) -> str:
    with pytest.raises(ImageRejectedError) as rejected:
        await (processor or VipsImageProcessor()).process(source)
    return rejected.value.reason


@pytest.mark.parametrize("suffix", ["jpg", "png", "webp"])
async def test_allowed_formats_become_two_webps(vips: Any, tmp_path: Path, suffix: str) -> None:
    source = tmp_path / f"photo.{suffix}"
    _halves(vips, 2048, 1024).write_to_file(str(source))

    processed = await _process(source)

    assert (processed.width, processed.height) == (1280, 640)
    sizes = {
        size: (_open(vips, content).width, _open(vips, content).height)
        for size, content in processed.variants.items()
    }
    assert sizes == {ImageSize.SMALL: (400, 200), ImageSize.LARGE: (1280, 640)}
    assert _near(_open(vips, processed.variants[ImageSize.LARGE])(10, 10), GREEN)


async def test_turned_photo_is_put_upright_and_loses_its_metadata(
    vips: Any, tmp_path: Path
) -> None:
    source = tmp_path / "photo.jpg"

    image = _halves(vips, 600, 300).copy()
    image.set_type(vips.GValue.gint_type, "orientation", 6)
    image.set_type(vips.GValue.gstr_type, "exif-ifd0-Make", "SecretPhone")
    image.set_type(vips.GValue.gstr_type, "exif-ifd3-GPSLatitude", "55/1 45/1 0/1")
    image.jpegsave(str(source))
    assert b"SecretPhone" in source.read_bytes()

    processed = await _process(source)

    assert (processed.width, processed.height) == (300, 600)
    for content in processed.variants.values():
        image = _open(vips, content)
        assert _near(image(image.width // 2, 5), GREEN)
        assert _near(image(image.width // 2, image.height - 5), RED)
        assert not [name for name in image.get_fields() if "exif" in name or "xmp" in name]
        assert b"SecretPhone" not in content


async def test_photo_from_a_phone_in_heic_is_read_upright_without_gps(vips: Any) -> None:
    processed = await _process(PHOTOS / "rotated_with_gps.heic")

    assert (processed.width, processed.height) == (240, 320)
    for content in processed.variants.values():
        image = _open(vips, content)
        assert _near(image(120, 5), GREEN)
        assert _near(image(120, 315), RED)
        assert not [name for name in image.get_fields() if "exif" in name]


async def test_heic_with_several_pictures_gives_the_primary_one(vips: Any) -> None:
    processed = await _process(PHOTOS / "primary_second.heic")

    assert (processed.width, processed.height) == (240, 160)
    assert _near(_open(vips, processed.variants[ImageSize.LARGE])(100, 100), (30, 30, 200))


async def test_animation_gives_only_its_first_frame(vips: Any, tmp_path: Path) -> None:
    source = tmp_path / "animation.webp"
    first = _halves(vips, 100, 80)
    frames = first.join(first.invert(), "vertical").copy()
    frames.set_type(vips.GValue.gint_type, "page-height", 80)
    frames.webpsave(str(source))
    assert vips.Image.webpload(str(source), n=-1).height == 160

    processed = await _process(source)

    assert (processed.width, processed.height) == (100, 80)
    assert _near(_open(vips, processed.variants[ImageSize.LARGE])(5, 5), GREEN)


async def test_wide_colours_are_converted_and_the_profile_is_dropped(
    vips: Any, tmp_path: Path
) -> None:
    source = tmp_path / "p3.png"
    _halves(vips, 200, 100).icc_transform("p3", input_profile="srgb").pngsave(str(source))
    raw = vips.Image.pngload(str(source))
    assert "icc-profile-data" in raw.get_fields()
    assert not _near(raw(5, 5), GREEN)

    processed = await _process(source)

    image = _open(vips, processed.variants[ImageSize.LARGE])
    assert _near(image(5, 5), GREEN)
    assert "icc-profile-data" not in image.get_fields()


async def test_small_picture_is_not_enlarged(vips: Any, tmp_path: Path) -> None:
    source = tmp_path / "small.png"
    _halves(vips, 300, 200).pngsave(str(source))

    processed = await _process(source)

    assert (processed.width, processed.height) == (300, 200)
    assert _open(vips, processed.variants[ImageSize.SMALL]).width == 300


@pytest.mark.parametrize(
    "content",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"><rect/></svg>',
        b"%PDF-1.7\n",
        b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00;",
        b"\x00" * 4096,
        b"",
    ],
    ids=["svg", "pdf", "gif", "zeros", "empty"],
)
async def test_file_of_another_kind_is_refused_whatever_its_name(
    tmp_path: Path, content: bytes
) -> None:
    source = tmp_path / "photo.jpg"
    source.write_bytes(content)

    assert await _reason(source) == "unsupported_format"


def test_child_opens_a_file_only_as_the_detected_format(vips: Any, tmp_path: Path) -> None:
    source = tmp_path / "photo.jpg"
    source.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"/>')
    script = VipsImageProcessor()._script

    outcome = subprocess.run(
        [sys.executable, "-I", script, source, "jpeg", "1280,400", tmp_path],
        capture_output=True,
        check=False,
    )

    assert outcome.returncode != 0
    assert b"VipsJpeg" in outcome.stderr
    assert not (tmp_path / "1280.webp").exists()


async def test_broken_jpeg_is_refused(vips: Any, tmp_path: Path) -> None:
    source = tmp_path / "photo.jpg"
    noise = vips.Image.gaussnoise(800, 800).cast("uchar")
    noise.jpegsave(str(source))
    source.write_bytes(source.read_bytes()[:20_000])

    assert await _reason(source) == "decode_error"


def _png_bomb(side: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return len(data).to_bytes(4) + kind + data + zlib.crc32(kind + data).to_bytes(4)

    header = side.to_bytes(4) + side.to_bytes(4) + b"\x08\x02\x00\x00\x00"
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"\x00" * 1000))
        + chunk(b"IEND", b"")
    )


async def test_huge_picture_in_a_small_file_is_refused_by_its_header(
    vips: Any, tmp_path: Path
) -> None:
    source = tmp_path / "bomb.png"
    source.write_bytes(_png_bomb(20_000))
    started = time.monotonic()

    assert await _reason(source) == "too_many_pixels"
    assert time.monotonic() - started < 5


def _child(tmp_path: Path, body: str) -> VipsImageProcessor:
    script = tmp_path / "child.py"
    script.write_text(
        "import json, os, sys, time\nfrom pathlib import Path\n"
        "source, image_format, sizes, out = sys.argv[1:]\nout = Path(out)\n"
        'webp = b"RIFF\\0\\0\\0\\0WEBP"\n'
        "def finish(width=1, height=1):\n"
        '    (out / "result.json").write_text(json.dumps({"width": width, "height": height}))\n'
        + body
    )
    return VipsImageProcessor(timeout_seconds=10, script=script)


@pytest.fixture
def jpeg(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    source.write_bytes(JPEG_HEAD)
    return source


GOOD = '(out / "1280.webp").write_bytes(webp)\n(out / "400.webp").write_bytes(webp)\nfinish()\n'


async def test_honest_child_is_believed(tmp_path: Path, jpeg: Path) -> None:
    processed = await _child(tmp_path, GOOD).process(jpeg)

    assert (processed.width, processed.height) == (1, 1)
    assert set(processed.variants) == set(ImageSize)


@pytest.mark.parametrize(
    "body",
    [
        "",
        "sys.exit(3)\n",
        "os.kill(os.getpid(), 9)\n",
        "finish()\n",
        GOOD + '(out / "result.json").write_text("[]")\n',
        GOOD + '(out / "result.json").write_text("{" * 5000)\n',
        GOOD + "finish(100000, 1)\n",
        GOOD + "finish(0, 1)\n",
        GOOD + '(out / "400.webp").write_bytes(b"<html>" * 9)\n',
        GOOD + '(out / "400.webp").unlink()\nos.mkfifo(out / "400.webp")\n',
        GOOD + '(out / "400.webp").write_bytes(webp + bytes(10 * 1024 * 1024))\n',
    ],
    ids=[
        "nothing",
        "error",
        "killed",
        "no_files",
        "odd_json",
        "long_json",
        "huge_size",
        "zero_size",
        "not_webp",
        "pipe",
        "too_big",
    ],
)
async def test_whatever_a_taken_over_child_leaves_is_refused(
    tmp_path: Path, jpeg: Path, body: str
) -> None:
    assert await _reason(jpeg, _child(tmp_path, body)) == "decode_error"


async def test_link_to_a_foreign_file_is_not_followed(tmp_path: Path, jpeg: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_bytes(b"RIFF\0\0\0\0WEBPsecret")
    body = GOOD + f'(out / "400.webp").unlink()\n(out / "400.webp").symlink_to({str(secret)!r})\n'

    assert await _reason(jpeg, _child(tmp_path, body)) == "decode_error"


async def test_child_sees_no_environment_of_the_worker(
    tmp_path: Path, jpeg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STORAGE__WORKER_SECRET_KEY", "hidden")
    monkeypatch.setenv("DB__PASSWORD", "hidden")
    report = tmp_path / "environment.json"
    body = GOOD + f"Path({str(report)!r}).write_text(json.dumps([dict(os.environ), sys.path]))\n"

    await _child(tmp_path, body).process(jpeg)

    environment, import_path = json.loads(report.read_text())
    assert environment["VIPS_CONCURRENCY"] == "1"
    assert not [name for name in environment if "__" in name and not name.startswith("__CF")]
    assert str(BACKEND) not in import_path


async def test_hanging_child_is_killed_even_when_the_worker_has_threads(
    tmp_path: Path, jpeg: Path
) -> None:
    pid_file, stop = tmp_path / "pid", threading.Event()
    body = f"Path({str(pid_file)!r}).write_text(str(os.getpid()))\ntime.sleep(60)\n"
    processor = _child(tmp_path, body)
    processor._timeout_seconds = 1
    thread = threading.Thread(target=stop.wait)
    thread.start()
    started = time.monotonic()

    try:
        assert await _reason(jpeg, processor) == "timeout"
    finally:
        stop.set()
        thread.join()

    assert time.monotonic() - started < 5
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


def _run(code: str, **options: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, **options
    )


@pytest.fixture
def _linux() -> None:
    if sys.platform != "linux":
        pytest.skip("process limits and /proc are a matter of Linux")


READ_PARENT = (
    "import subprocess, sys\n{prepare}\n"
    "code = \"import os; print(open(f'/proc/{{os.getppid()}}/environ').read())\"\n"
    "print(subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env={{}}))"
)
FORBID = "from app.core.hardening import forbid_process_inspection as f; f()"


@pytest.mark.usefixtures("_linux")
@pytest.mark.parametrize(("prepare", "visible"), [("", True), (FORBID, False)])
def test_child_cannot_read_the_environment_of_a_hardened_worker(
    prepare: str, visible: bool
) -> None:
    outcome = _run(
        READ_PARENT.format(prepare=prepare),
        env={**os.environ, "DB__PASSWORD": "hidden-value"},
        cwd=BACKEND,
    )

    assert outcome.returncode == 0, outcome.stderr
    assert ("hidden-value" in outcome.stdout) is visible
    assert ("PermissionError" in outcome.stdout) is not visible


@pytest.mark.usefixtures("_linux")
def test_child_cannot_take_more_memory_than_allowed() -> None:
    def take(megabytes: int) -> str:
        return (
            "import runpy\n"
            f"child = runpy.run_path({str(VipsImageProcessor()._script)!r})\n"
            "child['_limit_resources']()\n"
            f"bytearray({megabytes} * 1024 * 1024)"
        )

    assert _run(take(500)).returncode == 0
    assert "MemoryError" in _run(take(1100)).stderr
