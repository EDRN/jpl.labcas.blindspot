# encoding: utf-8

'''🦮 Shared CLI helpers for blindspot console scripts.'''

from __future__ import annotations

from pathlib import Path


def validate_source_target(source: Path, target: Path) -> None:
    '''Ensure SOURCE is a directory and TARGET is neither SOURCE nor inside SOURCE.'''
    if not source.is_dir():
        raise ValueError(f'Not a directory: {source}')
    source_resolved = source.resolve()
    target_resolved = target.resolve() if target.exists() else (target.parent.resolve() / target.name)
    if source_resolved == target_resolved:
        raise ValueError('SOURCE and TARGET must be different folders')
    try:
        target_resolved.relative_to(source_resolved)
    except ValueError:
        return
    raise ValueError('TARGET must not be inside SOURCE')


def validate_outside_target(path: Path | None, target: Path, label: str) -> None:
    '''Reject ``path`` when it would be written under TARGET.'''
    if path is None:
        return
    target_resolved = target.resolve() if target.exists() else (target.parent.resolve() / target.name)
    path_resolved = path.resolve() if path.exists() else (path.parent.resolve() / path.name)
    if path_resolved == target_resolved:
        raise ValueError(f'{label} must not be TARGET')
    try:
        path_resolved.relative_to(target_resolved)
    except ValueError:
        return
    raise ValueError(f'{label} must not be inside TARGET')
