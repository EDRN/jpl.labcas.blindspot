# encoding: utf-8

'''Tests for Blinded Analysis DICOM processing (EDRN section 3).'''

from __future__ import annotations

import hashlib
from pathlib import Path

import pydicom
import pytest
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence
from pydicom.uid import (
    CTImageStorage,
    ExplicitVRLittleEndian,
    PositronEmissionTomographyImageStorage,
)

from jpl.labcas.blindspot.cli.blinding import main as blind_main
from jpl.labcas.blindspot.const import BLINDED_DATE, LTP2_PROTOCOL
from jpl.labcas.blindspot.dicom.blind import (
    descriptor_leaks_blinding,
    fix_dates,
    flat_name,
    is_baseline,
    run_blind,
)
from jpl.labcas.blindspot.dicom.common import is_pet_image
from jpl.labcas.blindspot.dicom.scrub import run_scrub
from jpl.labcas.blindspot.dicom.uids import UidMapper
from jpl.labcas.blindspot.dmcc_api import (
    ImageEvent,
    events_by_external_id,
    load_image_events,
)
from .test_dicom_scrub import _write_synthetic

_EVENTS_JSON = Path(__file__).parent / 'api-test-data.json'
_INTERIM_UID_KEY = 'test-interim-uid-key'
_BLIND_UID_KEY = 'test-blind-uid-key'


def _events() -> list[ImageEvent]:
    return load_image_events(_EVENTS_JSON)


def _build_interim(
    tmp_path: Path,
    *,
    include_followup: bool = True,
    baseline_series_desc: str = 'Axial soft tissue',
    baseline_study_desc: str = 'Chest CT Baseline visit',
    followup_series_desc: str = 'Follow-up 12 months axial',
    include_pet: bool = False,
) -> tuple[Path, list[ImageEvent]]:
    '''Run run_scrub on synthetic DICOM to produce a realistic Interim SOURCE folder.

    With ``include_pet``, the baseline event also gets two PET files: one marked by
    Modality ``PT`` and one with no Modality, identifiable only by SOPClassUID.
    '''
    events = _events()
    ingestion = tmp_path / 'ingestion'
    interim = tmp_path / 'interim'

    # Event 1234567 -> E-455055 (1 - Baseline, participantExternalID=3549981234, offset=-48)
    _write_synthetic(
        ingestion / '1234567' / 'deep' / 'sub' / 'slice1.dcm',
        patient_id='1234567',
        study_date='20200115',
        study_time='101112',
        study_description=baseline_study_desc,
        series_description=baseline_series_desc,
        with_nested_dt=True,
    )
    _write_synthetic(
        ingestion / '1234567' / 'other_series' / 'slice2.dcm',
        patient_id='1234567',
        study_date='20200115',
        study_time='101500',
        study_description='Chest CT Axial',
        series_description='Axial lung window',
        with_nested_dt=True,
    )

    if include_pet:
        _write_synthetic(
            ingestion / '1234567' / 'pet_series' / 'pet1.dcm',
            patient_id='1234567',
            study_date='20200115',
            study_time='102000',
            series_description='PET AC',
            modality='PT',
            sop_class_uid=PositronEmissionTomographyImageStorage,
        )
        _write_synthetic(
            ingestion / '1234567' / 'pet_series' / 'pet2.dcm',
            patient_id='1234567',
            study_date='20200115',
            study_time='102100',
            series_description='PET NAC',
            modality=None,
            sop_class_uid=PositronEmissionTomographyImageStorage,
        )

    if include_followup:
        # Event 2345678 -> E-7654321 (12 - 12 months, participantExternalID=3542222222, offset=-30)
        _write_synthetic(
            ingestion / '2345678' / 'series1' / 'fu1.dcm',
            patient_id='2345678',
            study_date='20210115',
            study_time='142233',
            study_description='Chest CT Axial',
            series_description=followup_series_desc,
            with_nested_dt=True,
        )

    totals = run_scrub(
        ingestion,
        interim,
        events,
        uid_key=_INTERIM_UID_KEY,
        pixel_data_reviewed=True,
        review_file=tmp_path / 'scrub-review.csv',
    )
    assert totals.failed == 0
    assert totals.scrubbed == 2 + (1 if include_followup else 0) + (2 if include_pet else 0)
    return interim, events


