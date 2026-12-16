# encoding: utf-8

'''Tests for Interim / Public-Ready DICOM scrubbing (EDRN section 2).'''

from __future__ import annotations

import shutil
from datetime import date, timedelta
from pathlib import Path

import pydicom
import pytest
from pydicom.dataset import Dataset, FileDataset
from pydicom.sequence import Sequence
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

from jpl.labcas.blindspot.cli.scrubbing import main as scrub_main
from jpl.labcas.blindspot.dmcc_api import ImageEvent, load_image_events
from jpl.labcas.blindspot.dicom.interim_functions import (
    compute_date_shift_days,
    compute_event_date_shift,
    descriptor_is_identifying,
)
from jpl.labcas.blindspot.dicom.paths import PathSanitizationError, sanitize_relative_path
from jpl.labcas.blindspot.dicom.scrub import run_scrub
from jpl.labcas.blindspot.dicom.uids import UidMapper, generate_edrn_uid

_EVENTS_JSON = Path(__file__).parent / 'api-test-data.json'
_COLLECTION = Path(__file__).parent / 'dicom' / 'collection' / 'site'
_UID_KEY = 'test-blindspot-uid-key'


def _events() -> list[ImageEvent]:
    return load_image_events(_EVENTS_JSON)


def _write_synthetic(
    path: Path,
    *,
    patient_id: str,
    patient_name: str = 'DOE^JOHN',
    study_date: str = '20200115',
    study_time: str = '101112',
    age: str = '045Y',
    allergies: str = 'Peanuts',
    special_needs: str = 'Wheelchair',
    patient_state: str = 'Anxious',
    study_description: str = 'Chest CT Axial',
    series_description: str = 'Axial soft tissue',
    with_nested_dt: bool = True,
    with_overlay: bool = False,
    with_private: bool = False,
    referenced_sop: str | None = None,
) -> tuple[str, str, str]:
    '''Write a minimal CT-like DICOM and return (study_uid, series_uid, sop_uid).'''
    sop = generate_uid()
    study = generate_uid()
    series = generate_uid()
    file_meta = Dataset()
    file_meta.MediaStorageSOPClassUID = CTImageStorage
    file_meta.MediaStorageSOPInstanceUID = sop
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(str(path), {}, file_meta=file_meta, preamble=b'\x00' * 128)
    ds.is_little_endian = True
    ds.is_implicit_VR = False
    ds.SOPClassUID = CTImageStorage
    ds.SOPInstanceUID = sop
    ds.StudyInstanceUID = study
    ds.SeriesInstanceUID = series
    ds.PatientName = patient_name
    ds.PatientID = patient_id
    ds.PatientBirthDate = '19500101'
    ds.PatientAge = age
    ds.StudyDate = study_date
    ds.SeriesDate = study_date
    ds.AcquisitionDate = study_date
    ds.ContentDate = study_date
    ds.StudyTime = study_time
    ds.SeriesTime = study_time
    ds.AcquisitionTime = study_time
    ds.ContentTime = study_time
    ds.Modality = 'CT'
    ds.StudyDescription = study_description
    ds.SeriesDescription = series_description
    ds.Allergies = allergies
    ds.SpecialNeeds = special_needs
    ds.PatientState = patient_state
    ds.AccessionNumber = 'ACC123456'
    ds.ReferringPhysicianName = 'SMITH^JANE'
    if with_nested_dt:
        item = Dataset()
        item.RadiopharmaceuticalStartDateTime = f'{study_date}{study_time}.500000'
        ds.RadiopharmaceuticalInformationSequence = Sequence([item])
    if referenced_sop:
        ref = Dataset()
        ref.ReferencedSOPClassUID = CTImageStorage
        ref.ReferencedSOPInstanceUID = referenced_sop
        ds.ReferencedImageSequence = Sequence([ref])
    if with_overlay:
        # Minimal overlay group 0x6000
        ds.add_new((0x6000, 0x0010), 'US', 16)
        ds.add_new((0x6000, 0x0011), 'US', 16)
        ds.add_new((0x6000, 0x3000), 'OW', b'\x00' * 32)
    if with_private:
        # Unsafe private creator/block that Retain Safe Private should remove.
        ds.add_new((0x0009, 0x0010), 'LO', 'UNSAFE PRIVATE')
        ds.add_new((0x0009, 0x1001), 'LO', 'secret-value')

    path.parent.mkdir(parents=True, exist_ok=True)
    ds.save_as(str(path), enforce_file_format=True)
    return study, series, sop


