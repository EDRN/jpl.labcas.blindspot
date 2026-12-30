# encoding: utf-8

'''🦮 Interim / Public-Ready DICOM scrubbing (EDRN workflow section 2).'''

from __future__ import annotations

import logging
import os
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path

import pydicom
from deid.config import DeidRecipe
from deid.dicom import get_files, get_identifiers, replace_identifiers
from deid.dicom.utils import save_dicom

from jpl.labcas.blindspot import VERSION
from jpl.labcas.blindspot.dmcc_api import ImageEvent, events_by_identifier
from jpl.labcas.blindspot.dicom.common import (
    Counters,
    event_id_for_file,
    excludes_pet,
    is_pet_image,
    relative_under_source,
    replace_file_meta,
)
from jpl.labcas.blindspot.dicom.interim_functions import (
    DescriptorReview,
    EventContext,
    InterimFunctions,
    build_kept_private_creators,
    compute_event_date_shift,
    parse_study_date,
)
from jpl.labcas.blindspot.dicom.interim_recipe import build_interim_recipe, default_recipes
from jpl.labcas.blindspot.dicom.paths import PathSanitizationError, sanitize_relative_path
from jpl.labcas.blindspot.dicom.uids import UidMapper

_logger = logging.getLogger(__name__)

# DICOM CID 7050 codes for DeidentificationMethodCodeSequence (from luwakx / PS3.16).
_RECIPE_TO_CID7050: dict[str, tuple[str, str, str]] = {
    'basic_profile': ('113100', 'DCM', 'Basic Application Confidentiality Profile'),
    'clean_pixel_data': ('113101', 'DCM', 'Clean Pixel Data Option'),
    'clean_recognizable_visual_features': (
        '113102',
        'DCM',
        'Clean Recognizable Visual Features Option',
    ),
    'clean_graphics': ('113103', 'DCM', 'Clean Graphics Option'),
    'clean_structured_content': ('113104', 'DCM', 'Clean Structured Content Option'),
    'clean_descriptors': ('113105', 'DCM', 'Clean Descriptors Option'),
    'retain_long_full_dates': (
        '113106',
        'DCM',
        'Retain Longitudinal Temporal Information Full Dates Option',
    ),
    'retain_long_modified_dates': (
        '113107',
        'DCM',
        'Retain Longitudinal Temporal Information Modified Dates Option',
    ),
    'retain_patient_chars': ('113108', 'DCM', 'Retain Patient Characteristics Option'),
    'retain_device_id': ('113109', 'DCM', 'Retain Device Identity Option'),
    'retain_uid': ('113110', 'DCM', 'Retain UIDs Option'),
    'retain_safe_private_tags': ('113111', 'DCM', 'Retain Safe Private Option'),
    'retain_institution_id': ('113112', 'DCM', 'Retain Institution Identity Option'),
}


def _deidentification_method_values(recipes: Sequence[str]) -> list[str]:
    '''Multi-valued (0012,0063) entries, each at most 64 characters.'''
    option_names = ', '.join(recipes)
    candidates = [
        'PS3.15 Basic Application Level Confidentiality Profile',
        f'Options: {option_names}'[:64],
        'EDRN Interim 2.2 header updates',
        'EDRN 2.3 date shift (1960-01-01 + offset)',
        'EDRN 2.4 keyed 2.25 UID regeneration',
        f'blindspot scrub {VERSION}',
    ]
    return [value[:64] for value in candidates]


def _code_sequence_items(recipes: Sequence[str], *, pixel_data_reviewed: bool) -> list[pydicom.Dataset]:
    names = list(recipes)
    if pixel_data_reviewed and 'clean_pixel_data' not in names:
        names.append('clean_pixel_data')
    items: list[pydicom.Dataset] = []
    for name in names:
        if name not in _RECIPE_TO_CID7050:
            continue
        if name == 'clean_pixel_data' and not pixel_data_reviewed:
            continue
        code_value, scheme, meaning = _RECIPE_TO_CID7050[name]
        item = pydicom.Dataset()
        item.CodeValue = code_value
        item.CodingSchemeDesignator = scheme
        item.CodeMeaning = meaning
        items.append(item)
    items.sort(key=lambda ds: ds.CodeValue)
    return items