def test_is_baseline():
    assert is_baseline('1 - Baseline')
    assert is_baseline('Baseline')
    assert is_baseline('BASELINE')
    assert is_baseline('01 - baseline ')
    assert not is_baseline('12 - 12 months')
    assert not is_baseline('6 - 6 months')
    assert not is_baseline('')


def test_events_by_external_id():
    by_ext = events_by_external_id(_events())
    assert by_ext['455055'].image_event_identifier == '1234567'
    assert by_ext['7654321'].visit_type_text == '12 - 12 months'


def test_descriptor_leaks_blinding():
    event = _events()[0]  # visit='1 - Baseline', participantExternalID='3549981234', site='84'
    assert descriptor_leaks_blinding('Chest CT Baseline', event)
    assert descriptor_leaks_blinding('12 months follow-up', event)
    assert descriptor_leaks_blinding('6 wk check', event)
    assert descriptor_leaks_blinding('Participant P-3549981234 scan', event)
    assert descriptor_leaks_blinding('Site 84 protocol', event)
    assert not descriptor_leaks_blinding('Axial soft tissue 1.25mm', event)
    assert not descriptor_leaks_blinding('Chest CT 84mAs', event)


def test_run_blind_default_protocol_section_3(tmp_path):
    interim, events = _build_interim(tmp_path, include_followup=True)
    target = tmp_path / 'blinded'
    review = tmp_path / 'blind-review.csv'
    uid_map = tmp_path / 'blind-uids.csv'

    # Inject a referenced SOP UID between the two files in E-455055 so we can verify
    # referential integrity across files after UID regeneration.
    interim_baseline_files = sorted((interim / 'E-455055').rglob('*.dcm'))
    assert len(interim_baseline_files) == 2
    ds0 = pydicom.dcmread(interim_baseline_files[0])
    ds1 = pydicom.dcmread(interim_baseline_files[1])
    interim_sop0 = str(ds0.SOPInstanceUID)
    interim_study0 = str(ds0.StudyInstanceUID)
    ref = Dataset()
    ref.ReferencedSOPClassUID = CTImageStorage
    ref.ReferencedSOPInstanceUID = interim_sop0
    ds1.ReferencedImageSequence = Sequence([ref])
    ds1.save_as(interim_baseline_files[1], enforce_file_format=True)

    before_bytes = interim_baseline_files[0].read_bytes()

    totals = run_blind(
        interim,
        target,
        events,
        protocol=430,
        blind_uid_key=_BLIND_UID_KEY,
        review_file=review,
        uid_map_file=uid_map,
    )
    assert totals.blinded == 3
    assert totals.failed == 0
    assert totals.skipped == 0
    # SOURCE untouched
    assert interim_baseline_files[0].read_bytes() == before_bytes

    # Both events present under protocol 430, completely flattened: TARGET/E-<id>/<hash>.dcm
    baseline_outs = sorted((target / 'E-455055').iterdir())
    followup_outs = sorted((target / 'E-7654321').iterdir())
    assert len(baseline_outs) == 2
    assert len(followup_outs) == 1
    for out in [*baseline_outs, *followup_outs]:
        assert out.is_file()
        assert out.suffix == '.dcm'
        assert len(out.stem) == 32

    # Check section 3.1, 3.2, 3.3, 3.4 on blinded files
    mapper = UidMapper(_BLIND_UID_KEY)
    expected_sop0 = mapper.map_uid(interim_sop0)
    expected_study0 = mapper.map_uid(interim_study0)

    loaded = [pydicom.dcmread(p) for p in baseline_outs]
    for path, ds in zip(baseline_outs, loaded):
        assert str(ds.PatientName) == 'E-455055^EDRN'
        assert str(ds.PatientID) == 'E-455055'
        assert str(ds.StudyID) == 'E-455055'
        # Non-LTP2 blanks ClinicalTrialTimePointID
        assert str(ds.ClinicalTrialTimePointID) == ''
        assert float(ds.LongitudinalTemporalOffsetFromEvent) == 0.0
        assert str(ds.LongitudinalTemporalEventType) == 'BASELINE'
        assert ds.PatientIdentityRemoved == 'YES'
        assert ds.LongitudinalTemporalInformationModified == 'MODIFIED'

        # DeidentificationMethod preserves Interim entries and appends blinding entries
        methods = [str(m) for m in ds.DeidentificationMethod]
        assert any('PS3.15' in m for m in methods)
        assert 'EDRN 3.1 blinded identifiers' in methods
        assert f'EDRN 3.2 dates fixed to {BLINDED_DATE}' in methods
        assert 'EDRN 3.3 keyed 2.25 UID regeneration' in methods
        assert 'EDRN 3.5.1 LTP2' not in methods
        assert all(len(m) <= 64 for m in methods)

        # Dates fixed to 19600101; times preserved; blank PatientBirthDate stays blank
        assert ds.StudyDate == BLINDED_DATE
        assert ds.SeriesDate == BLINDED_DATE
        assert ds.AcquisitionDate == BLINDED_DATE
        assert ds.ContentDate == BLINDED_DATE
        assert str(getattr(ds, 'PatientBirthDate', '')) == ''
        assert str(ds.StudyTime) in ('101112', '101500')

        # Nested DT date component fixed, time preserved
        dt = str(ds.RadiopharmaceuticalInformationSequence[0].RadiopharmaceuticalStartDateTime)
        assert dt.startswith(BLINDED_DATE)
        assert ('101112' in dt) or ('101500' in dt)

        # UIDs regenerated and standard UIDs kept
        assert str(ds.SOPInstanceUID).startswith('2.25.')
        assert str(ds.SOPInstanceUID) != interim_sop0
        assert ds.SOPClassUID == CTImageStorage
        assert ds.file_meta.MediaStorageSOPInstanceUID == ds.SOPInstanceUID
        assert ds.file_meta.TransferSyntaxUID == ExplicitVRLittleEndian

        # Filename matches sha256(final SOPInstanceUID)[:32].dcm
        expected_hash = hashlib.sha256(str(ds.SOPInstanceUID).encode('utf-8')).hexdigest()[:32]
        assert path.name == f'{expected_hash}.dcm'

    # Referential integrity preserved on nested ReferencedSOPInstanceUID
    ref_ds = [ds for ds in loaded if 'ReferencedImageSequence' in ds]
    assert len(ref_ds) == 1
    assert str(ref_ds[0].ReferencedImageSequence[0].ReferencedSOPInstanceUID) == expected_sop0
    assert ref_ds[0].ReferencedImageSequence[0].ReferencedSOPClassUID == CTImageStorage
    assert any(str(ds.StudyInstanceUID) == expected_study0 for ds in loaded)

    # Descriptor containing "Baseline" was removed; clean descriptors kept & reviewed
    assert all('StudyDescription' not in ds or 'Baseline' not in str(ds.StudyDescription) for ds in loaded)
    fu_ds = pydicom.dcmread(followup_outs[0])
    assert 'SeriesDescription' not in fu_ds  # "Follow-up 12 months axial" removed

    assert review.exists()
    review_text = review.read_text(encoding='utf-8')
    assert 'Axial soft tissue' in review_text
    assert uid_map.exists()
    assert expected_sop0 in uid_map.read_text(encoding='utf-8')


