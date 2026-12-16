# encoding: utf-8

'''🦮 DICOM header redaction via the deid recipe.'''

from __future__ import annotations

import logging, os
from collections.abc import Iterator
from importlib.resources import as_file, files
from pathlib import Path

from deid.config import DeidRecipe
from deid.dicom import get_files, replace_identifiers
from deid.dicom.utils import save_dicom

from .common import Counters, event_id_for_file, relative_under_source

_logger = logging.getLogger(__name__)

_DEFAULT_RECIPE = 'deid.dicom.ingestion-redaction'

# Backwards-compatible alias used by tests and package exports.
patient_id_for_file = event_id_for_file


def default_recipe_resource():
    '''Return the importlib resource for the bundled ingestion-redaction recipe.'''
    return files('jpl.labcas.blindspot.configs').joinpath(_DEFAULT_RECIPE)


def load_recipe(config: str | Path | None = None) -> DeidRecipe:
    '''Load a deid recipe from `config`, or the bundled default when omitted.'''
    if config is not None:
        path = Path(config)
        if not path.is_file():
            raise ValueError(f'Not a recipe file: {path}')
        return DeidRecipe(str(path))

    with as_file(default_recipe_resource()) as recipe_path:
        return DeidRecipe(str(recipe_path))


def _iter_dicom_files(source: Path) -> Iterator[str]:
    yield from get_files(str(source))


def run_redaction(
    source: str | Path,
    target: str | Path,
    *,
    recipe: DeidRecipe | None = None,
    config: str | Path | None = None,
    dry_run: bool = False,
) -> Counters:
    '''Apply the deid recipe under `source` and write redacted files under `target`.

    Patient ID for each file is the name of its immediate subfolder under `source`
    (the first component of the path relative to `source`). Relative paths are
    preserved under `target`. Source files are not modified.
    '''
    totals = Counters()
    source_root = Path(source).resolve()
    target_root = Path(target)
    if not source_root.is_dir():
        raise ValueError(f'Not a directory: {source}')

    recipe = recipe if recipe is not None else load_recipe(config)
    dicom_files = list(_iter_dicom_files(source_root))
    if not dicom_files:
        _logger.warning('No DICOM files found under %s', source_root)
        return totals

    ids: dict[str, dict[str, str]] = {}
    eligible: list[str] = []
    for path in dicom_files:
        try:
            patient_id = patient_id_for_file(source_root, path)
        except ValueError as ex:
            _logger.warning('%s', ex)
            totals.skipped += 1
            continue
        absolute = os.path.abspath(path)
        ids[absolute] = {'patient_id': patient_id}
        eligible.append(path)

    if not eligible:
        _logger.warning('No DICOM files with a patient subfolder under %s', source_root)
        return totals

    cleaned = replace_identifiers(
        eligible,
        ids=ids,
        deid=recipe,
        save=False,
        strip_sequences=False,
    )

    if dry_run:
        for path in eligible:
            patient_id = ids[os.path.abspath(path)]['patient_id']
            _logger.info('DRY RUN would redact %s (patient_id=%s)', path, patient_id)
            totals.redacted += 1
        return totals

    for dicom_file, dataset in zip(eligible, cleaned, strict=True):
        relative = relative_under_source(source_root, dicom_file)
        output_folder = target_root / relative.parent
        try:
            output_folder.mkdir(parents=True, exist_ok=True)
            written = save_dicom(
                dicom=dataset,
                dicom_file=dicom_file,
                output_folder=str(output_folder),
                overwrite=True,
            )
        except Exception as ex:
            _logger.warning('Could not write redacted copy of %s: %s', dicom_file, ex)
            totals.failed += 1
            continue
        patient_id = ids[os.path.abspath(dicom_file)]['patient_id']
        _logger.info('Redacted %s -> %s (patient_id=%s)', dicom_file, written, patient_id)
        totals.redacted += 1

    return totals
