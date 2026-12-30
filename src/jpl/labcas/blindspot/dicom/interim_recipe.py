# encoding: utf-8

'''🦮 Build the Interim (section 2) deid recipe from luwakx + EDRN overrides.'''

from __future__ import annotations

import logging
import re
import tempfile
from importlib.resources import as_file, files
from pathlib import Path

from deid.config import DeidRecipe
from luwakx.recipe.anonymization_recipe_builder import make_recipe_file

_logger = logging.getLogger(__name__)

_OVERRIDES_NAME = 'deid.dicom.interim-overrides'

# Default Interim option set (section 2.1). Study-specific options are added by flags.
DEFAULT_RECIPES: tuple[str, ...] = (
    'basic_profile',
    'retain_long_modified_dates',
    'retain_patient_chars',
    'retain_safe_private_tags',
    'clean_descriptors',
)

# Tags whose generated actions are replaced by the overrides file. Match either the
# hex form used by luwakx or the keyword form used in the overrides file.
_OVERRIDE_TAG_TOKENS: frozenset[str] = frozenset(
    {
        '(0010,0010)',
        '(0010,0020)',
        '(0020,0010)',
        '(0010,2110)',
        '(0038,0050)',
        '(0038,0500)',
        '(0012,0050)',
        '(0010,0030)',
        'PatientName',
        'PatientID',
        'StudyID',
        'Allergies',
        'SpecialNeeds',
        'PatientState',
        'ClinicalTrialTimePointID',
        'PatientBirthDate',
        '(0008,0080)',
        '(0008,1010)',
        'InstitutionName',
        'StationName',
        'AdditionalPatientHistory',
        'AdmittingDiagnosesDescription',
        'OriginalAttributesSequence',
        'NameOfPhysiciansReadingStudy',
        'OperatorsName',
        'IssuerOfPatientID',
        'OtherPatientIDs',
        'OtherPatientNames',
        'PatientAddress',
        'PatientBirthName',
        'PatientComments',
        'PatientMotherBirthName',
        'PatientTelephoneNumbers',
        'PerformingPhysicianName',
        'ScheduledPerformingPhysicianName',
        'PhysiciansOfRecord',
        'RequestingPhysician',
        'RequestingService',
        'StudyComments',
        'DeviceSerialNumber',
        'RequestAttributesSequence',
        'ReferringPhysicianIdentificationSequence',
        'PhysiciansOfRecordIdentificationSequence',
        'PhysiciansReadingStudyIdentificationSequence',
        'ReferencedPatientSequence',
        'PerformingPhysicianIdentificationSequence',
        'OperatorIdentificationSequence',
        'ReferencedStudySequence',
        'ReferencedPerformedProcedureStepSequence',
        'ReferringPhysicianName',
        'AccessionNumber',
        'FillerOrderNumberImagingServiceRequest',
        '(0008,1080)',
        '(0008,0090)',
        '(0008,0050)',
        '(0018,1000)',
        '(0040,0275)',
        '(0040,2017)',
        '(0008,1060)',
        '(0008,1070)',
        '(0010,0021)',
        '(0010,1000)',
        '(0010,1001)',
        '(0010,1040)',
        '(0010,1005)',
        '(0010,4000)',
        '(0010,1060)',
        '(0010,2154)',
        '(0008,1050)',
        '(0040,0006)',
        '(0008,1048)',
        '(0032,1032)',
        '(0032,1033)',
        '(0032,4000)',
        '(0010,21B0)',
        '(0400,0561)',
        '(0008,0096)',
        '(0008,1049)',
        '(0008,1062)',
        '(0008,1120)',
        '(0008,1052)',
        '(0008,1072)',
        '(0008,1110)',
        '(0008,1111)',
    }
)

_ACTION_RE = re.compile(
    r'^(KEEP|REMOVE|BLANK|REPLACE|JITTER|ADD)\s+(\S+)',
    re.IGNORECASE,
)


