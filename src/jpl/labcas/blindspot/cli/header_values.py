# encoding: utf-8

'''🦮 Console script: print DICOM header values for selected tags.'''

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from jpl.labcas.blindspot import VERSION
from jpl.labcas.blindspot.dicom.header_values import (
    DEFAULT_TAG_SPECS,
    parse_tags,
    scan_header_values,
    tag_label,
)

_DESCRIPTION = (
    'Walk one or more folders, open every file as DICOM, and print values for '
    'selected header tags. Non-DICOM files are skipped. By default the tags are '
    + ', '.join(DEFAULT_TAG_SPECS)
    + '.'
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=_DESCRIPTION)
    parser.add_argument('--version', action='version', version=VERSION)
    parser.add_argument(
        '--tag',
        action='append',
        dest='tags',
        metavar='TAG',
        help=(
            'DICOM tag as hex such as (0008,0080) or a keyword such as InstitutionName; '
            'repeat to select several tags (default: '
            + ', '.join(DEFAULT_TAG_SPECS)
            + ')'
        ),
    )
    parser.add_argument(
        'folders',
        nargs='+',
        type=Path,
        help='One or more folders to walk for DICOM files',
    )
    return parser


def _print_value(value: str) -> str:
    return value if value else '(empty)'


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    try:
        tags = parse_tags(args.tags)
        scan = scan_header_values(args.folders, tags)
    except ValueError as ex:
        print(ex, file=sys.stderr)
        sys.exit(2)

    for observation in scan.observations:
        print(
            f'{observation.path}: {tag_label(observation.tag)} = {_print_value(observation.value)}'
        )

    print('\n\nDistinct values:')
    for tag in scan.tags:
        print(f'{tag_label(tag)}:')
        values = sorted(scan.distinct[tag])
        if not values:
            print('  (none)')
            continue
        for value in values:
            print(f'  {_print_value(value)}')

    sys.exit(0)


if __name__ == '__main__':
    main()
