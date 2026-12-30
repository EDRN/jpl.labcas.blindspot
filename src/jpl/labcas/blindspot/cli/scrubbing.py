# encoding: utf-8

'''🦮 Console script: Interim / Public-Ready DICOM scrubbing (EDRN section 2).'''

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
from pathlib import Path

from jpl.labcas.blindspot import VERSION
from jpl.labcas.blindspot.cli.common import validate_outside_target, validate_source_target
from jpl.labcas.blindspot.const import DEFAULT_PROTOCOL, DEFAULT_TOKEN_ID
from jpl.labcas.blindspot.dmcc_api import dmcc_authenticate, get_image_events, load_image_events
from jpl.labcas.blindspot.dicom.interim_recipe import default_recipes
from jpl.labcas.blindspot.dicom.scrub import run_scrub

_logger = logging.getLogger(__name__)

_DESCRIPTION = (
    'Read DICOM files from SOURCE, apply EDRN Interim de-identification '
    '(workflow sections 2.1–2.5), and write them to TARGET. SOURCE is never modified. '
    'Each immediate subfolder of SOURCE is an internal image event identifier matched '
    'against the DMCC image event API (or --events-json).'
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=_DESCRIPTION)
    parser.add_argument('--version', action='version', version=VERSION)
    parser.add_argument(
        '-p',
        '--protocol',
        type=int,
        default=DEFAULT_PROTOCOL,
        help=f'DMCC protocol ID (default: {DEFAULT_PROTOCOL}; protocol 354 skips PET images)',
    )
    parser.add_argument(
        '--client-id',
        default=DEFAULT_TOKEN_ID,
        help='DMCC OAuth client ID (default: bundled token id)',
    )
    parser.add_argument(
        '--client-secret',
        default=None,
        help='DMCC OAuth client secret; else CLIENT_SECRET env var or prompt',
    )
    parser.add_argument(
        '--events-json',
        type=Path,
        default=None,
        help='Offline DMCC GetAllImageEvents JSON (skips live API)',
    )
    parser.add_argument(
        '--uid-key',
        default=None,
        help='Secret key for 2.25 UID regeneration; else BLINDSPOT_UID_KEY env var (required)',
    )
    parser.add_argument(
        '--uid-map',
        type=Path,
        default=None,
        help='Write confidential original→new UID CSV (must not be under TARGET)',
    )
    parser.add_argument(
        '--pixel-data-reviewed',
        action='store_true',
        help='Claim Clean Pixel Data Option after section 1.2 review',
    )
    parser.add_argument(
        '--clean-graphics',
        action='store_true',
        help='Also apply Clean Graphics Option (study-specific)',
    )
    parser.add_argument(
        '--clean-structured-content',
        action='store_true',
        help='Also apply Clean Structured Content Option (study-specific)',
    )
    parser.add_argument(
        '--clean-visual-features',
        action='store_true',
        help='Rejected: Clean Recognizable Visual Features is not yet supported',
    )
    parser.add_argument(
        '--review-file',
        type=Path,
        default=None,
        help='Descriptor review CSV (default: TARGET/../scrub-review.csv)',
    )
    parser.add_argument(
        '--save-recipe',
        type=Path,
        default=None,
        help='Write the merged deid recipe to this path for inspection',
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
        help='Folder to scan; each immediate subfolder name is an internal event ID',
    )
    parser.add_argument('target', type=Path, help='Folder to write scrubbed DICOM files')
    return parser


def _resolve_uid_key(args: argparse.Namespace) -> str:
    key = args.uid_key or os.getenv('BLINDSPOT_UID_KEY')
    if not key:
        raise ValueError('UID key required via --uid-key or BLINDSPOT_UID_KEY')
    return key


def _resolve_client_secret(args: argparse.Namespace) -> str:
    secret = args.client_secret or os.getenv('CLIENT_SECRET')
    if not secret:
        secret = getpass.getpass('Client secret: ')
    if not secret:
        raise ValueError('DMCC client secret is required')
    return secret


def _load_events(args: argparse.Namespace):
    if args.events_json is not None:
        return load_image_events(args.events_json)
    secret = _resolve_client_secret(args)
    token = dmcc_authenticate(args.client_id, secret)
    return get_image_events(args.protocol, token)


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(level=args.loglevel, format='%(levelname)s %(message)s')

    if args.clean_visual_features:
        _logger.error('Clean Recognizable Visual Features is not yet supported')
        sys.exit(2)

    try:
        uid_key = _resolve_uid_key(args)
        validate_source_target(args.source, args.target)
        validate_outside_target(args.uid_map, args.target, '--uid-map')
        validate_outside_target(args.review_file, args.target, '--review-file')
        events = _load_events(args)
    except (OSError, ValueError) as ex:
        _logger.error('%s', ex)
        sys.exit(2)

    recipes = default_recipes(
        clean_graphics=args.clean_graphics,
        clean_structured_content=args.clean_structured_content,
    )

    totals = run_scrub(
        args.source,
        args.target,
        events,
        uid_key=uid_key,
        protocol=args.protocol,
        recipes=recipes,
        pixel_data_reviewed=args.pixel_data_reviewed,
        dry_run=args.dry_run,
        review_file=args.review_file,
        uid_map_file=args.uid_map,
        save_recipe=args.save_recipe,
    )
    action = 'Would scrub' if args.dry_run else 'Scrubbed'
    _logger.info(
        '%s %d; failed %d; skipped %d; events failed %d',
        action,
        totals.scrubbed,
        totals.failed,
        totals.skipped,
        totals.events_failed,
    )
    if totals.failed or totals.events_failed:
        sys.exit(1)
    sys.exit(0)


if __name__ == '__main__':
    main()
