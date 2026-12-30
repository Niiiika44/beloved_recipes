from typing import Literal

ImageRejection = Literal["unsupported_format", "too_many_pixels", "decode_error", "timeout"]


class ImageRejectedError(Exception):
    def __init__(self, reason: ImageRejection):
        super().__init__(reason)
        self.reason = reason
