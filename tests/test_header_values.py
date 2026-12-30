# encoding: utf-8

'''Tests for DICOM header-value inspection.'''

from pathlib import Path

import pytest
from pydicom.dataset import Dataset, FileDataset
from pydicom.sequence import Sequence
from pydicom.tag import Tag
from pydicom.uid import ExplicitVRLittleEndian, MRImageStorage, generate_uid

from jpl.labcas.blindspot.cli.header_values import main as header_values_main
from jpl.labcas.blindspot.dicom.header_values import parse_tag, parse_tags, scan_header_values

_SPOT_CHECK = Path(__file__).parent / 'dicom' / 'spot-check'


def _write_dicom(path: Path, **attrs) -> None:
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
    for name, value in attrs.items():
        setattr(ds, name, value)

    path.parent.mkdir(parents=True, exist_ok=True)
    ds.save_as(str(path), enforce_file_format=True)


def test_parse_tag_accepts_hex_and_keyword():
    assert parse_tag('(0008,0080)') == Tag(0x0008, 0x0080)
    assert parse_tag('InstitutionName') == Tag(0x0008, 0x0080)
    assert parse_tag('(0040,0006)') == Tag('ScheduledPerformingPhysicianName')


def test_parse_tag_rejects_unknown():
    with pytest.raises(ValueError, match='Unknown DICOM tag'):
        parse_tag('NotARealTag')


def test_parse_tags_defaults_and_override():
    defaults = parse_tags(None)
    assert defaults == [
        Tag(0x0040, 0x0006),
        Tag(0x0010, 0x0021),
        Tag(0x0008, 0x0080),
        Tag(0x0008, 0x0081),
        Tag(0x0008, 0x1040),
    ]
    overridden = parse_tags(['InstitutionName', '(0008,0080)', 'PatientID'])
    assert overridden == [Tag('InstitutionName'), Tag('PatientID')]


def test_scan_skips_non_dicom_and_collects_nested_values(tmp_path):
    folder = tmp_path / 'study'
    nested = Dataset()
    nested.ScheduledPerformingPhysicianName = 'NESTED^DOC'
    _write_dicom(
        folder / 'a.dcm',
        InstitutionName='Hospital A',
        InstitutionAddress='1 Main St',
        InstitutionalDepartmentName='Radiology',
        IssuerOfPatientID='SITE-A',
        ScheduledPerformingPhysicianName='DOE^JANE',
        ScheduledProcedureStepSequence=Sequence([nested]),
    )
    _write_dicom(folder / 'nested' / 'b.dcm', InstitutionName='Hospital B')
    (folder / 'notes.txt').write_text('not dicom', encoding='utf-8')

    tags = parse_tags(None)
    scan = scan_header_values([folder], tags)

    assert scan.dicom_files == 2
    assert scan.skipped == 1
    assert scan.distinct[Tag('InstitutionName')] == {'Hospital A', 'Hospital B'}
    assert scan.distinct[Tag('ScheduledPerformingPhysicianName')] == {'DOE^JANE', 'NESTED^DOC'}
    assert scan.distinct[Tag('IssuerOfPatientID')] == {'SITE-A'}


def test_scan_walks_multiple_folders(tmp_path):
    first = tmp_path / 'one'
    second = tmp_path / 'two'
    _write_dicom(first / 'a.dcm', InstitutionName='Hospital A')
    _write_dicom(second / 'b.dcm', InstitutionName='Hospital B')

    scan = scan_header_values([first, second], parse_tags(['InstitutionName']))
    assert scan.dicom_files == 2
    assert scan.distinct[Tag('InstitutionName')] == {'Hospital A', 'Hospital B'}


def test_scan_rejects_missing_folder(tmp_path):
    with pytest.raises(ValueError, match='Not a directory'):
        scan_header_values([tmp_path / 'missing'], parse_tags(None))


def test_cli_prints_values_and_distinct_summary(tmp_path, capsys):
    folder = tmp_path / 'source'
    _write_dicom(folder / 'a.dcm', InstitutionName='Hospital A', PatientID='111')
    _write_dicom(folder / 'b.dcm', InstitutionName='Hospital A', PatientID='222')
    (folder / 'skip.me').write_bytes(b'xxxx')

    with pytest.raises(SystemExit) as exited:
        header_values_main(['--tag', 'InstitutionName', '--tag', '(0010,0020)', str(folder)])
    assert exited.value.code == 0

    output = capsys.readouterr().out
    assert 'InstitutionName = Hospital A' in output
    assert 'PatientID = 111' in output
    assert 'PatientID = 222' in output
    assert 'Distinct values:' in output
    assert 'Hospital A' in output.split('Distinct values:')[1]
    summary = output.split('Distinct values:')[1]
    assert summary.count('Hospital A') == 1
    assert '111' in summary
    assert '222' in summary


def test_cli_uses_default_tags_on_spot_check(capsys):
    with pytest.raises(SystemExit) as exited:
        header_values_main([str(_SPOT_CHECK)])
    assert exited.value.code == 0
    output = capsys.readouterr().out
    assert 'ScheduledPerformingPhysicianName = Doe^John' in output
    assert 'InstitutionName = Value Anonymized' in output
    summary = output.split('Distinct values:')[1]
    assert 'Doe^John' in summary
    assert 'Value Anonymized' in summary
    assert '(empty)' in summary


def test_cli_rejects_unknown_tag(tmp_path):
    folder = tmp_path / 'source'
    folder.mkdir()
    with pytest.raises(SystemExit) as exited:
        header_values_main(['--tag', 'NotARealTag', str(folder)])
    assert exited.value.code == 2
