# encoding: utf-8

'''🦮 EDRN custom functions injected into deid during Interim scrubbing.

Function names match those referenced by the luwakx-generated recipe
(``func:generate_hmacuid``, ``func:generate_hmacdate_shift``, etc.).
'''

from __future__ import annotations

import csv
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from luwakx.dicom.dicom_processor import DicomProcessor

from jpl.labcas.blindspot.dmcc_api import ImageEvent
from jpl.labcas.blindspot.dicom.uids import UidMapper

_logger = logging.getLogger(__name__)

# Patterns that suggest identifying content in free-text descriptors.
_DATE_RE = re.compile(r'\b(?:\d{4}[-/]?\d{2}[-/]?\d{2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})\b')
_PHONE_RE = re.compile(r'\b(?:\+?1[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?)\d{3}[-.\s]?\d{4}\b')
_EMAIL_RE = re.compile(r'\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b', re.IGNORECASE)
_MRN_RE = re.compile(r'\b(?:MRN|medical\s*record)\s*[#:.]?\s*\w+\b', re.IGNORECASE)
_DIGIT_RUN_RE = re.compile(r'\d{6,}')


@dataclass
class DescriptorReview:
    '''Collect kept descriptor values for human sign-off.'''

    rows: list[dict[str, str]] = field(default_factory=list)

    def add(
        self,
        *,
        event_id: str,
        file_path: str,
        keyword: str,
        value: str,
    ) -> None:
        self.rows.append(
            {
                'event_id': event_id,
                'file': file_path,
                'keyword': keyword,
                'value': value,
            }
        )

    def write(self, path: str | Path) -> None:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open('w', newline='', encoding='utf-8') as handle:
            writer = csv.DictWriter(handle, fieldnames=['event_id', 'file', 'keyword', 'value'])
            writer.writeheader()
            writer.writerows(self.rows)
        _logger.info('Wrote descriptor review (%d rows) to %s', len(self.rows), out)


@dataclass
class EventContext:
    '''Per-event values and helpers shared by injected deid functions.'''

    event: ImageEvent
    date_shift_days: int
    uid_mapper: UidMapper
    review: DescriptorReview
    kept_private_creators: dict = field(default_factory=dict)
    warned_missing_reference_event: bool = False

    @property
    def patient_id(self) -> str:
        return f'P-{self.event.participant_external_id}'

    @property
    def patient_name(self) -> str:
        return f'P-{self.event.participant_external_id}^EDRN'

    @property
    def study_id(self) -> str:
        return f'E-{self.event.image_event_external_id}'

    def deid_vars(self) -> dict[str, str]:
        '''Values for deid ``var:`` lookups (section 2.2).'''
        return {
            'patient_id': self.patient_id,
            'patient_name': self.patient_name,
            'study_id': self.study_id,
            'clinical_trial_time_point_id': self.event.visit_type_text,
        }


def compute_date_shift_days(study_date: date, date_offset_days: int) -> int:
    '''Return days to add so StudyDate becomes 1960-01-01 + DateOffsetDays.'''
    new_study_date = date(1960, 1, 1) + timedelta(days=date_offset_days)
    return (new_study_date - study_date).days


def parse_study_date(value: Any) -> date | None:
    '''Parse a DICOM DA StudyDate value into a ``date``, or return None.'''
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    # DA is YYYYMMDD; tolerate YYYY-MM-DD.
    text = text.replace('-', '')[:8]
    try:
        return datetime.strptime(text, '%Y%m%d').date()
    except ValueError:
        return None


def compute_event_date_shift(
    study_dates: list[date | None],
    date_offset_days: str,
    *,
    event_id: str,
) -> int:
    '''Compute the per-event date shift, applying the section 2.3 exception policy.'''
    try:
        offset = int(str(date_offset_days).strip())
    except (TypeError, ValueError) as ex:
        raise ValueError(
            f'Event {event_id}: dateOffsetDays is missing or not an integer: {date_offset_days!r}'
        ) from ex

    present = [d for d in study_dates if d is not None]
    if not present:
        raise ValueError(f'Event {event_id}: StudyDate missing or unparseable on all files')

    if len(set(present)) > 1:
        earliest = min(present)
        _logger.warning(
            'Event %s: StudyDates differ within event; using earliest %s',
            event_id,
            earliest.isoformat(),
        )
        study_date = earliest
    else:
        study_date = present[0]

    return compute_date_shift_days(study_date, offset)


