# encoding: utf-8

'''🦮 Blinded Analysis DICOM processing (EDRN workflow section 3).

Reads an Interim collection (output of ``scrub``) organized as
``SOURCE/E-<ImageEventExternalID>/…``, applies section 3 blinding rules
(including section 3.5.1 LTP2 handling when ``protocol == 354``), and writes a
flattened collection under ``TARGET/E-<ImageEventExternalID>/<hash>.dcm``.
PET images are skipped when ``protocol == 354``. ``SOURCE`` is never modified.
'''

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path

import pydicom
from deid.dicom import get_files
from pydicom.multival import MultiValue

from jpl.labcas.blindspot import VERSION
from jpl.labcas.blindspot.const import BLINDED_DATE, LTP2_PROTOCOL
from jpl.labcas.blindspot.dicom.common import (
    Counters,
    event_id_for_file,
    excludes_pet,
    is_pet_image,
)
from jpl.labcas.blindspot.dicom.interim_functions import DescriptorReview
from jpl.labcas.blindspot.dicom.uids import UidMapper
from jpl.labcas.blindspot.dmcc_api import ImageEvent, events_by_external_id

_logger = logging.getLogger(__name__)

# Sentinel date written by Interim's set_fixed_datetime for non-clinical tags;
# excluded when checking whether clinical dates span multiple days (R2).
_FIXED_SENTINEL_DATE = '19000101'

# Keywords for class/syntax/scheme UIDs that must not be regenerated (section 2.4 / 3.3).
_PRESERVED_UID_KEYWORDS: frozenset[str] = frozenset(
    {
        'SOPClassUID',
        'MediaStorageSOPClassUID',
        'ReferencedSOPClassUID',
        'ReferencedSOPClassUIDInFile',
        'RelatedGeneralSOPClassUID',
        'OriginalSpecializedSOPClassUID',
        'RequestedSOPClassUID',
        'AffectedSOPClassUID',
        'TransferSyntaxUID',
        'ImplementationClassUID',
        'CodingSchemeUID',
        'ContextGroupExtensionCreatorUID',
        'PrivateInformationCreatorUID',
    }
)

_PRESERVED_UID_SUFFIXES: tuple[str, ...] = (
    'SOPClassUID',
    'TransferSyntaxUID',
    'ImplementationClassUID',
    'CodingSchemeUID',
)

# Free-text descriptor keywords inspected for visit/linkage leakage (section 3.4).
_DESCRIPTOR_KEYWORDS: frozenset[str] = frozenset(
    {
        'StudyDescription',
        'SeriesDescription',
        'ProtocolName',
        'ImageComments',
        'DerivationDescription',
        'RequestedProcedureDescription',
        'PerformedProcedureStepDescription',
        'AcquisitionComments',
        'AcquisitionDeviceProcessingDescription',
        'AcquisitionProtocolDescription',
        'CommentsOnThePerformedProcedureStep',
        'ReasonForStudy',
        'ReasonForTheRequestedProcedure',
        'InstitutionalDepartmentName',
        'InstitutionName',
        'StudyComments',
        'PatientComments',
    }
)

_LEADING_VISIT_CODE_RE = re.compile(r'^\s*\d+\s*-\s*')
_DATE_PREFIX_RE = re.compile(r'^(\d{4,8})(.*)$')
_VISIT_WORD_RE = re.compile(
    r'\b(?:baseline|follow[\s-]*up|months?|weeks?|years?|visits?|time[\s-]*points?)\b'
    r'|\b\d+\s*(?:mo|mos|wk|wks|yr|yrs)\b',
    re.IGNORECASE,
)


def is_baseline(visit_type_text: str) -> bool:
    '''Return True when ``visit_type_text`` represents a Baseline visit (section 3.5.1).

    Strips any leading numeric code such as ``"1 - "`` before comparing
    case-insensitively with ``"baseline"``.
    '''
    cleaned = _LEADING_VISIT_CODE_RE.sub('', (visit_type_text or '').strip()).strip()
    return cleaned.lower() == 'baseline'


