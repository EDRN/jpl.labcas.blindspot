# encoding: utf-8

'''Producer/consumer redaction pipeline.'''

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import pydicom

from .apply import apply_rules
from .config import RedactionConfig
from .walk import WorkItem, iter_file_paths

_logger = logging.getLogger(__name__)


@dataclass
class Counters:
    redacted: int = 0
    unchanged: int = 0
    unreadable: int = 0
    failed: int = 0
    skipped: int = 0

    def merge(self, other: Counters) -> None:
        self.redacted += other.redacted
        self.unchanged += other.unchanged
        self.unreadable += other.unreadable
        self.failed += other.failed
        self.skipped += other.skipped


def iter_work_items(items: Iterator[WorkItem]) -> Iterator[WorkItem]:
    '''Producer: yield work items from the walk generator (extension point for multiprocessing).'''
    yield from items


def consume_path(
    item: WorkItem,
    config: RedactionConfig,
    variables: Mapping[str, str],
    *,
    dry_run: bool,
) -> tuple[str, Counters]:
    '''Consumer: read source, apply rules, write destination. Returns outcome label and counters.'''
    counts = Counters()
    try:
        ds = pydicom.dcmread(item.source)
    except Exception as ex:
        _logger.debug('Skipping unreadable or non-DICOM file %s: %s', item.source, ex)
        counts.unreadable = 1
        return 'unreadable', counts

    changed = apply_rules(ds, config, variables)
    if dry_run:
        if changed:
            _logger.info('DRY RUN would redact %s -> %s', item.source, item.destination)
            counts.redacted = 1
            return 'redacted', counts
        _logger.debug('DRY RUN would copy unchanged DICOM %s -> %s', item.source, item.destination)
        counts.unchanged = 1
        return 'unchanged', counts

    try:
        item.destination.parent.mkdir(parents=True, exist_ok=True)
        ds.save_as(item.destination)
    except Exception as ex:
        _logger.warning('Could not write %s: %s', item.destination, ex)
        counts.failed = 1
        return 'failed', counts

    if changed:
        _logger.info('Redacted %s -> %s', item.source, item.destination)
        counts.redacted = 1
        return 'redacted', counts
    _logger.debug('Copied unchanged DICOM %s -> %s', item.source, item.destination)
    counts.unchanged = 1
    return 'unchanged', counts


def run_pipeline(
    source: str | Path,
    target: str | Path,
    config: RedactionConfig,
    variables: Mapping[str, str],
    *,
    dry_run: bool = False,
) -> Counters:
    '''Read files from `source`, apply redaction, write under `target`. Source files are not modified.'''
    totals = Counters()
    source_path = Path(source)
    if not source_path.is_dir():
        _logger.error('Not a directory: %s', source)
        totals.failed = 1
        return totals

    path_iter = iter_file_paths(source, target)
    for item in iter_work_items(path_iter):
        _, counts = consume_path(item, config, variables, dry_run=dry_run)
        totals.merge(counts)
    return totals
