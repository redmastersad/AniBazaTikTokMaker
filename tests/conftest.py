"""Заглушки тяжёлых модулей: подставляются только если настоящих нет."""
import importlib.util
import os
import sys
import types
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _missing(name: str) -> bool:
    if name in sys.modules:
        return False
    try:
        return importlib.util.find_spec(name) is None
    except (ImportError, ValueError):
        return True


if _missing("faster_whisper"):
    mod = types.ModuleType("faster_whisper")
    mod.WhisperModel = mock.MagicMock(name="WhisperModel")
    sys.modules["faster_whisper"] = mod

for _name in ("webview", "cv2"):
    if _missing(_name):
        sys.modules[_name] = mock.MagicMock(name=_name)
