# encoding: utf-8

'''Tests for DMCC image event records.'''

import json
from dataclasses import FrozenInstanceError
from importlib.resources import files
from pathlib import Path

import pytest

from jpl.labcas.blindspot.const import DMCC_IMAGE_EVENTS
from jpl.labcas.blindspot.dmcc_api import (
    ImageEvent,
    events_by_identifier,
    get_image_events,
    load_image_events,
)

# JSON keys ImageEvent.from_record requires. A payload change belongs in that method.
_RECORD_KEYS = (
    'blindedId',
    'dateOffsetDays',
    'imageEventExternalID',
    'imageEventIdentifier',
    'imageTypeText',
    'participantExternalID',
    'participantId',
    'protocolId',
    'sharedBlindedEventId',
    'sharedBlindedId',
    'siteId',
    'visitTypeText',
)

# Expected values transcribed from tests/api-test-data.json, in file order.
_EXPECTED = (
    ImageEvent(
        blinded_id='3541234567',
        date_offset_days='-48',
        image_event_external_id='455055',
        image_event_identifier='1234567',
        image_type_text='CT scan',
        participant_external_id='3549981234',
        participant_id='18435400440',
        protocol_id='354',
        shared_blinded_event_id='',
        shared_blinded_id='',
        site_id='84',
        visit_type_text='1 - Baseline',
    ),
    ImageEvent(
        blinded_id='3542345678',
        date_offset_days='-30',
        image_event_external_id='7654321',
        image_event_identifier='2345678',
        image_type_text='CT scan',
        participant_external_id='3542222222',
        participant_id='28435400222',
        protocol_id='354',
        shared_blinded_event_id='',
        shared_blinded_id='',
        site_id='84',
        visit_type_text='12 - 12 months',
    ),
    ImageEvent(
        blinded_id='3549876543',
        date_offset_days='-28',
        image_event_external_id='3210987',
        image_event_identifier='6543210',
        image_type_text='CT scan',
        participant_external_id='3544444444',
        participant_id='38435400444',
        protocol_id='354',
        shared_blinded_event_id='',
        shared_blinded_id='',
        site_id='84',
        visit_type_text='6 - 6 months',
    ),
    ImageEvent(
        blinded_id='3545678901',
        date_offset_days='-13',
        image_event_external_id='5810161',
        image_event_identifier='4567890',
        image_type_text='PET scan',
        participant_external_id='3545555555',
        participant_id='48435400555',
        protocol_id='354',
        shared_blinded_event_id='',
        shared_blinded_id='',
        site_id='84',
        visit_type_text='1 - Baseline',
    ),
)


def _load_payload() -> dict:
    source = files(__package__).joinpath('api-test-data.json')
    return json.loads(source.read_text(encoding='utf-8'))


def _load_records() -> list[dict]:
    return _load_payload()['imagingEventRecords']


def test_sample_records_parse_to_image_events():
    records = _load_records()
    assert [ImageEvent.from_record(record) for record in records] == list(_EXPECTED)


def test_sample_records_keep_api_string_values():
    event = ImageEvent.from_record(_load_records()[0])
    assert event.date_offset_days == '-48'
    assert event.protocol_id == '354'
    assert event.site_id == '84'
    assert event.shared_blinded_event_id == ''
    assert event.shared_blinded_id == ''
    assert event.reference_event_text == ''


def test_from_record_ignores_unknown_keys():
    record = dict(_load_records()[0])
    record['futureField'] = 'not part of the current schema'
    assert ImageEvent.from_record(record) == _EXPECTED[0]


def test_from_record_optional_reference_event_text():
    record = dict(_load_records()[0])
    record['referenceEventText'] = 'BASELINE'
    event = ImageEvent.from_record(record)
    assert event.reference_event_text == 'BASELINE'


@pytest.mark.parametrize('missing_key', _RECORD_KEYS)
def test_from_record_requires_known_keys(missing_key):
    record = dict(_load_records()[0])
    del record[missing_key]
    with pytest.raises(KeyError) as exc_info:
        ImageEvent.from_record(record)
    assert exc_info.value.args[0] == missing_key


def test_image_events_are_frozen():
    event = ImageEvent.from_record(_load_records()[0])
    with pytest.raises(FrozenInstanceError):
        event.visit_type_text = 'changed'


def test_get_image_events_returns_sample_image_events(monkeypatch):
    payload = _load_payload()
    captured = {}

    class _Response:
        def raise_for_status(self):
            return None

        def json(self):
            return payload

    def _get(url, headers=None, params=None):
        captured['url'] = url
        captured['headers'] = headers
        captured['params'] = params
        return _Response()

    monkeypatch.setattr('jpl.labcas.blindspot.dmcc_api.requests.get', _get)
    events = get_image_events(354, 'test-token')

    assert captured == {
        'url': DMCC_IMAGE_EVENTS,
        'headers': {'Authorization': 'Bearer test-token'},
        'params': {'protocolId': 354},
    }
    assert events == list(_EXPECTED)
    assert all(isinstance(event, ImageEvent) for event in events)


def test_load_image_events_from_fixture():
    path = Path(__file__).parent / 'api-test-data.json'
    events = load_image_events(path)
    assert events == list(_EXPECTED)
    by_id = events_by_identifier(events)
    assert by_id['1234567'].image_event_external_id == '455055'
    assert by_id['2345678'].participant_external_id == '3542222222'
