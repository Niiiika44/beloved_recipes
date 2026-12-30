import json
import resource
import sys
from pathlib import Path

MAX_PIXELS = 100_000_000
WEBP_QUALITY = 78
MEMORY_BYTES = 1024 * 1024 * 1024
OUTPUT_FILE_BYTES = 10 * 1024 * 1024


def _limit_resources() -> None:
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_FSIZE, (OUTPUT_FILE_BYTES, OUTPUT_FILE_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _process(source: str, image_format: str, sizes: list[int], out_dir: Path) -> dict[str, object]:
    import pyvips

    pyvips.block_untrusted_set(True)
    loaders = {
        "jpeg": pyvips.Image.jpegload,
        "png": pyvips.Image.pngload,
        "webp": pyvips.Image.webpload,
        "heif": pyvips.Image.heifload,
    }
    image = loaders[image_format](source, access="sequential", fail_on="error")
    if image.width * image.height > MAX_PIXELS:
        return {"rejected": "too_many_pixels"}
    largest, *smaller = sorted(sizes, reverse=True)
    large = image.thumbnail_image(
        largest, height=largest, size="down", export_profile="srgb"
    ).copy_memory()
    variants = {largest: large}
    for size in smaller:
        variants[size] = large.thumbnail_image(size, height=size, size="down")
    for size, variant in variants.items():
        variant.webpsave(
            str(out_dir / f"{size}.webp"), Q=WEBP_QUALITY, keep=pyvips.enums.ForeignKeep.NONE
        )
    return {"width": large.width, "height": large.height}


def main() -> None:
    _limit_resources()
    source, image_format, sizes, out = sys.argv[1:]
    out_dir = Path(out)
    result = _process(source, image_format, [int(size) for size in sizes.split(",")], out_dir)
    (out_dir / "result.json").write_text(json.dumps(result))


if __name__ == "__main__":
    main()