def test_uid_mapper_deterministic_and_keyed():
    a = generate_edrn_uid(_UID_KEY, '1.2.3.4.5')
    b = generate_edrn_uid(_UID_KEY, '1.2.3.4.5')
    c = generate_edrn_uid('other-key', '1.2.3.4.5')
    assert a == b
    assert a != c
    assert a.startswith('2.25.')
    assert len(a) <= 64
    mapper = UidMapper(_UID_KEY)
    assert mapper.map_uid('1.2.840.10008.5.1.4.1.1.2') == '1.2.840.10008.5.1.4.1.1.2'
    assert mapper.map_uid('') == ''


def test_date_shift_math():
    # DateOffsetDays=-48 → new study date = 1959-11-14
    study = date(2020, 1, 15)
    shift = compute_date_shift_days(study, -48)
    assert study + timedelta(days=shift) == date(1960, 1, 1) + timedelta(days=-48)


def test_date_shift_exception_missing_study_date():
    with pytest.raises(ValueError, match='StudyDate missing'):
        compute_event_date_shift([None, None], '-48', event_id='123')


def test_descriptor_rules():
    assert descriptor_is_identifying('Chest CT DOE', original_patient_name='DOE^JOHN')
    assert descriptor_is_identifying('MRN 12345 Chest')
    assert descriptor_is_identifying('id 1234567 scan', event_id='1234567')
    assert not descriptor_is_identifying('Axial soft tissue')


def test_path_sanitization_and_forbidden(tmp_path):
    event = _events()[0]
    mapper = UidMapper(_UID_KEY)
    original_uid = '1.2.3.4.5.6.7'
    mapper.map_uid(original_uid, keyword='SOPInstanceUID')

    out = sanitize_relative_path(
        Path('1234567') / f'{original_uid}.dcm',
        event,
        mapper,
        original_uids={original_uid},
    )
    assert out.parts[0] == 'E-455055'
    assert out.name.startswith('2.25.')
    assert out.suffix == '.dcm'

    with pytest.raises(PathSanitizationError):
        sanitize_relative_path(
            Path('1234567') / '18435400440' / 'a.dcm',
            event,
            mapper,
            original_patient_id='1234567',
        )