def _replace_da_value(raw: str, blinded_date: str, observed: set[str]) -> str:
    text = str(raw).strip()
    if not text:
        return ''
    digits = text.replace('-', '')
    if len(digits) >= 8 and digits[:8].isdigit():
        observed.add(digits[:8])
    return blinded_date


def _replace_dt_value(raw: str, blinded_date: str, observed: set[str]) -> str:
    text = str(raw).strip()
    if not text:
        return ''
    match = _DATE_PREFIX_RE.match(text)
    if not match:
        return blinded_date
    date_part, rest = match.group(1), match.group(2)
    if len(date_part) == 8:
        observed.add(date_part)
    return f'{blinded_date}{rest}'


def fix_dates(dataset: pydicom.Dataset, *, blinded_date: str = BLINDED_DATE) -> set[str]:
    '''Rewrite all non-empty DA and DT date parts to ``blinded_date`` recursively (section 3.2).

    Empty attributes remain empty and TM attributes are untouched. Returns the set
    of 8-digit ``YYYYMMDD`` dates observed before overwriting (for R2 multi-day checks).
    '''
    observed: set[str] = set()

    def _walk(ds: pydicom.Dataset) -> None:
        for elem in ds:
            if elem.VR == 'SQ':
                for item in elem.value:
                    _walk(item)
                continue
            if elem.VR == 'DA':
                if isinstance(elem.value, (MultiValue, list)):
                    new_vals = [_replace_da_value(v, blinded_date, observed) for v in elem.value]
                    if any(new_vals):
                        elem.value = new_vals
                else:
                    if elem.value is not None and str(elem.value).strip():
                        elem.value = _replace_da_value(str(elem.value), blinded_date, observed)
            elif elem.VR == 'DT':
                if isinstance(elem.value, (MultiValue, list)):
                    new_vals = [_replace_dt_value(v, blinded_date, observed) for v in elem.value]
                    if any(new_vals):
                        elem.value = new_vals
                else:
                    if elem.value is not None and str(elem.value).strip():
                        elem.value = _replace_dt_value(str(elem.value), blinded_date, observed)

    _walk(dataset)
    return observed


def _is_preserved_uid_keyword(keyword: str) -> bool:
    if not keyword:
        return False
    if keyword in _PRESERVED_UID_KEYWORDS:
        return True
    return keyword.endswith(_PRESERVED_UID_SUFFIXES)


def remap_uids(
    dataset: pydicom.Dataset,
    uid_mapper: UidMapper,
    *,
    event_id: str = '',
) -> None:
    '''Regenerate all non-standard UI elements recursively and sync file meta (section 3.3).'''

    def _walk(ds: pydicom.Dataset) -> None:
        for elem in ds:
            if elem.VR == 'SQ':
                for item in elem.value:
                    _walk(item)
                continue
            if elem.VR != 'UI':
                continue
            keyword = elem.keyword or ''
            if _is_preserved_uid_keyword(keyword):
                continue
            if isinstance(elem.value, (MultiValue, list)):
                elem.value = [
                    uid_mapper.map_uid(str(v), keyword=keyword, event_id=event_id)
                    if str(v).strip()
                    else ''
                    for v in elem.value
                ]
            else:
                original = str(elem.value or '').strip()
                if original:
                    elem.value = uid_mapper.map_uid(original, keyword=keyword, event_id=event_id)

    _walk(dataset)

    if hasattr(dataset, 'SOPInstanceUID') and getattr(dataset, 'file_meta', None) is not None:
        dataset.file_meta.MediaStorageSOPInstanceUID = dataset.SOPInstanceUID


