# encoding: utf-8

'''🦮 Console script: deid-driven DICOM header redaction.'''

from __future__ import annotations

import argparse, logging, sys
from pathlib import Path

from jpl.labcas.blindspot import VERSION
from jpl.labcas.blindspot.dicom.redact import load_recipe, run_redaction

_logger = logging.getLogger(__name__)

_DESCRIPTION = (
    'Read DICOM files from SOURCE, apply the deid ingestion-redaction recipe, and write them to TARGET. '
    'SOURCE is never modified. PatientID for each file is the name of its immediate subfolder under SOURCE.'
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=_DESCRIPTION)
    parser.add_argument('--version', action='version', version=VERSION)
    parser.add_argument(
        '--config',
        type=Path,
        default=None,
        help='deid recipe file (default: bundled deid.dicom.ingestion-redaction)',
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
    parser.add_argument(
        'source',
        type=Path,
        help='Folder to scan; each immediate subfolder name becomes PatientID for files beneath it',
    )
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

    try:
        recipe = load_recipe(args.config)
        _validate_paths(args.source, args.target)
    except (OSError, ValueError) as ex:
        _logger.error('%s', ex)
        sys.exit(2)

    totals = run_redaction(
        args.source,
        args.target,
        recipe=recipe,
        dry_run=args.dry_run,
    )
    action = 'Would redact' if args.dry_run else 'Redacted'
    _logger.info(
        '%s %d; failed %d; skipped %d',
        action,
        totals.redacted,
        totals.failed,
        totals.skipped,
    )
    if totals.failed:
        sys.exit(1)
    sys.exit(0)


if __name__ == '__main__':
    main()