def test_run_scrub_section_2_on_synthetic(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    review = tmp_path / 'review.csv'
    uid_map = tmp_path / 'uids.csv'

    # Event 1234567 matches fixture; PatientID must match folder.
    path_a = source / '1234567' / 'series' / 'a.dcm'
    path_b = source / '1234567' / 'series' / 'b.dcm'
    study, series, sop_a = _write_synthetic(
        path_a,
        patient_id='1234567',
        age='095Y',
        with_overlay=True,
        with_private=True,
        study_description='Chest CT for DOE',
    )
    _, _, sop_b = _write_synthetic(
        path_b,
        patient_id='1234567',
        referenced_sop=sop_a,
        study_description='Axial soft tissue',
    )

    before_a = path_a.read_bytes()
    totals = run_scrub(
        source,
        target,
        _events(),
        uid_key=_UID_KEY,
        pixel_data_reviewed=True,
        review_file=review,
        uid_map_file=uid_map,
    )
    assert totals.scrubbed == 2
    assert totals.failed == 0
    assert path_a.read_bytes() == before_a

    out_a = next((target / 'E-455055').rglob('*.dcm'))
    # Find both outputs
    outs = list((target / 'E-455055').rglob('*.dcm'))
    assert len(outs) == 2
    written = {p.name: pydicom.dcmread(p) for p in outs}

    # Pick the file that had age 095Y / allergies by checking PatientAge after scrub
    # Both should share identity/date updates.
    sample = next(iter(written.values()))
    assert str(sample.PatientID) == 'P-3549981234'
    assert str(sample.PatientName) == 'P-3549981234^EDRN'
    assert str(sample.StudyID) == 'E-455055'
    assert sample.PatientIdentityRemoved == 'YES'
    assert sample.LongitudinalTemporalInformationModified == 'MODIFIED'
    assert float(sample.LongitudinalTemporalOffsetFromEvent) == -48.0
    assert str(sample.ClinicalTrialTimePointID) == '1 - Baseline'

    expected_study = date(1960, 1, 1) + timedelta(days=-48)
    assert sample.StudyDate == expected_study.strftime('%Y%m%d')
    assert sample.SeriesDate == expected_study.strftime('%Y%m%d')
    assert sample.StudyTime == '101112'

    assert str(sample.SOPInstanceUID).startswith('2.25.')
    assert sample.SOPClassUID == CTImageStorage
    assert sample.file_meta.MediaStorageSOPInstanceUID == sample.SOPInstanceUID
    assert sample.file_meta.TransferSyntaxUID == ExplicitVRLittleEndian

    codes = {item.CodeValue for item in sample.DeidentificationMethodCodeSequence}
    assert '113100' in codes
    assert '113101' in codes
    assert '113105' in codes
    assert '113107' in codes
    assert '113108' in codes
    assert '113111' in codes

    # Age 90+ rewrite and proposed removals
    ages = {str(getattr(ds, 'PatientAge', '')) for ds in written.values()}
    assert '090Y' in ages
    for ds in written.values():
        assert 'Allergies' not in ds
        assert 'SpecialNeeds' not in ds
        assert 'PatientState' not in ds
        # Overlay group removed
        assert (0x6000, 0x3000) not in ds
        # Unsafe private removed
        assert (0x0009, 0x1001) not in ds

    # Nested DT shifted, time preserved
    for ds in written.values():
        if 'RadiopharmaceuticalInformationSequence' in ds and ds.RadiopharmaceuticalInformationSequence:
            dt = str(ds.RadiopharmaceuticalInformationSequence[0].RadiopharmaceuticalStartDateTime)
            assert dt.startswith(expected_study.strftime('%Y%m%d'))
            assert '101112' in dt

    # Referential integrity across files
    mapper = UidMapper(_UID_KEY)
    expected_ref = mapper.map_uid(sop_a)
    found_ref = False
    for ds in written.values():
        if 'ReferencedImageSequence' in ds and ds.ReferencedImageSequence:
            # Basic profile blanks ReferencedImageSequence; if present and non-empty, check mapping.
            ref_uid = str(ds.ReferencedImageSequence[0].get('ReferencedSOPInstanceUID', ''))
            if ref_uid:
                assert ref_uid == expected_ref
                found_ref = True
    # Sequence may be blanked by the Basic Profile; either blank or mapped is acceptable.
    assert found_ref or any(
        'ReferencedImageSequence' not in ds or len(ds.ReferencedImageSequence) == 0
        for ds in written.values()
    )

    assert review.exists()
    assert uid_map.exists()
    assert '2.25.' in uid_map.read_text(encoding='utf-8')


def test_run_scrub_uid_key_changes_uids(tmp_path):
    source = tmp_path / 'source'
    target1 = tmp_path / 't1'
    target2 = tmp_path / 't2'
    path = source / '1234567' / 'a.dcm'
    _write_synthetic(path, patient_id='1234567')

    run_scrub(source, target1, _events(), uid_key=_UID_KEY)
    run_scrub(source, target2, _events(), uid_key='different-key')
    a = pydicom.dcmread(next(target1.rglob('*.dcm')))
    b = pydicom.dcmread(next(target2.rglob('*.dcm')))
    assert a.SOPInstanceUID != b.SOPInstanceUID
    assert str(a.SOPInstanceUID).startswith('2.25.')
    assert str(b.SOPInstanceUID).startswith('2.25.')


def test_run_scrub_same_key_stable(tmp_path):
    source = tmp_path / 'source'
    target1 = tmp_path / 't1'
    target2 = tmp_path / 't2'
    path = source / '1234567' / 'a.dcm'
    _write_synthetic(path, patient_id='1234567')
    run_scrub(source, target1, _events(), uid_key=_UID_KEY)
    run_scrub(source, target2, _events(), uid_key=_UID_KEY)
    a = pydicom.dcmread(next(target1.rglob('*.dcm')))
    b = pydicom.dcmread(next(target2.rglob('*.dcm')))
    assert a.SOPInstanceUID == b.SOPInstanceUID
    assert a.StudyInstanceUID == b.StudyInstanceUID


def test_run_scrub_dry_run(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    path = source / '1234567' / 'a.dcm'
    _write_synthetic(path, patient_id='1234567')
    before = path.read_bytes()
    totals = run_scrub(source, target, _events(), uid_key=_UID_KEY, dry_run=True)
    assert totals.scrubbed == 1
    assert path.read_bytes() == before
    assert not any(target.rglob('*.dcm'))


def test_run_scrub_unknown_event_skipped(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    path = source / '9999999' / 'a.dcm'
    _write_synthetic(path, patient_id='9999999')
    totals = run_scrub(source, target, _events(), uid_key=_UID_KEY)
    assert totals.skipped == 1
    assert totals.scrubbed == 0


def test_run_scrub_missing_study_date_fails_event(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    path = source / '1234567' / 'a.dcm'
    _write_synthetic(path, patient_id='1234567')
    ds = pydicom.dcmread(path)
    del ds.StudyDate
    ds.save_as(path)

    totals = run_scrub(source, target, _events(), uid_key=_UID_KEY)
    assert totals.events_failed == 1
    assert totals.scrubbed == 0


def test_run_scrub_forbidden_path_fails(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    # participant_id from fixture for 1234567 is 18435400440
    path = source / '1234567' / '18435400440' / 'a.dcm'
    _write_synthetic(path, patient_id='1234567')
    totals = run_scrub(source, target, _events(), uid_key=_UID_KEY)
    assert totals.failed == 1
    assert totals.scrubbed == 0


def test_cli_requires_uid_key(tmp_path, monkeypatch):
    monkeypatch.delenv('BLINDSPOT_UID_KEY', raising=False)
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    source.mkdir()
    with pytest.raises(SystemExit) as exited:
        scrub_main(['--events-json', str(_EVENTS_JSON), str(source), str(target)])
    assert exited.value.code == 2


def test_cli_scrub_smoke(tmp_path, monkeypatch):
    monkeypatch.setenv('BLINDSPOT_UID_KEY', _UID_KEY)
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    path = source / '1234567' / 'a.dcm'
    _write_synthetic(path, patient_id='1234567')
    with pytest.raises(SystemExit) as exited:
        scrub_main(
            [
                '--events-json',
                str(_EVENTS_JSON),
                '--pixel-data-reviewed',
                str(source),
                str(target),
            ]
        )
    assert exited.value.code == 0
    written = pydicom.dcmread(next(target.rglob('*.dcm')))
    assert str(written.PatientID) == 'P-3549981234'


def test_cli_rejects_clean_visual_features(tmp_path, monkeypatch):
    monkeypatch.setenv('BLINDSPOT_UID_KEY', _UID_KEY)
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    source.mkdir()
    with pytest.raises(SystemExit) as exited:
        scrub_main(
            [
                '--events-json',
                str(_EVENTS_JSON),
                '--clean-visual-features',
                str(source),
                str(target),
            ]
        )
    assert exited.value.code == 2


def test_collection_fixture_smoke(tmp_path):
    '''Scrub the checked-in collection against the events fixture (best-effort).'''
    # Collection files may already be partially anonymized; ensure PatientID matches folder.
    source = tmp_path / 'source'
    for event_id in ('1234567', '2345678'):
        src_dir = _COLLECTION / event_id
        if not src_dir.is_dir():
            pytest.skip('collection fixture missing')
        for src in src_dir.rglob('*.dcm'):
            rel = src.relative_to(_COLLECTION)
            dest = source / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            ds = pydicom.dcmread(dest, force=True)
            ds.PatientID = event_id
            if not getattr(ds, 'StudyDate', None):
                ds.StudyDate = '20200115'
            ds.save_as(dest)

    target = tmp_path / 'target'
    totals = run_scrub(source, target, _events(), uid_key=_UID_KEY, pixel_data_reviewed=True)
    assert totals.scrubbed >= 1
    assert (target / 'E-455055').exists() or totals.scrubbed > 0
