# encoding: utf-8

'''Tests for DICOM redaction config and pipeline.'''

import shutil
import textwrap
from pathlib import Path

import pydicom
import pytest
from pydicom.data import get_testdata_file

from jpl.labcas.blindspot.cli.redaction import main as redact_main
from jpl.labcas.blindspot.dicom.apply import apply_rules
from jpl.labcas.blindspot.dicom.config import _parse_rule, load_config, resolve_replace_value
from jpl.labcas.blindspot.dicom.pipeline import run_pipeline
from jpl.labcas.blindspot.dicom.tags import parse_tag


def test_default_config_loads_section_1_1_tags():
    config = load_config()
    assert len(config.rules) == 34
    assert config.required_variables == frozenset({'patient_id'})


def test_parse_tag_accepts_comma_form():
    assert parse_tag('0010,0010').group == 0x0010 and parse_tag('0010,0010').element == 0x0010


def test_resolve_replace_literal():
    rule = _parse_rule('0010,0010', {'action': 'replace', 'literal': 'ANONYMOUS'})
    assert resolve_replace_value(rule, {}) == 'ANONYMOUS'


def test_resolve_replace_variable_only():
    rule = _parse_rule('0010,0020', {'action': 'replace', 'variable': 'patient_id'})
    assert resolve_replace_value(rule, {'patient_id': '2345678'}) == '2345678'


def test_resolve_replace_variable_with_format():
    rule = _parse_rule(
        '0020,0010',
        {'action': 'replace', 'variable': 'patient_id', 'format': 'E-{patient_id}'},
    )
    assert resolve_replace_value(rule, {'patient_id': '99'}) == 'E-99'


def test_replace_rule_rejects_literal_and_format():
    with pytest.raises(ValueError, match='format is only allowed with variable'):
        _parse_rule('0010,0020', {'action': 'replace', 'literal': 'x', 'format': '{x}'})


def test_validate_variables_missing():
    config = load_config()
    with pytest.raises(ValueError, match='patient_id'):
        config.validate_variables({})


def test_apply_rules_on_mr_small():
    config = load_config()
    path = get_testdata_file('MR_small.dcm')
    ds = pydicom.dcmread(path)
    original_name = str(ds.PatientName)
    assert apply_rules(ds, config, {'patient_id': '7654321'}) is True
    assert str(ds.PatientName) == 'ANONYMOUS'
    assert str(ds.PatientID) == '7654321'
    assert str(ds.ReferringPhysicianName) == ''
    assert original_name != 'ANONYMOUS'


def test_pipeline_dry_run_does_not_write_target(tmp_path):
    config = load_config()
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    source.mkdir()
    src = Path(get_testdata_file('MR_small.dcm'))
    copy = source / 'MR_small.dcm'
    shutil.copy2(src, copy)
    before = copy.read_bytes()
    totals = run_pipeline(
        source,
        target,
        config,
        {'patient_id': '1111111'},
        dry_run=True,
    )
    assert totals.redacted == 1
    assert copy.read_bytes() == before
    assert not (target / 'MR_small.dcm').exists()


def test_pipeline_writes_redacted_copy_and_leaves_source(tmp_path):
    config = load_config()
    source = tmp_path / 'source' / 'series'
    target = tmp_path / 'target'
    source.mkdir(parents=True)
    src = Path(get_testdata_file('MR_small.dcm'))
    original = source / 'MR_small.dcm'
    shutil.copy2(src, original)
    before = original.read_bytes()
    totals = run_pipeline(
        tmp_path / 'source',
        target,
        config,
        {'patient_id': '1111111'},
        dry_run=False,
    )
    assert totals.redacted == 1
    assert original.read_bytes() == before
    dest = target / 'series' / 'MR_small.dcm'
    assert dest.is_file()
    written = pydicom.dcmread(dest)
    assert str(written.PatientName) == 'ANONYMOUS'
    assert str(written.PatientID) == '1111111'


def test_cli_rejects_target_inside_source(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    with pytest.raises(SystemExit) as exited:
        redact_main([str(source), str(source / 'out'), '--variable', 'patient_id=1'])
    assert exited.value.code == 2


def test_mini_config_format_from_file(tmp_path):
    yaml_text = textwrap.dedent(
        '''
        '0010,0020':
            action: replace
            variable: patient_id
            format: 'PREFIX-{patient_id}'
        '''
    )
    path = tmp_path / 'rules.yaml'
    path.write_text(yaml_text, encoding='utf-8')
    config = load_config(path)
    rule = config.rules[0]
    assert resolve_replace_value(rule, {'patient_id': '42'}) == 'PREFIX-42'