def test_run_blind_ltp2_protocol_354(tmp_path):
    interim, events = _build_interim(tmp_path, include_followup=True)
    target = tmp_path / 'blinded'

    totals = run_blind(
        interim,
        target,
        events,
        protocol=LTP2_PROTOCOL,
        blind_uid_key=_BLIND_UID_KEY,
    )
    # 2 baseline files blinded; 1 follow-up file skipped (not failed)
    assert totals.blinded == 2
    assert totals.skipped == 1
    assert totals.failed == 0

    assert (target / 'E-455055').is_dir()
    assert not (target / 'E-7654321').exists()

    for out in (target / 'E-455055').iterdir():
        ds = pydicom.dcmread(out)
        assert str(ds.ClinicalTrialTimePointID) == 'BASELINE'
        methods = [str(m) for m in ds.DeidentificationMethod]
        assert 'EDRN 3.5.1 LTP2' in methods


def _pet_count(folder: Path) -> int:
    return sum(
        is_pet_image(pydicom.dcmread(p, stop_before_pixels=True)) for p in folder.rglob('*.dcm')
    )


def test_run_blind_protocol_354_skips_pet(tmp_path):
    interim, events = _build_interim(tmp_path, include_followup=False, include_pet=True)
    # The Interim collection really does hold both PET files (scrub ran without a protocol).
    assert _pet_count(interim) == 2
    target = tmp_path / 'blinded'

    totals = run_blind(
        interim,
        target,
        events,
        protocol=LTP2_PROTOCOL,
        blind_uid_key=_BLIND_UID_KEY,
    )
    assert totals.blinded == 2
    assert totals.skipped == 2
    assert totals.failed == 0

    outs = list(target.rglob('*.dcm'))
    assert len(outs) == 2
    assert _pet_count(target) == 0
    assert all(pydicom.dcmread(p).Modality == 'CT' for p in outs)


