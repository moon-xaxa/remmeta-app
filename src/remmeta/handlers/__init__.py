"""Bereinigen-Handler, einer je Dateityp-Familie (PLAN.md Abschnitt 5)."""

from __future__ import annotations

from ..core.detect import FileKind
from .base import CleanError, Handler, HandlerResult, Options, Unsupported
from .audio import AudioHandler
from .image import ImageHandler
from .mkv import MkvHandler
from .mp4 import Mp4Handler
from .odf import OdfHandler
from .ooxml import OoxmlHandler
from .pdf import PdfHandler
from .text import TextHandler

HANDLERS: list[Handler] = [ImageHandler(), AudioHandler(), Mp4Handler(), MkvHandler(), PdfHandler(), OoxmlHandler(),
                           OdfHandler(), TextHandler()]


def handler_for(kind: FileKind) -> Handler | None:
    return next((h for h in HANDLERS if h.can_handle(kind)), None)


__all__ = ["CleanError", "Unsupported", "Handler", "HandlerResult", "Options", "handler_for", "HANDLERS"]
