# encoding: utf-8

'''🦮 Sanitized Interim output paths (EDRN section 2.5).'''

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from jpl.labcas.blindspot.dmcc_api import ImageEvent
from jpl.labcas.blindspot.dicom.uids import UidMapper

_TOKEN_RE = re.compile(r'[A-Za-z0-9]+')


class PathSanitizationError(ValueError):
    '''Raised when a source-relative path exposes a forbidden identifier.'''


def _tokens(component: str) -> set[str]:
    return {match.group(0).lower() for match in _TOKEN_RE.finditer(component)}


def forbidden_identifiers(
    event: ImageEvent,
    *,
    original_patient_id: str = '',
    original_patient_name: str = '',
    accession_number: str = '',
) -> set[str]:
    '''Return lowercase tokens that must not appear in Interim path components.'''
    values = {
        event.image_event_identifier,
        event.participant_id,
        event.blinded_id,
        event.site_id,
        original_patient_id,
        accession_number,
        'site',
    }
    for part in re.split(r'[\^,\s]+', original_patient_name or ''):
        values.add(part)
    return {v.strip().lower() for v in values if v and str(v).strip()}


def sanitize_relative_path(
    relative: Path,
    event: ImageEvent,
    uid_mapper: UidMapper,
    *,
    original_patient_id: str = '',
    original_patient_name: str = '',
    accession_number: str = '',
    original_uids: set[str] | None = None,
) -> Path:
    '''Return a TARGET-relative path with event folder and UID components sanitized.

    The first component (internal event folder) becomes ``E-<external_id>``.
    Later components equal to a known original UID are remapped. Any remaining
    component whose alphanumeric tokens intersect the forbidden set raises
    ``PathSanitizationError``.
    '''
    parts = list(PurePosixPath(relative.as_posix()).parts)
    if not parts:
        raise PathSanitizationError('Empty relative path')

    # Replace the event folder name.
    parts[0] = f'E-{event.image_event_external_id}'

    known_uids = set(original_uids or ())
    known_uids |= uid_mapper.mapped_originals()
    forbidden = forbidden_identifiers(
        event,
        original_patient_id=original_patient_id,
        original_patient_name=original_patient_name,
        accession_number=accession_number,
    )

    sanitized: list[str] = [parts[0]]
    for component in parts[1:]:
        stem = component
        suffix = ''
        if '.' in component and not component.startswith('.'):
            # Remap UID-named files like 1.2.3.dcm by stem.
            path_component = Path(component)
            stem = path_component.stem
            suffix = path_component.suffix

        if stem in known_uids:
            mapped = uid_mapper.lookup(stem) or uid_mapper.map_uid(stem, keyword='path')
            sanitized.append(f'{mapped}{suffix}')
            continue

        # Also try the full component (folder named exactly as a UID).
        if component in known_uids:
            mapped = uid_mapper.lookup(component) or uid_mapper.map_uid(component, keyword='path')
            sanitized.append(mapped)
            continue

        hit = _tokens(component) & forbidden
        # The external event folder name itself is fine; ignore E- prefix tokens
        # that match only the external id we just wrote.
        hit.discard(f'e{event.image_event_external_id}'.lower())
        hit.discard(event.image_event_external_id.lower())
        if hit:
            raise PathSanitizationError(
                f'Path component {component!r} exposes forbidden identifier(s): {sorted(hit)}'
            )
        sanitized.append(component)

    return Path(*sanitized)