def test_run_blind_protocol_354_dry_run_skips_pet(tmp_path):
    interim, events = _build_interim(tmp_path, include_followup=False, include_pet=True)
    target = tmp_path / 'blinded'

    totals = run_blind(
        interim,
        target,
        events,
        protocol=LTP2_PROTOCOL,
        blind_uid_key=_BLIND_UID_KEY,
        dry_run=True,
    )
    assert totals.blinded == 2
    assert totals.skipped == 2
    assert not target.exists()


def test_run_blind_other_protocol_keeps_pet(tmp_path):
    interim, events = _build_interim(tmp_path, include_followup=False, include_pet=True)
    target = tmp_path / 'blinded'

    totals = run_blind(
        interim,
        target,
        events,
        protocol=430,
        blind_uid_key=_BLIND_UID_KEY,
    )
    assert totals.blinded == 4
    assert totals.skipped == 0
    assert totals.failed == 0
    assert len(list(target.rglob('*.dcm'))) == 4
    assert _pet_count(target) == 2


@pytest.mark.parametrize(('protocol', 'expected_files', 'expected_pet'), [('354', 2, 0), ('430', 4, 2)])
def test_cli_blind_protocol_pet_handling(
    tmp_path, monkeypatch, protocol, expected_files, expected_pet
):
    interim, _ = _build_interim(tmp_path, include_followup=False, include_pet=True)
    monkeypatch.delenv('BLINDSPOT_UID_KEY', raising=False)
    monkeypatch.setenv('BLINDSPOT_BLIND_UID_KEY', _BLIND_UID_KEY)
    target = tmp_path / 'blinded'
    with pytest.raises(SystemExit) as exited:
        blind_main(
            ['--protocol', protocol, '--events-json', str(_EVENTS_JSON), str(interim), str(target)]
        )
    assert exited.value.code == 0
    assert len(list(target.rglob('*.dcm'))) == expected_files
    assert _pet_count(target) == expected_pet


def test_run_blind_retain_interim_uids(tmp_path):
    interim, events = _build_interim(tmp_path, include_followup=False)
    target = tmp_path / 'blinded'

    interim_sops = {
        str(pydicom.dcmread(p).SOPInstanceUID) for p in (interim / 'E-455055').rglob('*.dcm')
    }
    totals = run_blind(
        interim,
        target,
        events,
        protocol=430,
        blind_uid_key=None,
    )
    assert totals.blinded == 2
    blinded_sops = {
        str(pydicom.dcmread(p).SOPInstanceUID) for p in (target / 'E-455055').iterdir()
    }
    assert blinded_sops == interim_sops
    sample = pydicom.dcmread(next((target / 'E-455055').iterdir()))
    assert 'EDRN 3.3 Interim UIDs retained' in [str(m) for m in sample.DeidentificationMethod]


