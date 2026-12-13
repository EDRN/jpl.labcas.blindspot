# encoding: utf-8

'''DICOM tag parsing and dataset element access.'''

import re

import pydicom
from pydicom.dataset import Dataset
from pydicom.tag import Tag

_TAG_PATTERN = re.compile(r'^\s*([0-9A-Fa-f]{4})\s*,\s*([0-9A-Fa-f]{4})\s*$')


def parse_tag(tag_text: str) -> Tag:
    '''Parse ``GGGG,EEEE`` into a :class:`pydicom.tag.Tag`.'''
    match = _TAG_PATTERN.fullmatch(tag_text)
    if not match:
        raise ValueError(f'Invalid DICOM tag {tag_text!r}; expected GGGG,EEEE')
    group, element = match.group(1), match.group(2)
    return Tag(int(group, 16), int(element, 16))


def element_name(rule_keyword: str | None, tag: Tag) -> str | None:
    '''Return the pydicom keyword for `tag`, or `rule_keyword` when the dictionary has no entry.'''
    keyword = pydicom.datadict.keyword_for_tag(tag)
    if keyword:
        return keyword
    return rule_keyword


def dataset_text(ds: Dataset, name: str) -> str:
    '''Return a header value as text, or an empty string when the header is missing.'''
    if name not in ds:
        return ''
    value = ds[name].value
    if value is None:
        return ''
    return str(value)