def default_recipes(
    *,
    clean_graphics: bool = False,
    clean_structured_content: bool = False,
) -> list[str]:
    '''Return the Interim recipe name list, with optional study-specific options.'''
    recipes = list(DEFAULT_RECIPES)
    if clean_graphics:
        recipes.append('clean_graphics')
    if clean_structured_content:
        recipes.append('clean_structured_content')
    return recipes


def overrides_resource():
    '''Return the importlib resource for the bundled Interim overrides recipe.'''
    return files('jpl.labcas.blindspot.configs').joinpath(_OVERRIDES_NAME)


def _line_targets_override(line: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped.startswith('#'):
        return False
    # Always drop luwakx's placeholder method string; finalize writes the EDRN text.
    if stripped.upper().startswith('ADD DEIDENTIFICATIONMETHOD'):
        return True
    match = _ACTION_RE.match(stripped)
    if not match:
        return False
    field = match.group(2)
    # Field may be a tag, keyword, or "ALL".
    if field.upper() == 'ALL':
        return False
    if field in _OVERRIDE_TAG_TOKENS:
        return True
    # Strip trailing punctuation from private-creator forms if any.
    if field.upper() in {t.upper() for t in _OVERRIDE_TAG_TOKENS}:
        return True
    return False


def _strip_overridden_lines(recipe_text: str) -> str:
    kept: list[str] = []
    for line in recipe_text.splitlines():
        if _line_targets_override(line):
            _logger.debug('Stripped generated recipe line: %s', line.strip())
            continue
        kept.append(line)
    return '\n'.join(kept).rstrip() + '\n'


def _read_overrides() -> str:
    with as_file(overrides_resource()) as path:
        text = Path(path).read_text(encoding='utf-8')
    # Drop FORMAT / %header from the overrides file; the generated recipe already has them.
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            lines.append(line)
            continue
        if stripped.upper().startswith('FORMAT ') or stripped.upper() == '%HEADER':
            continue
        lines.append(line)
    return '\n'.join(lines).rstrip() + '\n'


def build_interim_recipe(
    recipes: list[str] | None = None,
    *,
    recipe_folder: str | Path | None = None,
    save_recipe: str | Path | None = None,
) -> DeidRecipe:
    '''Generate a luwakx PS3.15 recipe, apply EDRN overrides, and return a DeidRecipe.

    When ``recipe_folder`` is omitted a temporary directory is used. When
    ``save_recipe`` is set the final recipe text is also copied there for inspection.
    '''
    selected = list(recipes) if recipes is not None else default_recipes()
    if recipe_folder is None:
        tmp = tempfile.TemporaryDirectory(prefix='blindspot-interim-recipe-')
        folder = Path(tmp.name)
        # Keep the TemporaryDirectory alive by attaching it to the returned object below.
        keep_tmp = tmp
    else:
        folder = Path(recipe_folder)
        folder.mkdir(parents=True, exist_ok=True)
        keep_tmp = None

    generated = make_recipe_file(selected, str(folder))
    if not generated:
        raise RuntimeError('luwakx make_recipe_file failed to produce a recipe')

    generated_text = Path(generated).read_text(encoding='utf-8')
    merged = _strip_overridden_lines(generated_text) + '\n' + _read_overrides()
    final_path = folder / 'deid.dicom.interim'
    final_path.write_text(merged, encoding='utf-8')
    _logger.info('Interim recipe written to %s', final_path)

    if save_recipe is not None:
        save_path = Path(save_recipe)
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_text(merged, encoding='utf-8')
        _logger.info('Interim recipe also saved to %s', save_path)

    recipe = DeidRecipe(str(final_path))
    # Prevent premature cleanup of a temporary recipe folder while deid still needs it.
    if keep_tmp is not None:
        recipe._blindspot_recipe_tmpdir = keep_tmp  # noqa: SLF001
    return recipe
