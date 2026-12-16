# encoding: utf-8

'''🦮 Keyed deterministic DICOM UID regeneration (EDRN Interim section 2.4).

Modeled on samples/nvr_header_fixer.py ``_hash``: ``2.25.`` + uuid5(...).int.
Here the input is the original UID value (for referential integrity) and the
digest is HMAC-SHA256(key, original_uid) so mappings are not readily recoverable
from the public namespace alone.
'''

from __future__ import annotations

import csv
import hashlib
import hmac
import logging
import uuid
from pathlib import Path

from jpl.labcas.blindspot.const import DICOM_UID_NS, UUID_OID_PREFIX

_logger = logging.getLogger(__name__)

_DICOM_STANDARD_ROOT = '1.2.840.10008.'


def generate_edrn_uid(key: str | bytes, original_uid: str) -> str:
    '''Return a deterministic 2.25 UID for ``original_uid`` using HMAC keyed by ``key``.'''
    if isinstance(key, str):
        key_bytes = key.encode('utf-8')
    else:
        key_bytes = key
    digest = hmac.new(key_bytes, original_uid.encode('utf-8'), hashlib.sha256).hexdigest()
    return f'{UUID_OID_PREFIX}.{uuid.uuid5(DICOM_UID_NS, digest).int}'


class UidMapper:
    '''Run-wide cache of original → regenerated UIDs.'''

    def __init__(self, key: str):
        if not key:
            raise ValueError('UID key is required')
        self._key = key
        self._cache: dict[str, str] = {}
        self._rows: list[tuple[str, str, str, str]] = []

    def map_uid(
        self,
        original_uid: str,
        *,
        keyword: str = '',
        event_id: str = '',
    ) -> str:
        '''Map ``original_uid`` to a new 2.25 UID, or return it unchanged when excluded.'''
        if not original_uid:
            return original_uid
        if original_uid.startswith(_DICOM_STANDARD_ROOT):
            return original_uid
        if original_uid in self._cache:
            return self._cache[original_uid]
        new_uid = generate_edrn_uid(self._key, original_uid)
        if len(new_uid) > 64:
            raise ValueError(f'Generated UID exceeds 64 characters: {len(new_uid)}')
        self._cache[original_uid] = new_uid
        self._rows.append((original_uid, new_uid, keyword, event_id))
        _logger.debug('Mapped UID for %s (event=%s)', keyword or 'tag', event_id or '?')
        return new_uid

    def lookup(self, original_uid: str) -> str | None:
        '''Return a previously mapped UID, or None.'''
        return self._cache.get(original_uid)

    def mapped_originals(self) -> set[str]:
        return set(self._cache.keys())

    def write_map(self, path: str | Path) -> None:
        '''Write the confidential original→new mapping CSV.'''
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open('w', newline='', encoding='utf-8') as handle:
            writer = csv.writer(handle)
            writer.writerow(['original_uid', 'new_uid', 'keyword', 'event_id'])
            writer.writerows(self._rows)
        _logger.info('Wrote UID map (%d entries) to %s', len(self._rows), out)
