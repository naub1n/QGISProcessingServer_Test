"""Job logs: location and masking of secrets before they leave the server."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

# Best effort: connection strings and command lines printed by QGIS/GDAL may hold passwords.
_SECRETS = (
    re.compile(
        r"""(?i)((?:password|passwd|pwd)\\?["']?\s*[=:]\s*)"""
        r"""('(?:\\.|[^'\\])*'|\\?"[^"\n]*?\\?"|[^\s'",;|&}]+)"""
    ),
    re.compile(r"(://[^/\s:@'\"]+:)([^@\s/'\"]+)(?=@)"),
    re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|basic)\s+)(\S+)"),
)


def redact(text: str) -> str:
    for pattern in _SECRETS:
        text = pattern.sub(r"\1***", text)
    return text


def read_redacted(path: Path) -> Iterator[str]:
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            yield redact(line)
