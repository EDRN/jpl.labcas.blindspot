# encoding: utf-8

'''🦮 Collect DICOM header values for selected tags.'''

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pydicom
from pydicom.datadict import keyword_for_tag
from pydicom.tag import BaseTag, Tag

DEFAULT_TAG_SPECS = (
    '(0040,0006)',  # ScheduledPerformingPhysicianName
    '(0010,0021)',  # IssuerOfPatientID
    '(0008,0080)',  # InstitutionName
    '(0008,0081)',  # InstitutionAddress
    '(0008,1040)',  # InstitutionalDepartmentName
)

_PAREN_OR_COMMA_TAG = re.compile(
    r'^\(?\s*([0-9A-Fa-f]{4})\s*,\s*([0-9A-Fa-f]{4})\s*\)?$'
)


@dataclass(frozen=True)
class HeaderObservation:
    path: Path
    tag: BaseTag
    keyword: str
    value: str


@dataclass
class HeaderScan:
    tags: list[BaseTag]
    observations: list[HeaderObservation] = field(default_factory=list)
    distinct: dict[BaseTag, set[str]] = field(default_factory=dict)
    dicom_files: int = 0
    skipped: int = 0


def parse_tag(spec: str) -> BaseTag:
    '''Parse a DICOM tag from hex such as ``(0008,0080)`` or a keyword such as ``InstitutionName``.'''
    text = spec.strip()
    if not text:
        raise ValueError('Empty DICOM tag')
    match = _PAREN_OR_COMMA_TAG.fullmatch(text)
    if match:
        return Tag(int(match.group(1), 16), int(match.group(2), 16))
    try:
        return Tag(text)
    except (ValueError, TypeError, OverflowError) as ex:
        raise ValueError(f'Unknown DICOM tag: {spec}') from ex


def parse_tags(specs: Sequence[str] | None) -> list[BaseTag]:
    '''Return unique tags from ``specs``, or the default inspection tags when omitted.'''
    chosen = list(specs) if specs else list(DEFAULT_TAG_SPECS)
    tags: list[BaseTag] = []
    seen: set[BaseTag] = set()
    for spec in chosen:
        tag = parse_tag(spec)
        if tag in seen:
            continue
        seen.add(tag)
        tags.append(tag)
    return tags


def tag_label(tag: BaseTag) -> str:
    '''Return ``(gggg,eeee) Keyword`` for display.'''
    keyword = keyword_for_tag(tag)
    hex_tag = f'({tag.group:04X},{tag.element:04X})'
    return f'{hex_tag} {keyword}' if keyword else hex_tag


def _element_values(elem: pydicom.DataElement) -> tuple[str, ...]:
    '''Return the element value as one or more display strings.'''
    if elem.VM == 0 or elem.value is None:
        return ('',)
    if elem.VM == 1:
        return (str(elem.value),)
    return tuple(str(item) for item in elem.value)


def _iter_files(folder: Path) -> Iterator[Path]:
    '''Yield every file under ``folder``, including files reached through the walk.'''
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames.sort()
        for name in sorted(filenames):
            yield Path(dirpath) / name


def _read_dicom(path: Path) -> pydicom.Dataset | None:
    '''Open ``path`` as DICOM, or return None when it cannot be read as DICOM.'''
    try:
        return pydicom.dcmread(str(path), stop_before_pixels=True)
    except Exception:
        return None


def scan_header_values(folders: Iterable[str | Path], tags: Sequence[BaseTag]) -> HeaderScan:
    '''Walk ``folders``, open every file as DICOM, and collect values for ``tags``.

    Files that cannot be opened as DICOM are skipped. Matching tags are collected
    from the dataset and from nested sequences.
    '''
    wanted = set(tags)
    scan = HeaderScan(tags=list(tags), distinct={tag: set() for tag in tags})
    for folder in folders:
        root = Path(folder)
        if not root.is_dir():
            raise ValueError(f'Not a directory: {root}')
        for path in _iter_files(root):
            dataset = _read_dicom(path)
            if dataset is None:
                scan.skipped += 1
                continue
            scan.dicom_files += 1
            for elem in dataset.iterall():
                if elem.tag not in wanted:
                    continue
                keyword = elem.keyword or keyword_for_tag(elem.tag) or ''
                for value in _element_values(elem):
                    scan.observations.append(
                        HeaderObservation(path=path, tag=elem.tag, keyword=keyword, value=value)
                    )
                    scan.distinct[elem.tag].add(value)
    return scan