def flat_name(dataset: pydicom.Dataset) -> str:
    '''Return ``<sha256(SOPInstanceUID)[:32]>.dcm`` for flattened TARGET output.'''
    sop_uid = str(getattr(dataset, 'SOPInstanceUID', '') or '').strip()
    if not sop_uid:
        raise ValueError('Dataset is missing SOPInstanceUID')
    digest = hashlib.sha256(sop_uid.encode('utf-8')).hexdigest()[:32]
    return f'{digest}.dcm'


def descriptor_leaks_blinding(value: str, event: ImageEvent) -> bool:
    '''Return True when a free-text descriptor exposes visit, site, or participant linkage.'''
    if not value:
        return False
    lowered = value.lower()

    if _VISIT_WORD_RE.search(value):
        return True

    # Event's own visitTypeText (both full string, stripped label, and alphabetic tokens >= 3 chars).
    visit_raw = (event.visit_type_text or '').strip()
    if visit_raw:
        visit_label = _LEADING_VISIT_CODE_RE.sub('', visit_raw).strip()
        for phrase in (visit_raw, visit_label):
            if len(phrase) >= 3 and phrase.lower() in lowered:
                return True
        for token in re.findall(r'[A-Za-z]{3,}', visit_label):
            if re.search(rf'\b{re.escape(token)}\b', value, re.IGNORECASE):
                return True

    # Participant and internal identifiers that would re-link events across visits.
    linkage_tokens = (
        event.participant_external_id,
        f'P-{event.participant_external_id}' if event.participant_external_id else '',
        event.participant_id,
        event.image_event_identifier,
        event.blinded_id,
    )
    for token in linkage_tokens:
        clean = (token or '').strip()
        if len(clean) >= 3 and clean.lower() in lowered:
            return True

    # Site identifier: match "site <id>" for short numeric IDs, or substring if >= 4 chars.
    site_id = (event.site_id or '').strip()
    if site_id:
        if len(site_id) >= 4 and site_id.lower() in lowered:
            return True
        if re.search(rf'\bsite\s*[-#:]?\s*{re.escape(site_id)}\b', value, re.IGNORECASE):
            return True

    return False


def clean_blinded_descriptors(
    dataset: pydicom.Dataset,
    event: ImageEvent,
    review: DescriptorReview,
    *,
    file_path: str,
) -> None:
    '''Remove descriptors that leak visit/linkage info; log remaining non-empty ones for review.'''
    event_label = f'E-{event.image_event_external_id}'

    def _walk(ds: pydicom.Dataset) -> None:
        to_delete = []
        for elem in ds:
            if elem.VR == 'SQ':
                for item in elem.value:
                    _walk(item)
                continue
            keyword = elem.keyword or ''
            if keyword not in _DESCRIPTOR_KEYWORDS:
                continue
            if elem.value is None:
                continue
            text = str(elem.value).strip()
            if not text:
                continue
            if descriptor_leaks_blinding(text, event):
                to_delete.append(elem.tag)
            else:
                review.add(
                    event_id=event_label,
                    file_path=file_path,
                    keyword=keyword,
                    value=text,
                )
        for tag in to_delete:
            del ds[tag]

    _walk(dataset)


def _append_deidentification_methods(
    dataset: pydicom.Dataset,
    *,
    protocol: int,
    regenerate_uids: bool,
) -> list[str]:
    '''Preserve existing (0012,0063) entries and append section 3 blinding documentation.'''
    existing_raw = getattr(dataset, 'DeidentificationMethod', None)
    if existing_raw is None:
        methods: list[str] = []
    elif isinstance(existing_raw, str):
        methods = [existing_raw] if existing_raw.strip() else []
    else:
        methods = [str(v) for v in existing_raw if str(v).strip()]

    additions = [
        'EDRN 3.1 blinded identifiers',
        f'EDRN 3.2 dates fixed to {BLINDED_DATE}',
        (
            'EDRN 3.3 keyed 2.25 UID regeneration'
            if regenerate_uids
            else 'EDRN 3.3 Interim UIDs retained'
        ),
    ]
    if protocol == LTP2_PROTOCOL:
        additions.append('EDRN 3.5.1 LTP2')
    additions.append(f'blindspot blind {VERSION}')

    return [entry[:64] for entry in [*methods, *additions]]


