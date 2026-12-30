# encoding: utf-8

'''🦮 Shared DICOM folder helpers for redaction and scrubbing.'''

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import pydicom
from pydicom.dataset import FileMetaDataset

from jpl.labcas.blindspot import VERSION
from jpl.labcas.blindspot.const import (
    IMPLEMENTATION_CLASS_UID,
    LTP2_PROTOCOL,
    PT_SOP_CLASS_UID,
    SOURCE_AE_TITLE,
)

_PET_MODALITY = 'PT'

# Implementation Version Name (0002,0013) is VR SH, so at most 16 characters. The
# untruncated version is also recorded in DeidentificationMethod (0012,0063).
IMPLEMENTATION_VERSION_NAME = f'BLINDSPOT_{VERSION}'[:16]


def replace_file_meta(dataset: pydicom.Dataset) -> None:
    '''Replace the File Meta Information with one describing Blindspot (PS3.15 E.1.1).

    Only what is needed to identify and decode the data set is carried over: the
    transfer syntax, and the media storage SOP class and instance UIDs (taken from
    the data set itself when it has them). Everything else the originating system
    wrote is dropped: its implementation class and version, source, sending and
    receiving AE titles, presentation addresses, and private information.
    '''
    old = getattr(dataset, 'file_meta', None)

    def _carried_over(keyword: str) -> str:
        return str(old.get(keyword, '') or '').strip() if old is not None else ''

    meta = FileMetaDataset()
    meta.FileMetaInformationGroupLength = 0  # pydicom recalculates this when writing
    meta.FileMetaInformationVersion = b'\x00\x01'
    for meta_keyword, dataset_keyword in (
        ('MediaStorageSOPClassUID', 'SOPClassUID'),
        ('MediaStorageSOPInstanceUID', 'SOPInstanceUID'),
    ):
        value = str(dataset.get(dataset_keyword, '') or '').strip() or _carried_over(meta_keyword)
        if value:
            setattr(meta, meta_keyword, value)
    transfer_syntax = _carried_over('TransferSyntaxUID')
    if transfer_syntax:
        meta.TransferSyntaxUID = transfer_syntax
    meta.ImplementationClassUID = IMPLEMENTATION_CLASS_UID
    meta.ImplementationVersionName = IMPLEMENTATION_VERSION_NAME
    meta.SourceApplicationEntityTitle = SOURCE_AE_TITLE
    dataset.file_meta = meta


def excludes_pet(protocol: int | None) -> bool:
    '''Return True when ``protocol`` must not carry PET images forward (LTP2 only).'''
    return protocol == LTP2_PROTOCOL


def is_pet_image(dataset: pydicom.Dataset) -> bool:
    '''Return True when ``dataset`` is a PET image.

    Modality (0008,0060) of ``PT`` is the primary test. SOPClassUID (0008,0016) of
    PET Image Storage is the fallback, read from the file meta
    MediaStorageSOPClassUID (0002,0002) when the dataset itself lacks it.
    '''
    modality = str(getattr(dataset, 'Modality', '') or '').strip().upper()
    if modality == _PET_MODALITY:
        return True
    sop_class = str(getattr(dataset, 'SOPClassUID', '') or '').strip()
    if not sop_class:
        file_meta = getattr(dataset, 'file_meta', None)
        sop_class = str(getattr(file_meta, 'MediaStorageSOPClassUID', '') or '').strip()
    return sop_class == PT_SOP_CLASS_UID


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