def test_run_blind_rejects_same_key_as_interim(tmp_path, monkeypatch):
    interim, events = _build_interim(tmp_path, include_followup=False)
    target = tmp_path / 'blinded'
    monkeypatch.setenv('BLINDSPOT_UID_KEY', _INTERIM_UID_KEY)

    with pytest.raises(ValueError, match='must differ'):
        run_blind(
            interim,
            target,
            events,
            protocol=430,
            blind_uid_key=_INTERIM_UID_KEY,
        )


def test_fix_dates_preserves_timezone_and_flags_multiday(tmp_path):
    interim, events = _build_interim(tmp_path, include_followup=False)
    files = sorted((interim / 'E-455055').rglob('*.dcm'))
    # Make second file cross midnight to the next day with a UTC offset on DT.
    ds = pydicom.dcmread(files[1])
    ds.AcquisitionDate = '19591115'
    ds.RadiopharmaceuticalInformationSequence[0].RadiopharmaceuticalStartDateTime = (
        '19591115000512.250000-0500'
    )
    ds.save_as(files[1], enforce_file_format=True)

    target = tmp_path / 'blinded'
    review = tmp_path / 'review.csv'
    totals = run_blind(
        interim,
        target,
        events,
        protocol=430,
        blind_uid_key=_BLIND_UID_KEY,
        review_file=review,
    )
    assert totals.blinded == 2
    assert 'MULTI_DAY_DATES' in review.read_text(encoding='utf-8')

    dts = [
        str(pydicom.dcmread(p).RadiopharmaceuticalInformationSequence[0].RadiopharmaceuticalStartDateTime)
        for p in (target / 'E-455055').iterdir()
    ]
    assert '19600101000512.250000-0500' in dts


def test_fix_dates_unit_empty_and_tm():
    ds = Dataset()
    ds.StudyDate = '19591114'
    ds.PatientBirthDate = ''
    ds.StudyTime = '235959'
    observed = fix_dates(ds)
    assert observed == {'19591114'}
    assert ds.StudyDate == BLINDED_DATE
    assert ds.PatientBirthDate == ''
    assert ds.StudyTime == '235959'


def test_flat_name_missing_sop_fails():
    ds = Dataset()
    with pytest.raises(ValueError, match='SOPInstanceUID'):
        flat_name(ds)


def test_run_blind_collision_does_not_overwrite(tmp_path):
    interim, events = _build_interim(tmp_path, include_followup=False)
    files = sorted((interim / 'E-455055').rglob('*.dcm'))
    # Force duplicate SOPInstanceUID across two files in the same event.
    ds0 = pydicom.dcmread(files[0])
    ds1 = pydicom.dcmread(files[1])
    ds1.SOPInstanceUID = ds0.SOPInstanceUID
    ds1.file_meta.MediaStorageSOPInstanceUID = ds0.SOPInstanceUID
    ds1.save_as(files[1], enforce_file_format=True)

    target = tmp_path / 'blinded'
    totals = run_blind(
        interim,
        target,
        events,
        protocol=430,
        blind_uid_key=_BLIND_UID_KEY,
    )
    assert totals.blinded == 1
    assert totals.failed == 1
    assert len(list((target / 'E-455055').iterdir())) == 1