def _apply_header_updates(
    dataset: pydicom.Dataset,
    *,
    event: ImageEvent,
    protocol: int,
    regenerate_uids: bool,
) -> None:
    '''Apply section 3.1 (and 3.5.1 LTP2) header updates.'''
    event_tag = f'E-{event.image_event_external_id}'
    dataset.PatientName = f'{event_tag}^EDRN'
    dataset.PatientID = event_tag
    dataset.StudyID = event_tag
    dataset.ClinicalTrialTimePointID = 'BASELINE' if protocol == LTP2_PROTOCOL else ''
    dataset.LongitudinalTemporalOffsetFromEvent = 0.0
    dataset.LongitudinalTemporalEventType = 'BASELINE'
    dataset.PatientIdentityRemoved = 'YES'
    dataset.LongitudinalTemporalInformationModified = 'MODIFIED'
    dataset.DeidentificationMethod = _append_deidentification_methods(
        dataset,
        protocol=protocol,
        regenerate_uids=regenerate_uids,
    )
    dataset.preamble = b'\x00' * 128


def _group_files_by_folder(
    source_root: Path, dicom_files: Iterable[str], totals: Counters
) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = defaultdict(list)
    for path in dicom_files:
        try:
            folder_name = event_id_for_file(source_root, path)
        except ValueError as ex:
            _logger.warning('%s', ex)
            totals.skipped += 1
            continue
        grouped[folder_name].append(path)
    return grouped


def _extract_external_id(folder_name: str) -> str | None:
    if folder_name.startswith('E-') and len(folder_name) > 2:
        return folder_name[2:]
    return None


def _validate_blind_uid_key(blind_uid_key: str | None) -> None:
    if blind_uid_key is None:
        return
    if not blind_uid_key:
        raise ValueError('Blinding UID key must not be empty')
    interim_key = os.getenv('BLINDSPOT_UID_KEY')
    if interim_key and blind_uid_key == interim_key:
        raise ValueError('Blinding UID key must differ from BLINDSPOT_UID_KEY')