def _read_header_basics(path: str | Path) -> dict:
    '''Read StudyDate, PET detection, and a few identifying attributes without pixel data.'''
    ds = pydicom.dcmread(
        str(path),
        stop_before_pixels=True,
        specific_tags=[
            'SOPClassUID',
            'Modality',
            'StudyDate',
            'PatientID',
            'PatientName',
            'AccessionNumber',
            'SOPInstanceUID',
            'StudyInstanceUID',
            'SeriesInstanceUID',
        ],
        force=True,
    )
    return {
        'is_pet': is_pet_image(ds),
        'study_date': parse_study_date(getattr(ds, 'StudyDate', None)),
        'patient_id': str(getattr(ds, 'PatientID', '') or ''),
        'patient_name': str(getattr(ds, 'PatientName', '') or ''),
        'accession_number': str(getattr(ds, 'AccessionNumber', '') or ''),
        'uids': {
            str(getattr(ds, name, '') or '')
            for name in ('SOPInstanceUID', 'StudyInstanceUID', 'SeriesInstanceUID')
            if getattr(ds, name, None)
        },
    }


def _finalize_dataset(
    dataset: pydicom.Dataset,
    *,
    recipes: Sequence[str],
    pixel_data_reviewed: bool,
    event: ImageEvent,
) -> None:
    '''Apply post-deid documentation tags, file meta replacement, and preamble blanking.'''
    dataset.DeidentificationMethod = _deidentification_method_values(recipes)
    dataset.DeidentificationMethodCodeSequence = _code_sequence_items(
        recipes, pixel_data_reviewed=pixel_data_reviewed
    )
    dataset.PatientIdentityRemoved = 'YES'
    dataset.LongitudinalTemporalInformationModified = 'MODIFIED'
    # Ensure EDRN identity tags exist even when absent from the source dataset.
    dataset.PatientID = f'P-{event.participant_external_id}'
    dataset.PatientName = f'P-{event.participant_external_id}^EDRN'
    dataset.StudyID = f'E-{event.image_event_external_id}'
    dataset.ClinicalTrialTimePointID = event.visit_type_text
    try:
        dataset.LongitudinalTemporalOffsetFromEvent = float(event.date_offset_days)
    except (TypeError, ValueError):
        _logger.warning(
            'Could not set LongitudinalTemporalOffsetFromEvent from %r',
            event.date_offset_days,
        )
    if event.reference_event_text:
        dataset.LongitudinalTemporalEventType = event.reference_event_text
    if pixel_data_reviewed:
        dataset.BurnedInAnnotation = 'NO'

    # PS3.15 E.1.1: the File Meta Information and preamble must describe the
    # de-identifying application, not the system that wrote the original file.
    replace_file_meta(dataset)
    dataset.preamble = b'\x00' * 128


def _group_files_by_event(
    source_root: Path, dicom_files: Iterable[str], totals: Counters
) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = defaultdict(list)
    for path in dicom_files:
        try:
            event_id = event_id_for_file(source_root, path)
        except ValueError as ex:
            _logger.warning('%s', ex)
            totals.skipped += 1
            continue
        grouped[event_id].append(path)
    return grouped


