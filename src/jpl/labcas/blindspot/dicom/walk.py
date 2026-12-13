# encoding: utf-8

'''Filesystem traversal for candidate DICOM paths.'''

import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class WorkItem:
    '''A source file and the corresponding destination path under the target tree.'''

    source: Path
    destination: Path


def iter_file_paths(source: str | Path, target: str | Path, *, followlinks: bool = True) -> Iterator[WorkItem]:
    '''Yield every regular file under `source`, mapped onto `target`, following symbolic links.

    Destination paths preserve the relative layout of the walked source tree.
    Each real directory is visited at most once so link cycles cannot loop forever.
    '''
    source_root = Path(source).resolve()
    target_root = Path(target)
    if not source_root.is_dir():
        return
    seen: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(source_root, followlinks=followlinks):
        real_dir = os.path.realpath(dirpath)
        if real_dir in seen:
            dirnames.clear()
            continue
        seen.add(real_dir)
        for filename in filenames:
            walked = Path(dirpath) / filename
            real_file = Path(os.path.realpath(walked))
            if not real_file.is_file():
                continue
            relative = walked.relative_to(source_root)
            yield WorkItem(source=real_file, destination=target_root / relative)
