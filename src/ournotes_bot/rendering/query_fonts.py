# L3
# Input: Optional offline UI cache, packaged fallback face and measured text.
# Output: One face for both measurement and paint, preserving themed details.
# Pos: Rendering / shared query typography. No network or system font installation.
"""Read only a complete, approved cache. A missing pack is a normal installation."""
from contextvars import ContextVar
from functools import lru_cache, wraps
from hashlib import sha256
import json
import logging
import os
from stat import S_ISREG
from pathlib import Path

from PIL import ImageFont

# Same immutable snapshot as deploy/html-renderer/server.cjs.
_DIGESTS = {
    "bold.ttf": "a9c94bf11b8bafeb1a6d43bb2224bdcdf0c7f26d1358d886f086857dd5bb4459",
    "coverage.json": "5a58fbe9b94247289b955398ade8fe3317767633959d2738c17642fccc4c8741",
    "NotoSansJP-Regular.otf": "dff723ba59d57d136764a04b9b2d03205544f7cd785a711442d6d2d085ac5073",
    "Pretendard-SemiBold.otf": "c89bc43027dc7cde5726e96223376f8eec09302b2fc1f8147fd5b57cfc376118",
    "regular.ttf": "23d28bb72407dd4670b9e8e3ff9835f932873af523cd629cc117239d21ab5396"
}
_themed = ContextVar("themed_detail", default=False)
_log = logging.getLogger(__name__)


def themed_detail(render):
    """A detail must not change typography even when nested inside a list request."""
    @wraps(render)
    def original(*args, **kwargs):
        token = _themed.set(True)
        try:
            return render(*args, **kwargs)
        finally:
            _themed.reset(token)
    return original


def _stamp(file):
    info = file.stat(follow_symlinks=False)
    if not S_ISREG(info.st_mode) or info.st_size > 8_000_000:
        raise ValueError(file.name)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@lru_cache(maxsize=1)
def _pack():
    directory = os.environ.get("OURNOTES_QUERY_FONT_DIR")
    if not directory:
        return None
    root = Path(directory)
    try:
        if not root.is_absolute():
            raise ValueError("font-dir")
        files = {}
        for name, expected in _DIGESTS.items():
            file = root / name
            stamp = _stamp(file)
            data = file.read_bytes()
            if sha256(data).hexdigest() != expected:
                raise ValueError(name)
            if name == "coverage.json":
                coverage = {key: frozenset(chars) for key, chars in json.loads(data).items()}
            else:
                files[name] = (file, stamp)
        return files, coverage
    except (OSError, ValueError):
        _log.warning("查询字体缓存不完整或校验失败，沿用随包字体")
        return None


def enabled():
    return not _themed.get() and _pack() is not None


class _QueryFont(ImageFont.FreeTypeFont):
    """Fall back as one shaped run, keeping combining marks and baseline together."""

    def __init__(self, path, fallback, coverage):
        super().__init__(str(path), fallback.size)
        self.fallback = fallback
        self.coverage = coverage

    def _face(self, text):
        if isinstance(text, str):
            for name, chars in self.coverage.items():
                if chars.issuperset(text):
                    if name == "query":
                        return super()
                    return _face(name, self.size) or self.fallback
        return self.fallback

    def getlength(self, text, *args, **kwargs):
        return self._face(text).getlength(text, *args, **kwargs)

    def getbbox(self, text, *args, **kwargs):
        return self._face(text).getbbox(text, *args, **kwargs)

    def getmask2(self, text, *args, **kwargs):
        return self._face(text).getmask2(text, *args, **kwargs)


@lru_cache(maxsize=128)
def _face(name, size, fallback=None):
    # FreeType can map the read-only file. A byte stream copies ~7 MB per size.
    files, coverage = _pack()
    file, stamp = files[name]
    try:
        if _stamp(file) != stamp:
            raise ValueError(file.name)
        if fallback is None:
            return ImageFont.FreeTypeFont(str(file), size)
        return _QueryFont(file, fallback, coverage)
    except (OSError, ValueError):
        _log.warning("查询字形加载失败，沿用随包字体")
        return fallback


def query_face(fallback, bold=False):
    if not enabled():
        return fallback
    return _face("bold.ttf" if bold else "regular.ttf", fallback.size, fallback)
