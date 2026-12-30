from pathlib import Path
from typing import Protocol

from app.modules.catalog.service.dto import ProcessedImageDTO


class ImageProcessor(Protocol):
    async def process(self, source: Path) -> ProcessedImageDTO: ...
