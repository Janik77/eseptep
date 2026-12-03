"""Strict PDF reading with a narrow compatibility fix for a CAD export."""

import io
import re

from pypdf import PdfReader
from pypdf.errors import PdfReadError


_DUPLICATE_PAGE_MODE = re.compile(
    r'Multiple definitions in dictionary at byte (0x[0-9a-fA-F]+) for key /PageMode'
)
_REPEATED_OUTLINES = re.compile(rb'/PageMode[\t\r\n ]+/UseOutlines\Z')


def _strict_reader(raw):
    reader = PdfReader(io.BytesIO(raw), strict=True)
    if not reader.is_encrypted:
        # Loading the page tree also resolves the catalog dictionary.
        len(reader.pages)
    return reader


def read_plan_pdf(raw):
    """Return the reader and exact bytes passed to it.

    Fix only the parser-identified, repeated catalog presentation hint seen in
    the AutoCAD export. Keep the preceding value and every byte offset. Do not
    relax strict parsing for the rest of the document. Callers must still run
    their usual content and limits checks.
    """
    try:
        return _strict_reader(raw), raw
    except PdfReadError as exc:
        error = _DUPLICATE_PAGE_MODE.fullmatch(str(exc))
        if error is None:
            raise
        stop = int(error[1], 16)
        if not 0 < stop < len(raw) or raw[stop] not in b'\x00\t\n\x0c\r ()<>[]{}/%':
            raise
        part = _REPEATED_OUTLINES.search(raw[max(0, stop - 96):stop])
        if part is None:
            raise
        size = len(part[0])
        normalized = raw[:stop - size] + b' ' * size + raw[stop:]
        return _strict_reader(normalized), normalized
