# encoding: utf-8

'''Tests for deid-driven DICOM redaction.'''

import shutil
from pathlib import Path

import pydicom
import pytest
from pydicom.data import get_testdata_file

from jpl.labcas.blindspot.cli.redaction import main as redact_main
from jpl.labcas.blindspot.dicom.redact import (
    default_recipe_resource,
    load_recipe,
    patient_id_for_file,
    run_redaction,
)

_COLLECTION = Path(__file__).parent / 'dicom' / 'collection'


def test_default_recipe_loads():
    recipe = load_recipe()
    assert recipe is not None
    assert default_recipe_resource().name == 'deid.dicom.ingestion-redaction'


def test_patient_id_is_immediate_subfolder():
    source = _COLLECTION / 'site'
    assert patient_id_for_file(source, source / '1234567' / '0.dcm') == '1234567'
    assert patient_id_for_file(source, source / '2345678' / '1' / 'a' / '4.dcm') == '2345678'


def test_patient_id_depends_on_source_root():
    assert patient_id_for_file(_COLLECTION, _COLLECTION / 'site' / '1234567' / '0.dcm') == 'site'


def test_patient_id_rejects_file_directly_under_source(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    dicom = source / 'orphan.dcm'
    dicom.write_bytes(b'')
    with pytest.raises(ValueError, match='patient subfolder'):
        patient_id_for_file(source, dicom)


def test_custom_config_override(tmp_path):
    recipe_text = (
        'FORMAT dicom\n'
        '%header\n'
        'REPLACE PatientName REDACTED\n'
        'REPLACE PatientID var:patient_id\n'
    )
    path = tmp_path / 'custom.deid'
    path.write_text(recipe_text, encoding='utf-8')
    recipe = load_recipe(path)
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    (source / '999').mkdir(parents=True)
    shutil.copy2(get_testdata_file('MR_small.dcm'), source / '999' / 'MR_small.dcm')
    totals = run_redaction(source, target, recipe=recipe)
    assert totals.redacted == 1
    written = pydicom.dcmread(target / '999' / 'MR_small.dcm')
    assert str(written.PatientName) == 'REDACTED'
    assert str(written.PatientID) == '999'


def test_run_redaction_uses_subfolder_patient_ids(tmp_path):
    source = _COLLECTION / 'site'
    target = tmp_path / 'target'
    originals = {
        source / '1234567' / '0.dcm': (source / '1234567' / '0.dcm').read_bytes(),
        source / '2345678' / '2' / '6.dcm': (source / '2345678' / '2' / '6.dcm').read_bytes(),
    }

    totals = run_redaction(source, target)
    assert totals.redacted == 8
    assert totals.failed == 0
    for path, before in originals.items():
        assert path.read_bytes() == before

    written_a = pydicom.dcmread(target / '1234567' / '0.dcm')
    written_b = pydicom.dcmread(target / '2345678' / '2' / '6.dcm')
    assert str(written_a.PatientName) == 'ANONYMOUS'
    assert str(written_a.PatientID) == '1234567'
    assert str(written_b.PatientID) == '2345678'


def test_run_redaction_with_higher_source_uses_site_id(tmp_path):
    target = tmp_path / 'target'
    totals = run_redaction(_COLLECTION, target)
    assert totals.redacted == 8
    written = pydicom.dcmread(target / 'site' / '1234567' / '0.dcm')
    assert str(written.PatientID) == 'site'


def test_dry_run_does_not_write_target(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    (source / '1111111').mkdir(parents=True)
    copy = source / '1111111' / 'MR_small.dcm'
    shutil.copy2(get_testdata_file('MR_small.dcm'), copy)
    before = copy.read_bytes()

    totals = run_redaction(source, target, dry_run=True)
    assert totals.redacted == 1
    assert copy.read_bytes() == before
    assert not (target / '1111111' / 'MR_small.dcm').exists()


def test_cli_rejects_target_inside_source(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    with pytest.raises(SystemExit) as exited:
        redact_main([str(source), str(source / 'out')])
    assert exited.value.code == 2


def test_cli_redacts_from_path_patient_id(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    (source / '7654321').mkdir(parents=True)
    shutil.copy2(get_testdata_file('MR_small.dcm'), source / '7654321' / 'MR_small.dcm')
    with pytest.raises(SystemExit) as exited:
        redact_main([str(source), str(target)])
    assert exited.value.code == 0
    written = pydicom.dcmread(target / '7654321' / 'MR_small.dcm')
    assert str(written.PatientName) == 'ANONYMOUS'
    assert str(written.PatientID) == '7654321'