def run_blind(
    source: str | Path,
    target: str | Path,
    events: Sequence[ImageEvent],
    *,
    protocol: int,
    blind_uid_key: str | None = None,
    dry_run: bool = False,
    review_file: str | Path | None = None,
    uid_map_file: str | Path | None = None,
) -> Counters:
    '''Apply Blinded Analysis rules under ``source`` (Interim) and write flat output to ``target``.

    When ``protocol`` is 354 (LTP2), PET images are skipped and never written to ``target``.
    '''
    totals = Counters()
    skip_pet = excludes_pet(protocol)
    source_root = Path(source).resolve()
    target_root = Path(target)
    if not source_root.is_dir():
        raise ValueError(f'Not a directory: {source}')

    _validate_blind_uid_key(blind_uid_key)
    uid_mapper = UidMapper(blind_uid_key) if blind_uid_key is not None else None
    if uid_mapper is None and uid_map_file is not None:
        _logger.warning('--uid-map ignored because Interim UIDs are being retained')

    dicom_files = list(get_files(str(source_root)))
    if not dicom_files:
        _logger.warning('No DICOM files found under %s', source_root)
        return totals

    by_folder = _group_files_by_folder(source_root, dicom_files, totals)
    event_lookup = events_by_external_id(list(events))
    review = DescriptorReview()

    for folder_name, paths in sorted(by_folder.items()):
        external_id = _extract_external_id(folder_name)
        event = event_lookup.get(external_id) if external_id is not None else None
        if event is None:
            _logger.warning(
                'No DMCC event for Interim folder %s; skipping %d file(s)',
                folder_name,
                len(paths),
            )
            totals.skipped += len(paths)
            continue

        if protocol == LTP2_PROTOCOL and not is_baseline(event.visit_type_text):
            _logger.info(
                'Protocol %d (LTP2): skipping non-baseline event %s (visit=%r, %d file(s))',
                protocol,
                folder_name,
                event.visit_type_text,
                len(paths),
            )
            totals.skipped += len(paths)
            continue

        expected_study_id = f'E-{event.image_event_external_id}'
        expected_patient_id = f'P-{event.participant_external_id}'
        event_clinical_dates: set[str] = set()
        seen_names: set[str] = set()
        out_folder = target_root / expected_study_id

        for path in sorted(paths):
            try:
                ds = pydicom.dcmread(str(path), stop_before_pixels=dry_run, force=True)
            except Exception as ex:
                _logger.warning('Could not read %s: %s', path, ex)
                totals.failed += 1
                continue

            if skip_pet and is_pet_image(ds):
                _logger.info('Protocol %d (LTP2): skipping PET image %s', protocol, path)
                totals.skipped += 1
                continue

            study_id = str(getattr(ds, 'StudyID', '') or '').strip()
            if study_id and study_id != expected_study_id:
                _logger.warning(
                    'StudyID %r disagrees with folder %s for %s; skipping',
                    study_id,
                    folder_name,
                    path,
                )
                totals.skipped += 1
                continue

            patient_id = str(getattr(ds, 'PatientID', '') or '').strip()
            if patient_id and patient_id != expected_patient_id:
                _logger.warning(
                    'PatientID %r disagrees with event participant %s for %s; skipping',
                    patient_id,
                    expected_patient_id,
                    path,
                )
                totals.skipped += 1
                continue

            if dry_run:
                _logger.info(
                    'DRY RUN would blind %s (event=%s protocol=%d)',
                    path,
                    expected_study_id,
                    protocol,
                )
                totals.blinded += 1
                continue

            observed = fix_dates(ds, blinded_date=BLINDED_DATE)
            event_clinical_dates |= observed - {_FIXED_SENTINEL_DATE}

            if uid_mapper is not None:
                remap_uids(ds, uid_mapper, event_id=expected_study_id)

            clean_blinded_descriptors(ds, event, review, file_path=path)
            _apply_header_updates(
                ds,
                event=event,
                protocol=protocol,
                regenerate_uids=uid_mapper is not None,
            )

            try:
                filename = flat_name(ds)
            except ValueError as ex:
                _logger.warning('Cannot name output for %s: %s', path, ex)
                totals.failed += 1
                continue

            if filename in seen_names:
                _logger.error(
                    'Filename collision %s in %s for %s; refusing to overwrite',
                    filename,
                    expected_study_id,
                    path,
                )
                totals.failed += 1
                continue
            seen_names.add(filename)

            dest = out_folder / filename
            try:
                out_folder.mkdir(parents=True, exist_ok=True)
                ds.save_as(str(dest), enforce_file_format=True)
            except Exception as ex:
                _logger.warning('Could not write blinded copy of %s: %s', path, ex)
                totals.failed += 1
                continue

            _logger.info('Blinded %s -> %s (event=%s)', path, dest, expected_study_id)
            totals.blinded += 1

        if not dry_run and len(event_clinical_dates) > 1:
            sorted_dates = sorted(event_clinical_dates)
            _logger.warning(
                'Event %s spans multiple dates %s; collapsed to %s (review R2)',
                expected_study_id,
                sorted_dates,
                BLINDED_DATE,
            )
            review.add(
                event_id=expected_study_id,
                file_path=str(source_root / folder_name),
                keyword='MULTI_DAY_DATES',
                value=', '.join(sorted_dates),
            )

    if not dry_run:
        default_review = target_root.parent / 'blind-review.csv'
        review_path = Path(review_file) if review_file is not None else default_review
        if review.rows:
            review.write(review_path)

        if uid_mapper is not None and uid_map_file is not None:
            uid_mapper.write_map(uid_map_file)

    return totals
