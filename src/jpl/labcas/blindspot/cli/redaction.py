# encoding: utf-8

'''Console script: YAML-driven DICOM header redaction.'''

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from jpl.labcas.blindspot import __version__
from jpl.labcas.blindspot.dicom.config import default_config_path, load_config
from jpl.labcas.blindspot.dicom.pipeline import run_pipeline

_logger = logging.getLogger(__name__)

_DESCRIPTION = (
    'Read DICOM files from SOURCE, apply YAML-configured header redaction, and write them to TARGET. '
    'SOURCE is never modified.'
)


def _parse_variable(text: str) -> tuple[str, str]:
    if '=' not in text:
        raise argparse.ArgumentTypeError(f'Expected NAME=VALUE, got {text!r}')
    name, value = text.split('=', 1)
    name = name.strip()
    if not name:
        raise argparse.ArgumentTypeError(f'Variable name must not be empty in {text!r}')
    return name, value


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=_DESCRIPTION)
    parser.add_argument('--version', action='version', version=__version__)
    parser.add_argument(
        '--config',
        type=Path,
        default=None,
        help=f'Redaction YAML (default: built-in ingestion redaction config)',
    )
    parser.add_argument(
        '--variable',
        action='append',
        default=[],
        metavar='NAME=VALUE',
        type=_parse_variable,
        help='Substitution value for replace rules (repeatable)',
    )
    parser.add_argument(
        '-n',
        '--dry-run',
        action='store_true',
        help="Dry run; don't write files, only log changes",
    )
    parser.add_argument(
        '--loglevel',
        default='INFO',
        choices=['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'],
        help='Logging level (default: INFO)',
    )
    parser.add_argument('source', type=Path, help='Folder to scan for DICOM files')
    parser.add_argument('target', type=Path, help='Folder to write redacted DICOM files')
    return parser


def _validate_paths(source: Path, target: Path) -> None:
    if not source.is_dir():
        raise ValueError(f'Not a directory: {source}')
    source_resolved = source.resolve()
    target_resolved = target.resolve() if target.exists() else (target.parent.resolve() / target.name)
    if source_resolved == target_resolved:
        raise ValueError('SOURCE and TARGET must be different folders')
    try:
        target_resolved.relative_to(source_resolved)
    except ValueError:
        return
    raise ValueError('TARGET must not be inside SOURCE')


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(level=args.loglevel, format='%(levelname)s %(message)s')
    variables = dict(args.variable)

    try:
        config = load_config(args.config)
        config.validate_variables(variables)
        _validate_paths(args.source, args.target)
    except (OSError, ValueError) as ex:
        _logger.error('%s', ex)
        sys.exit(2)

    totals = run_pipeline(args.source, args.target, config, variables, dry_run=args.dry_run)
    action = 'Would redact' if args.dry_run else 'Redacted'
    _logger.info(
        '%s %d; already redacted %d; unreadable %d; failed %d',
        action,
        totals.redacted,
        totals.unchanged,
        totals.unreadable,
        totals.failed,
    )
    if totals.failed:
        sys.exit(1)
    sys.exit(0)


if __name__ == '__main__':
    main()
