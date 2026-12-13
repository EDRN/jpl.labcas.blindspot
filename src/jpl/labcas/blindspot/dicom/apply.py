# encoding: utf-8

'''Apply redaction rules to pydicom datasets.'''

from collections.abc import Mapping, Sequence

from pydicom.dataset import Dataset
from pydicom.sequence import Sequence

from .config import RedactionConfig, TagRule, resolve_replace_value
from .tags import dataset_text, element_name


def _assign(ds: Dataset, name: str, value: str) -> bool:
    '''Set a header to `value`, adding the tag when missing. Return True when it changed.'''
    if name in ds and dataset_text(ds, name) == value:
        return False
    setattr(ds, name, value)
    return True


def _method_values(ds: Dataset) -> tuple[str, ...]:
    name = 'DeidentificationMethod'
    if name not in ds:
        return ()
    value = ds[name].value
    if value is None or value == '':
        return ()
    if isinstance(value, (str, bytes)):
        return (str(value),)
    if isinstance(value, Sequence):
        return tuple(str(item) for item in value)
    return (str(value),)


def _apply_rule(ds: Dataset, rule: TagRule, variables: Mapping[str, str]) -> bool:
    name = element_name(rule.keyword, rule.tag)
    if name is None:
        return False

    if rule.action == 'remove':
        if name not in ds:
            return False
        del ds[name]
        return True

    if rule.action == 'blank':
        return _assign(ds, name, '')

    if rule.action == 'replace':
        new_value = resolve_replace_value(rule, variables)
        return _assign(ds, name, new_value)

    if rule.action == 'document':
        if _method_values(ds) == rule.literals:
            return False
        setattr(ds, name, list(rule.literals))
        return True

    if rule.action == 'sequence_remove_or_blank':
        if name in ds:
            try:
                del ds[name]
                return True
            except Exception:
                pass
        try:
            setattr(ds, name, Sequence([]))
            return True
        except Exception:
            return _assign(ds, name, '')

    return False


def apply_rules(ds: Dataset, config: RedactionConfig, variables: Mapping[str, str]) -> bool:
    '''Apply all rules in `config`. Return True when the dataset was modified.'''
    changed = False
    for rule in config.rules:
        if _apply_rule(ds, rule, variables):
            changed = True
    return changed