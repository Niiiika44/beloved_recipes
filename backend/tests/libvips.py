import ctypes.util
import os

import pytest


def require_libvips() -> None:
    if ctypes.util.find_library("vips") is None:
        if os.environ.get("CI"):
            pytest.fail("libvips must be installed in CI")
        pytest.skip("libvips is not installed")