def run_scrub(
    source: str | Path,
    target: str | Path,
    events: Sequence[ImageEvent],
    *,
    uid_key: str,
    protocol: int | None = None,
    recipe: DeidRecipe | None = None,
    recipes: list[str] | None = None,
    pixel_data_reviewed: bool = False,
    dry_run: bool = False,
    review_file: str | Path | None = None,
    uid_map_file: str | Path | None = None,
    save_recipe: str | Path | None = None,
) -> Counters:
    '''Apply Interim de-identification under ``source`` and write to ``target``.

    When ``protocol`` is 354 (LTP2), PET images are skipped and never written to ``target``.
    '''
    totals = Counters()
    skip_pet = excludes_pet(protocol)
    source_root = Path(source).resolve()
    target_root = Path(target)
    if not source_root.is_dir():
        raise ValueError(f'Not a directory: {source}')

    selected = list(recipes) if recipes is not None else default_recipes()
    if not pixel_data_reviewed:
        _logger.warning(
            'Clean Pixel Data Option not claimed: pass --pixel-data-reviewed after section 1.2 review'
        )

    recipe = recipe if recipe is not None else build_interim_recipe(selected, save_recipe=save_recipe)
    kept_creators = build_kept_private_creators(recipe)

    dicom_files = list(get_files(str(source_root)))
    if not dicom_files:
        _logger.warning('No DICOM files found under %s', source_root)
        return totals

    by_event = _group_files_by_event(source_root, dicom_files, totals)
    event_lookup = events_by_identifier(list(events))
    uid_mapper = UidMapper(uid_key)
    review = DescriptorReview()
    funcs = InterimFunctions(uid_mapper, review)

    for event_id, paths in sorted(by_event.items()):
        event = event_lookup.get(event_id)
        if event is None:
            _logger.warning('No DMCC event for folder %s; skipping %d file(s)', event_id, len(paths))
            totals.skipped += len(paths)
            continue

        headers: dict[str, dict] = {}
        study_dates = []
        event_failed = False
        eligible: list[str] = []
        for path in paths:
            try:
                header = _read_header_basics(path)
            except Exception as ex:
                _logger.warning('Could not read %s: %s', path, ex)
                totals.failed += 1
                continue
            # Excluded before the date shift so a PET StudyDate cannot influence the event.
            if skip_pet and header['is_pet']:
                _logger.info('Protocol %d (LTP2): skipping PET image %s', protocol, path)
                totals.skipped += 1
                continue
            headers[os.path.abspath(path)] = header
            if header['patient_id'] and header['patient_id'] != event_id:
                _logger.warning(
                    'PatientID %r disagrees with event folder %s for %s; skipping',
                    header['patient_id'],
                    event_id,
                    path,
                )
                totals.skipped += 1
                continue
            study_dates.append(header['study_date'])
            eligible.append(path)

        if not eligible:
            continue

        try:
            shift_days = compute_event_date_shift(
                study_dates, event.date_offset_days, event_id=event_id
            )
        except ValueError as ex:
            _logger.error('%s', ex)
            totals.events_failed += 1
            totals.failed += len(eligible)
            continue

        if not event.reference_event_text:
            _logger.warning(
                'Event %s: referenceEventText not provided; omitting LongitudinalTemporalEventType',
                event_id,
            )

        context = EventContext(
            event=event,
            date_shift_days=shift_days,
            uid_mapper=uid_mapper,
            review=review,
            kept_private_creators=kept_creators,
        )
        funcs.set_event_context(context)

        if dry_run:
            for path in eligible:
                _logger.info(
                    'DRY RUN would scrub %s (event=%s external=%s shift=%+d)',
                    path,
                    event_id,
                    event.image_event_external_id,
                    shift_days,
                )
                totals.scrubbed += 1
            continue

        # Process one file at a time so per-file originals are available to descriptor cleaning.
        for path in eligible:
            absolute = os.path.abspath(path)
            header = headers[absolute]
            funcs.set_file_originals(
                patient_id=header['patient_id'],
                patient_name=header['patient_name'],
                file_path=path,
            )
            try:
                items = get_identifiers([path], expand_sequences=True)
            except Exception as ex:
                _logger.warning('get_identifiers failed for %s: %s', path, ex)
                totals.failed += 1
                continue

            for key in items:
                items[key].update(context.deid_vars())
                funcs.inject_into(items[key])

            try:
                cleaned = replace_identifiers(
                    [path],
                    deid=recipe,
                    ids=items,
                    strip_sequences=False,
                    remove_private=False,
                    save=False,
                    force=True,
                )
            except Exception as ex:
                _logger.warning('replace_identifiers failed for %s: %s', path, ex)
                totals.failed += 1
                continue

            if not cleaned:
                _logger.warning('No cleaned dataset for %s', path)
                totals.failed += 1
                continue

            dataset = cleaned[0]
            _finalize_dataset(
                dataset,
                recipes=selected,
                pixel_data_reviewed=pixel_data_reviewed,
                event=event,
            )

            relative = relative_under_source(source_root, path)
            try:
                out_relative = sanitize_relative_path(
                    relative,
                    event,
                    uid_mapper,
                    original_patient_id=header['patient_id'],
                    original_patient_name=header['patient_name'],
                    accession_number=header['accession_number'],
                    original_uids=header['uids'],
                )
            except PathSanitizationError as ex:
                _logger.warning('Path sanitization failed for %s: %s', path, ex)
                review.add(
                    event_id=event_id,
                    file_path=path,
                    keyword='PATH',
                    value=str(ex),
                )
                totals.failed += 1
                continue

            output_folder = target_root / out_relative.parent
            try:
                output_folder.mkdir(parents=True, exist_ok=True)
                # save_dicom uses the source basename; rename after if the stem changed.
                written = save_dicom(
                    dicom=dataset,
                    dicom_file=path,
                    output_folder=str(output_folder),
                    overwrite=True,
                )
                written_path = Path(written)
                desired = target_root / out_relative
                if written_path.resolve() != desired.resolve():
                    desired.parent.mkdir(parents=True, exist_ok=True)
                    written_path.replace(desired)
                    written_path = desired
            except Exception as ex:
                _logger.warning('Could not write scrubbed copy of %s: %s', path, ex)
                totals.failed += 1
                continue

            _logger.info(
                'Scrubbed %s -> %s (event=%s)',
                path,
                written_path,
                event.image_event_external_id,
            )
            totals.scrubbed += 1

    default_review = target_root.parent / 'scrub-review.csv'
    review_path = Path(review_file) if review_file is not None else default_review
    if review.rows:
        review.write(review_path)

    if uid_map_file is not None:
        uid_mapper.write_map(uid_map_file)

    return totals
