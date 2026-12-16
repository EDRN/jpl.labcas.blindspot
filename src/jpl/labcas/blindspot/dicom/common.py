# encoding: utf-8

'''🦮 Shared DICOM folder helpers for redaction and scrubbing.'''

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Counters:
    redacted: int = 0
    scrubbed: int = 0
    blinded: int = 0
    failed: int = 0
    skipped: int = 0
    events_failed: int = 0

    def merge(self, other: Counters) -> None:
        self.redacted += other.redacted
        self.scrubbed += other.scrubbed
        self.blinded += other.blinded
        self.failed += other.failed
        self.skipped += other.skipped
        self.events_failed += other.events_failed


def relative_under_source(source_root: Path, dicom_file: str | Path) -> Path:
    '''Return the path of ``dicom_file`` relative to ``source_root``.

    When ``get_files`` resolves through a symlink outside ``source_root``, fall
    back to the basename so the caller can still write a target file.
    '''
    absolute = Path(os.path.abspath(dicom_file))
    try:
        return absolute.relative_to(source_root)
    except ValueError:
        return Path(absolute.name)


def event_id_for_file(source_root: Path, dicom_file: str | Path) -> str:
    '''Return the event ID for ``dicom_file``: the first path component under ``source_root``.

    Example: source ``…/site`` and file ``…/site/1234567/series/1.dcm`` → ``1234567``.
    '''
    absolute = Path(os.path.abspath(dicom_file))
    try:
        relative = absolute.relative_to(source_root)
    except ValueError as ex:
        raise ValueError(
            f'DICOM {dicom_file} is not under source folder {source_root}'
        ) from ex
    parts = relative.parts
    if len(parts) < 2:
        raise ValueError(
            f'DICOM {dicom_file} is not under a patient subfolder of {source_root}'
        )
    return parts[0]
