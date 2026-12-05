"""Plain-text CV extraction for .pdf, .md, and .txt files."""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PyPdfError

SUPPORTED_CV_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".md", ".txt"})
DEFAULT_MAX_CV_BYTES: int = 20 * 1024 * 1024

_EXCESS_BLANK_LINES_RE = re.compile(r"\n{3,}")


class CVExtractionError(ValueError):
    """Raised when a CV file cannot be located, validated, read, or extracted."""


@dataclass(frozen=True)
class ExtractedCV:
    """Extracted plain-text CV along with file metadata for privacy disclosure."""

    path: Path
    filename: str
    extension: str
    text: str
    char_count: int
    page_count: int | None = None


def _clean_extracted_text(raw: str) -> str:
    """Normalize line endings, strip NUL bytes, and collapse excessive blank lines."""
    normalized = raw.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in normalized.split("\n")]
    joined = "\n".join(lines).strip()
    return _EXCESS_BLANK_LINES_RE.sub("\n\n", joined)


class _DropPypdfFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.name == "pypdf" or record.name.startswith("pypdf."))


@contextlib.contextmanager
def _suppress_pypdf_logs() -> Iterator[None]:
    """Suppress all pypdf logs, including child loggers created dynamically during parsing."""
    drop_filter = _DropPypdfFilter()
    touched_loggers: list[tuple[logging.Logger, int]] = []
    touched_handlers: list[logging.Handler] = []

    logger_names = {"pypdf", "pypdf._reader", "pypdf._cmap", "pypdf.generic"}
    for name in list(logging.Logger.manager.loggerDict):
        if name == "pypdf" or name.startswith("pypdf."):
            logger_names.add(name)

    for name in logger_names:
        logger = logging.getLogger(name)
        touched_loggers.append((logger, logger.level))
        logger.setLevel(logging.CRITICAL + 1)
        for handler in list(logger.handlers):
            handler.addFilter(drop_filter)
            touched_handlers.append(handler)

    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        if handler not in touched_handlers:
            handler.addFilter(drop_filter)
            touched_handlers.append(handler)

    try:
        yield
    finally:
        for handler in touched_handlers:
            handler.removeFilter(drop_filter)
        for logger, prev_level in touched_loggers:
            logger.setLevel(prev_level)


def _extract_pdf_text(path: Path) -> tuple[str, int]:
    """Extract text page by page from a PDF file using ``pypdf``."""
    try:
        with _suppress_pypdf_logs(), path.open("rb") as handle:
            header = handle.read(1024)
            if not header.startswith(b"%PDF-"):
                raise CVExtractionError(
                    f"Failed to parse PDF CV '{path.name}': file is malformed or unreadable."
                )
            handle.seek(0)
            reader = PdfReader(handle)
            if reader.is_encrypted:
                try:
                    decrypted = reader.decrypt("")
                except Exception:
                    raise CVExtractionError(
                        f"CV PDF '{path.name}' is encrypted and cannot be read."
                    ) from None
                if not decrypted:
                    raise CVExtractionError(
                        f"CV PDF '{path.name}' is password-protected and cannot be read."
                    )

            page_texts: list[str] = []
            for page in reader.pages:
                text = page.extract_text() or ""
                if text.strip():
                    page_texts.append(text)
            page_count = len(reader.pages)
    except CVExtractionError:
        raise
    except OSError:
        raise CVExtractionError(
            f"Could not read PDF CV '{path.name}'."
        ) from None
    except (PyPdfError, ValueError, KeyError, IndexError, TypeError, NotImplementedError):
        raise CVExtractionError(
            f"Failed to parse PDF CV '{path.name}': file is malformed or unreadable."
        ) from None

    return "\n\n".join(page_texts), page_count


def _extract_utf8_text(path: Path) -> str:
    """Read plain UTF-8 text from a .md or .txt CV file."""
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CVExtractionError(
            f"CV file '{path.name}' is not valid UTF-8 text."
        ) from exc
    except OSError as exc:
        raise CVExtractionError(
            f"Could not read CV file '{path.name}': {exc}"
        ) from exc


def extract_cv(
    path: Path | str,
    *,
    max_bytes: int = DEFAULT_MAX_CV_BYTES,
) -> ExtractedCV:
    """Validate and extract clean plain text from a ``.pdf``, ``.md``, or ``.txt`` CV."""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")

    cv_path = Path(path).expanduser()
    try:
        exists = cv_path.exists()
    except OSError as exc:
        raise CVExtractionError(f"Could not access CV path '{cv_path}': {exc}") from exc

    if not exists:
        raise CVExtractionError(f"CV file not found: {cv_path}")

    if not cv_path.is_file():
        raise CVExtractionError(f"CV path is not a regular file: {cv_path}")

    extension = cv_path.suffix.lower()
    if extension not in SUPPORTED_CV_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_CV_EXTENSIONS))
        raise CVExtractionError(
            f"Unsupported CV file extension '{extension or '(none)'}' for '{cv_path.name}'. "
            f"Supported formats: {supported}."
        )

    try:
        file_size = cv_path.stat().st_size
    except OSError as exc:
        raise CVExtractionError(f"Could not inspect CV file '{cv_path.name}': {exc}") from exc

    if file_size == 0:
        raise CVExtractionError(f"CV file '{cv_path.name}' is empty.")

    if file_size > max_bytes:
        raise CVExtractionError(
            f"CV file '{cv_path.name}' is too large ({file_size:,} bytes; limit {max_bytes:,} bytes)."
        )

    page_count: int | None = None
    if extension == ".pdf":
        raw_text, page_count = _extract_pdf_text(cv_path)
    else:
        raw_text = _extract_utf8_text(cv_path)

    cleaned = _clean_extracted_text(raw_text)
    if not cleaned:
        hint = (
            " If this PDF is a scanned image without selectable text, export it as .txt or .md first."
            if extension == ".pdf"
            else ""
        )
        raise CVExtractionError(
            f"No readable text could be extracted from '{cv_path.name}'.{hint}"
        )

    return ExtractedCV(
        path=cv_path,
        filename=cv_path.name,
        extension=extension,
        text=cleaned,
        char_count=len(cleaned),
        page_count=page_count,
    )


def extract_cv_text(
    path: Path | str,
    *,
    max_bytes: int = DEFAULT_MAX_CV_BYTES,
) -> str:
    """Extract and return only the cleaned plain text of a CV file."""
    return extract_cv(path, max_bytes=max_bytes).text