def descriptor_is_identifying(
    value: str,
    *,
    original_patient_id: str = '',
    original_patient_name: str = '',
    event_id: str = '',
    participant_id: str = '',
) -> bool:
    '''Return True when a descriptor value should be dropped under Clean Descriptors.'''
    if not value:
        return False
    tokens: list[str] = []
    for raw in (
        original_patient_id,
        event_id,
        participant_id,
        *re.split(r'[\^,\s]+', original_patient_name or ''),
    ):
        token = (raw or '').strip()
        if len(token) >= 2:
            tokens.append(token)
    lowered = value.lower()
    for token in tokens:
        if token.lower() in lowered:
            return True
    if _DATE_RE.search(value):
        return True
    if _PHONE_RE.search(value):
        return True
    if _EMAIL_RE.search(value):
        return True
    if _MRN_RE.search(value):
        return True
    if _DIGIT_RUN_RE.search(value):
        return True
    return False


class InterimFunctions:
    '''Bound deid callbacks for one scrub run (shared UidMapper and review log).'''

    def __init__(self, uid_mapper: UidMapper, review: DescriptorReview):
        self.uid_mapper = uid_mapper
        self.review = review
        self._context: EventContext | None = None
        # Original patient identifiers for the file currently being processed.
        self._original_patient_id = ''
        self._original_patient_name = ''
        self._current_file = ''

    def set_event_context(self, context: EventContext) -> None:
        self._context = context

    def set_file_originals(
        self,
        *,
        patient_id: str,
        patient_name: str,
        file_path: str,
    ) -> None:
        self._original_patient_id = patient_id or ''
        self._original_patient_name = patient_name or ''
        self._current_file = file_path

    def inject_into(self, item: dict) -> None:
        '''Attach all custom functions onto a deid identifiers item.'''
        item['generate_hmacuid'] = self.generate_hmacuid
        item['generate_hmacdate_shift'] = self.generate_hmacdate_shift
        item['generate_patient_id'] = self.generate_patient_id
        item['clean_descriptors_with_llm'] = self.clean_descriptors_with_llm
        item['is_tag_private'] = self.is_tag_private
        item['is_curve_or_overlay_tag'] = self.is_curve_or_overlay_tag
        item['check_patient_age'] = self.check_patient_age
        item['set_fixed_datetime'] = self.set_fixed_datetime
        item['sq_keep_original_with_review'] = self.sq_keep_original_with_review

    # --- deid callbacks -------------------------------------------------

    def generate_hmacuid(self, item, value, field, dicom):
        '''Replace a UID with a keyed 2.25 UID, preserving standard DICOM roots.'''
        field_vr = None
        if hasattr(field, 'element') and hasattr(field.element, 'VR'):
            field_vr = str(field.element.VR)
        if field_vr not in ('UI', 'LO', None):
            # Ported from luwakx: incompatible VR — remove when possible.
            try:
                del dicom[field.element.tag]
            except Exception:
                _logger.warning(
                    'UID replacement skipped for incompatible VR=%s tag %s',
                    field_vr,
                    getattr(field.element, 'tag', '?'),
                )
            return None

        original = str(getattr(field.element, 'value', '') or '')
        keyword = getattr(field.element, 'keyword', '') or ''
        event_id = self._context.event.image_event_identifier if self._context else ''
        return self.uid_mapper.map_uid(original, keyword=keyword, event_id=event_id)

    def generate_hmacdate_shift(self, item, value, field, dicom):
        '''Return the per-event EDRN day shift for JITTER (section 2.3).'''
        if self._context is None:
            return 0
        field_vr = str(field.element.VR) if hasattr(field, 'element') else None
        if field_vr not in ('DA', 'DT', None):
            # Non-date VR: leave alone (deid skips jitter when None is returned).
            return None
        return self._context.date_shift_days

    def generate_patient_id(self, item, value, field, dicom):
        '''Fallback if an unstripped generate_patient_id rule remains.'''
        if self._context is None:
            return 'P-UNKNOWN'
        keyword = getattr(field.element, 'keyword', '') or ''
        if keyword == 'PatientName':
            return self._context.patient_name
        return self._context.patient_id

    def clean_descriptors_with_llm(self, item, value, field, dicom):
        '''Rule-based Clean Descriptors: drop identifying text, else keep + review.'''
        original = getattr(field.element, 'value', None)
        if original is None:
            return ''
        text = str(original)
        keyword = getattr(field.element, 'keyword', '') or str(getattr(field.element, 'tag', ''))
        event = self._context.event if self._context else None
        if descriptor_is_identifying(
            text,
            original_patient_id=self._original_patient_id,
            original_patient_name=self._original_patient_name,
            event_id=event.image_event_identifier if event else '',
            participant_id=event.participant_id if event else '',
        ):
            try:
                del dicom[field.element.tag]
            except Exception:
                pass
            return ''
        self.review.add(
            event_id=event.image_event_identifier if event else '',
            file_path=self._current_file,
            keyword=keyword,
            value=text,
        )
        return original

    def is_tag_private(self, dicom, value, field, item):
        '''True when a private tag should be removed (Retain Safe Private).

        Ported from luwakx ``DicomProcessor.is_tag_private`` (Apache-2.0).
        '''
        if not field.element.is_private:
            return False
        elem_num = field.element.tag.element
        is_creator_block = (elem_num & 0xFF00) == 0x0000 and (elem_num & 0x00FF) >= 0x10
        creators = self._context.kept_private_creators if self._context else {}
        if is_creator_block:
            creator_value = field.element.value
            if isinstance(creator_value, bytes):
                creator_value = creator_value.decode('utf-8', errors='ignore').strip('\x00')
            creator_value = creator_value.strip() if creator_value else ''
            if creator_value and creator_value in creators:
                kept_coords = creators[creator_value]
                for elem in dicom.iterall():
                    if (
                        elem.tag.is_private
                        and elem.private_creator == creator_value
                        and (elem.tag.group, elem.tag.element & 0x00FF) in kept_coords
                    ):
                        return False
            return True
        return True

    def is_curve_or_overlay_tag(self, dicom, value, field, item):
        '''True for curve/overlay groups that the Basic Profile removes.

        Ported from luwakx ``DicomProcessor.is_curve_or_overlay_tag`` (Apache-2.0).
        '''
        group = field.element.tag.group
        if 0x5000 <= group <= 0x50FF and group % 2 == 0:
            return True
        if 0x6000 <= group <= 0x60FF and group % 2 == 0:
            return True
        return False

    def check_patient_age(self, dicom, value, field, item):
        '''Rewrite ages 90Y and older as 090Y (section 2.2).'''
        age_value = getattr(field.element, 'value', None)
        if not age_value:
            return ''
        age_str = str(age_value)
        if age_str.endswith('Y'):
            try:
                age_val = int(age_str[:-1])
            except ValueError:
                return age_str
            if age_val >= 90:
                return '090Y'
            return age_str
        return age_str

    def set_fixed_datetime(self, item, value, field, dicom):
        '''Fixed date/time for tags the profile replaces rather than shifts.'''
        vr = field.element.VR if hasattr(field, 'element') else None
        if vr == 'DA':
            return '19000101'
        if vr == 'DT':
            return '19000101000000.000000+0000'
        if vr == 'TM':
            return '000000.00'
        return getattr(field.element, 'value', '') if hasattr(field, 'element') else ''

    def sq_keep_original_with_review(self, item, value, field, dicom):
        '''Keep an SQ value and record it for manual review.'''
        original = getattr(field.element, 'value', None)
        keyword = getattr(field.element, 'keyword', '') or str(getattr(field.element, 'tag', ''))
        event_id = self._context.event.image_event_identifier if self._context else ''
        self.review.add(
            event_id=event_id,
            file_path=self._current_file,
            keyword=f'SQ:{keyword}',
            value=str(original),
        )
        return original


def build_kept_private_creators(recipe) -> dict:
    '''Reuse luwakx's static helper for private-creator retention.'''
    return DicomProcessor._build_kept_private_creators(recipe)  # noqa: SLF001
