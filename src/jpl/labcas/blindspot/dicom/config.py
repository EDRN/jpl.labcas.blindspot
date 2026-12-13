# encoding: utf-8

'''Load and validate YAML redaction configuration.'''

from __future__ import annotations

import string
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal

import yaml
from pydicom.tag import Tag

from .tags import parse_tag

Action = Literal['remove', 'blank', 'replace', 'document', 'sequence_remove_or_blank']


@dataclass(frozen=True, slots=True)
class TagRule:
    tag: Tag
    tag_text: str
    keyword: str | None
    action: Action
    literal: str | None = None
    variable: str | None = None
    format: str | None = None
    literals: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RedactionConfig:
    rules: tuple[TagRule, ...]
    required_variables: frozenset[str]

    def validate_variables(self, provided: Mapping[str, str]) -> None:
        '''Raise ValueError when a required CLI variable is missing.'''
        missing = self.required_variables - frozenset(provided)
        if missing:
            names = ', '.join(sorted(missing))
            raise ValueError(f'Missing required --variable value(s): {names}')


def default_config_path() -> Path:
    '''Path to the bundled ingestion redaction YAML.'''
    return Path(str(files('jpl.labcas.blindspot.configs') / 'ingestion-redaction.yaml'))


def _fields_in_format(template: str) -> frozenset[str]:
    names: set[str] = set()
    for _, field_name, _, _ in string.Formatter().parse(template):
        if field_name is not None:
            names.add(field_name)
    return frozenset(names)


def _parse_rule(tag_text: str, raw: Any) -> TagRule:
    if not isinstance(raw, Mapping):
        raise ValueError(f'Rule for {tag_text!r} must be a mapping')
    action = raw.get('action')
    if action not in (
        'remove',
        'blank',
        'replace',
        'document',
        'sequence_remove_or_blank',
    ):
        raise ValueError(f'Unknown action {action!r} for tag {tag_text}')
    keyword = raw.get('keyword')
    if keyword is not None and not isinstance(keyword, str):
        raise ValueError(f'keyword for tag {tag_text!r} must be a string')
    tag = parse_tag(tag_text)
    literal = raw.get('literal')
    variable = raw.get('variable')
    fmt = raw.get('format')
    literals_raw = raw.get('literals')

    if action == 'replace':
        if literal is not None and variable is not None:
            raise ValueError(f'Tag {tag_text}: use either literal or variable, not both')
        if literal is None and variable is None:
            raise ValueError(f'Tag {tag_text}: replace requires literal or variable')
        if fmt is not None and literal is not None:
            raise ValueError(f'Tag {tag_text}: format is only allowed with variable')
        if literal is not None and not isinstance(literal, str):
            raise ValueError(f'Tag {tag_text}: literal must be a string')
        if variable is not None and not isinstance(variable, str):
            raise ValueError(f'Tag {tag_text}: variable must be a string')
        if fmt is not None and not isinstance(fmt, str):
            raise ValueError(f'Tag {tag_text}: format must be a string')
        return TagRule(
            tag=tag,
            tag_text=tag_text,
            keyword=keyword,
            action=action,
            literal=literal,
            variable=variable,
            format=fmt,
        )

    if action == 'document':
        if not isinstance(literals_raw, Sequence) or isinstance(literals_raw, str):
            raise ValueError(f'Tag {tag_text}: document requires literals list')
        literals = tuple(str(item) for item in literals_raw)
        return TagRule(
            tag=tag,
            tag_text=tag_text,
            keyword=keyword,
            action=action,
            literals=literals,
        )

    if literal is not None or variable is not None or fmt is not None:
        raise ValueError(f'Tag {tag_text}: literal, variable, and format apply only to replace')

    return TagRule(
        tag=tag,
        tag_text=tag_text,
        keyword=keyword,
        action=action,
    )


def _required_variables(rules: Sequence[TagRule]) -> frozenset[str]:
    names: set[str] = set()
    for rule in rules:
        if rule.action != 'replace':
            continue
        if rule.variable:
            names.add(rule.variable)
        if rule.format:
            names.update(_fields_in_format(rule.format))
    return frozenset(names)


def load_config(path: Path | None = None) -> RedactionConfig:
    '''Load redaction rules from `path`, or the bundled default when omitted.'''
    config_path = path if path is not None else default_config_path()
    text = config_path.read_text(encoding='utf-8')
    data = yaml.safe_load(text)
    if not isinstance(data, Mapping):
        raise ValueError('Redaction config must be a YAML mapping at the top level')
    rules: list[TagRule] = []
    for tag_text, raw in data.items():
        if not isinstance(tag_text, str):
            raise ValueError('Tag keys must be strings')
        rules.append(_parse_rule(tag_text, raw))
    required = _required_variables(rules)
    return RedactionConfig(rules=tuple(rules), required_variables=required)


def resolve_replace_value(rule: TagRule, variables: Mapping[str, str]) -> str:
    '''Resolve the replacement string for a replace rule.'''
    if rule.action != 'replace':
        raise ValueError('resolve_replace_value requires a replace rule')
    if rule.literal is not None:
        return rule.literal
    assert rule.variable is not None
    if rule.variable not in variables:
        raise ValueError(f'Missing variable {rule.variable!r}')
    if rule.format is None:
        return variables[rule.variable]
    unknown = _fields_in_format(rule.format) - frozenset(variables)
    if unknown:
        names = ', '.join(sorted(unknown))
        raise ValueError(f'Unknown names in format for tag {rule.tag_text}: {names}')
    return eval(f'f{rule.format!r}', {'__builtins__': {}}, dict(variables))  # noqa: S307