def test_run_blind_skips_unknown_folder_and_mismatched_ids(tmp_path):
    interim, events = _build_interim(tmp_path, include_followup=False)
    files = sorted((interim / 'E-455055').rglob('*.dcm'))
    # Copy one file into an unknown event folder
    unknown = interim / 'E-9999999' / 'u.dcm'
    unknown.parent.mkdir(parents=True)
    unknown.write_bytes(files[0].read_bytes())
    # Corrupt PatientID on one of the two real files so it disagrees with the event participant
    ds = pydicom.dcmread(files[1])
    ds.PatientID = 'P-WRONG'
    ds.save_as(files[1], enforce_file_format=True)

    target = tmp_path / 'blinded'
    totals = run_blind(
        interim,
        target,
        events,
        protocol=430,
        blind_uid_key=_BLIND_UID_KEY,
    )
    assert totals.blinded == 1
    assert totals.skipped == 2
    assert totals.failed == 0


def test_run_blind_dry_run(tmp_path):
    interim, events = _build_interim(tmp_path, include_followup=False)
    target = tmp_path / 'blinded'
    review = tmp_path / 'review.csv'
    uid_map = tmp_path / 'uids.csv'

    totals = run_blind(
        interim,
        target,
        events,
        protocol=430,
        blind_uid_key=_BLIND_UID_KEY,
        dry_run=True,
        review_file=review,
        uid_map_file=uid_map,
    )
    assert totals.blinded == 2
    assert not target.exists()
    assert not review.exists()
    assert not uid_map.exists()


def test_cli_requires_protocol(tmp_path, monkeypatch):
    monkeypatch.setenv('BLINDSPOT_BLIND_UID_KEY', _BLIND_UID_KEY)
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    source.mkdir()
    with pytest.raises(SystemExit) as exited:
        blind_main(['--events-json', str(_EVENTS_JSON), str(source), str(target)])
    assert exited.value.code == 2


def test_cli_requires_blind_uid_key_unless_retain(tmp_path, monkeypatch):
    monkeypatch.delenv('BLINDSPOT_BLIND_UID_KEY', raising=False)
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    source.mkdir()
    with pytest.raises(SystemExit) as exited:
        blind_main(
            ['--protocol', '430', '--events-json', str(_EVENTS_JSON), str(source), str(target)]
        )
    assert exited.value.code == 2


def test_cli_rejects_same_uid_key_as_interim(tmp_path, monkeypatch):
    monkeypatch.setenv('BLINDSPOT_UID_KEY', 'shared-secret')
    monkeypatch.setenv('BLINDSPOT_BLIND_UID_KEY', 'shared-secret')
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    source.mkdir()
    with pytest.raises(SystemExit) as exited:
        blind_main(
            ['--protocol', '430', '--events-json', str(_EVENTS_JSON), str(source), str(target)]
        )
    assert exited.value.code == 2


def test_cli_blind_smoke_ltp2_and_retain_uids(tmp_path, monkeypatch):
    interim, _ = _build_interim(tmp_path, include_followup=True)
    monkeypatch.delenv('BLINDSPOT_UID_KEY', raising=False)
    monkeypatch.setenv('BLINDSPOT_BLIND_UID_KEY', _BLIND_UID_KEY)

    target_ltp2 = tmp_path / 'blinded_ltp2'
    with pytest.raises(SystemExit) as exited:
        blind_main(
            [
                '--protocol',
                '354',
                '--events-json',
                str(_EVENTS_JSON),
                str(interim),
                str(target_ltp2),
            ]
        )
    assert exited.value.code == 0
    assert (target_ltp2 / 'E-455055').is_dir()
    assert not (target_ltp2 / 'E-7654321').exists()

    # --retain-interim-uids works even without BLINDSPOT_BLIND_UID_KEY
    monkeypatch.delenv('BLINDSPOT_BLIND_UID_KEY', raising=False)
    target_retain = tmp_path / 'blinded_retain'
    with pytest.raises(SystemExit) as exited:
        blind_main(
            [
                '--protocol',
                '430',
                '--retain-interim-uids',
                '--events-json',
                str(_EVENTS_JSON),
                str(interim),
                str(target_retain),
            ]
        )
    assert exited.value.code == 0
    assert (target_retain / 'E-455055').is_dir()
    assert (target_retain / 'E-7654321').is_dir()
