# encoding: utf-8

'''🦮 JPL LabCAS BlindSpot: DMCC API.'''

from __future__ import annotations

from dataclasses import dataclass

from .const import DMCC_TOKEN_API, DMCC_IMAGE_EVENTS
import requests


def dmcc_authenticate(client_id: str, client_secret: str) -> str:
    '''Authenticate to the DMCC's token API with a given client ID and secret, returning a
    bearer token.
    '''
    data = {
        'grant_type': 'client_credentials',
        'client_id': client_id,
        'client_secret': client_secret
    }
    headers = {'Content-type': 'application/x-www-form-urlencoded'}
    response = requests.post(DMCC_TOKEN_API, data=data, headers=headers)
    response.raise_for_status()
    return response.json().get('access_token')


@dataclass(frozen=True)
class ImageEvent:
    '''One imaging event record from the DMCC image event API.

    Attributes are the stable view of a record. ``from_record`` is the only
    place that reads DMCC JSON keys, so a payload change stays confined there.
    Values are kept as the API sends them, including numeric-looking strings.
    '''

    blinded_id: str
    date_offset_days: str
    image_event_external_id: str
    image_event_identifier: str
    image_type_text: str
    participant_external_id: str
    participant_id: str
    protocol_id: str
    shared_blinded_event_id: str
    shared_blinded_id: str
    site_id: str
    visit_type_text: str

    @classmethod
    def from_record(cls, record: dict) -> ImageEvent:
        '''Build an image event from one raw ``imagingEventRecords`` object.'''

        # Here is where we'll need to adjust dict keys as the DMCC changes their API:
        return cls(
            blinded_id=record['blindedId'],
            date_offset_days=record['dateOffsetDays'],
            image_event_external_id=record['imageEventExternalID'],
            image_event_identifier=record['imageEventIdentifier'],
            image_type_text=record['imageTypeText'],
            participant_external_id=record['participantExternalID'],
            participant_id=record['participantId'],
            protocol_id=record['protocolId'],
            shared_blinded_event_id=record['sharedBlindedEventId'],
            shared_blinded_id=record['sharedBlindedId'],
            site_id=record['siteId'],
            visit_type_text=record['visitTypeText'],
        )


def get_image_events(protocol_id: int, token: str) -> list[ImageEvent]:
    '''Retrieve all image events from the DMCC's image event API as ImageEvent values.'''
    headers = {'Authorization': f'Bearer {token}'}
    params = {'protocolId': protocol_id}
    response = requests.get(DMCC_IMAGE_EVENTS, headers=headers, params=params)
    return [ImageEvent.from_record(record) for record in response.json()['imagingEventRecords']]
