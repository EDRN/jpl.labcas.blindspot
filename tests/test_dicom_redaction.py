# encoding: utf-8

'''Tests for deid-driven DICOM redaction.'''

import shutil
from pathlib import Path

import pydicom
import pytest
from pydicom.data import get_testdata_file
from pydicom.dataset import Dataset, FileDataset
from pydicom.sequence import Sequence
from pydicom.uid import ExplicitVRLittleEndian, MRImageStorage, generate_uid

from jpl.labcas.blindspot.cli.redaction import main as redact_main
from jpl.labcas.blindspot.dicom.redact import (
    default_recipe_resource,
    load_recipe,
    patient_id_for_file,
    run_redaction,
)

_SPOT_CHECK = Path(__file__).parent / 'dicom' / 'spot-check'
_SITE = _SPOT_CHECK / 'site-name'


def _write_identifying_dicom(path: Path) -> None:
    '''Write a minimal MR DICOM that includes tags the ingestion recipe must remove.'''
    sop = generate_uid()
    file_meta = Dataset()
    file_meta.MediaStorageSOPClassUID = MRImageStorage
    file_meta.MediaStorageSOPInstanceUID = sop
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(str(path), {}, file_meta=file_meta, preamble=b'\x00' * 128)
    ds.is_little_endian = True
    ds.is_implicit_VR = False
    ds.SOPClassUID = MRImageStorage
    ds.SOPInstanceUID = sop
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.Modality = 'MR'
    ds.PatientName = 'DOE^JOHN'
    ds.PatientID = 'ORIGINAL'
    ds.IssuerOfPatientID = 'HOSPITAL-A'
    ds.ScheduledPerformingPhysicianName = 'DOE^JANE'

    item = Dataset()
    item.ScheduledProcedureStepID = '1'
    item.ScheduledPerformingPhysicianName = 'SMITH^JOHN'
    ds.ScheduledProcedureStepSequence = Sequence([item])

    path.parent.mkdir(parents=True, exist_ok=True)
    ds.save_as(str(path), enforce_file_format=True)


def test_default_recipe_loads():
    recipe = load_recipe()
    assert recipe is not None
    assert default_recipe_resource().name == 'deid.dicom.ingestion-redaction'
    recipe_text = default_recipe_resource().read_text(encoding='utf-8')
    assert 'REMOVE IssuerOfPatientID' in recipe_text
    assert 'REMOVE ScheduledPerformingPhysicianName' in recipe_text


def test_run_redaction_removes_issuer_and_scheduled_physician(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    _write_identifying_dicom(source / '1234567' / 'study.dcm')

    totals = run_redaction(source, target)
    assert totals.redacted == 1
    assert totals.failed == 0

    written = pydicom.dcmread(target / '1234567' / 'study.dcm')
    assert 'IssuerOfPatientID' not in written
    assert 'ScheduledPerformingPhysicianName' not in written
    step = written.ScheduledProcedureStepSequence[0]
    assert 'ScheduledPerformingPhysicianName' not in step
    assert str(written.PatientName) == 'ANONYMOUS'
    assert str(written.PatientID) == '1234567'


def test_patient_id_is_immediate_subfolder():
    source = _SITE
    assert patient_id_for_file(source, source / '1234567' / '0.dcm') == '1234567'
    assert patient_id_for_file(source, source / '2345678' / '1' / 'a' / '4.dcm') == '2345678'


def test_patient_id_depends_on_source_root():
    assert patient_id_for_file(_SPOT_CHECK, _SITE / '1234567' / '0.dcm') == 'site-name'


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
    source = _SITE
    target = tmp_path / 'target'
    originals = {
        source / '1234567' / '0.dcm': (source / '1234567' / '0.dcm').read_bytes(),
        source / '2345678' / '2' / '6.dcm': (source / '2345678' / '2' / '6.dcm').read_bytes(),
    }

    totals = run_redaction(source, target)
    assert totals.redacted == 9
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
    totals = run_redaction(_SPOT_CHECK, target)
    assert totals.redacted == 9
    written = pydicom.dcmread(target / 'site-name' / '1234567' / '0.dcm')
    assert str(written.PatientID) == 'site-name'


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
