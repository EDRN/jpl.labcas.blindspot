# encoding: utf-8

'''🦮 Console script: Blinded Analysis DICOM processing (EDRN section 3).'''

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
from pathlib import Path

from jpl.labcas.blindspot import VERSION
from jpl.labcas.blindspot.cli.common import validate_outside_target, validate_source_target
from jpl.labcas.blindspot.const import DEFAULT_TOKEN_ID
from jpl.labcas.blindspot.dicom.blind import run_blind
from jpl.labcas.blindspot.dmcc_api import dmcc_authenticate, get_image_events, load_image_events

_logger = logging.getLogger(__name__)

_DESCRIPTION = (
    'Read Interim DICOM files from SOURCE (output of scrub), apply EDRN Blinded '
    'Analysis rules (workflow sections 3.1–3.5), and write flattened output under '
    'TARGET/E-<ImageEventExternalID>/<hash>.dcm. SOURCE is never modified.'
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=_DESCRIPTION)
    parser.add_argument('--version', action='version', version=VERSION)
    parser.add_argument(
        '-p',
        '--protocol',
        type=int,
        required=True,
        help=(
            'DMCC protocol ID (required; protocol 354 applies section 3.5.1 LTP2 rules '
            'and skips PET images)'
        ),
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
        '--blind-uid-key',
        default=None,
        help=(
            'Secret key for blinded 2.25 UID regeneration; else BLINDSPOT_BLIND_UID_KEY '
            'env var (required unless --retain-interim-uids is set; must differ from '
            'BLINDSPOT_UID_KEY)'
        ),
    )
    parser.add_argument(
        '--retain-interim-uids',
        action='store_true',
        help='Retain Interim UIDs instead of regenerating them with a blinding key',
    )
    parser.add_argument(
        '--uid-map',
        type=Path,
        default=None,
        help='Write confidential Interim→Blinded UID CSV (must not be under TARGET)',
    )
    parser.add_argument(
        '--review-file',
        type=Path,
        default=None,
        help='Descriptor review CSV (default: TARGET/../blind-review.csv)',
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
        help='Interim folder to scan; immediate subfolders are E-<ImageEventExternalID>',
    )
    parser.add_argument('target', type=Path, help='Folder to write flattened blinded DICOM files')
    return parser


def _resolve_blind_uid_key(args: argparse.Namespace) -> str | None:
    if args.retain_interim_uids:
        return None
    key = args.blind_uid_key or os.getenv('BLINDSPOT_BLIND_UID_KEY')
    if not key:
        raise ValueError(
            'Blinding UID key required via --blind-uid-key or BLINDSPOT_BLIND_UID_KEY '
            '(or pass --retain-interim-uids)'
        )
    interim_key = os.getenv('BLINDSPOT_UID_KEY')
    if interim_key and key == interim_key:
        raise ValueError('Blinding UID key must differ from BLINDSPOT_UID_KEY')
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

    try:
        blind_uid_key = _resolve_blind_uid_key(args)
        validate_source_target(args.source, args.target)
        validate_outside_target(args.uid_map, args.target, '--uid-map')
        validate_outside_target(args.review_file, args.target, '--review-file')
        events = _load_events(args)
    except (OSError, ValueError) as ex:
        _logger.error('%s', ex)
        sys.exit(2)

    totals = run_blind(
        args.source,
        args.target,
        events,
        protocol=args.protocol,
        blind_uid_key=blind_uid_key,
        dry_run=args.dry_run,
        review_file=args.review_file,
        uid_map_file=args.uid_map,
    )
    action = 'Would blind' if args.dry_run else 'Blinded'
    _logger.info(
        '%s %d; failed %d; skipped %d; events failed %d',
        action,
        totals.blinded,
        totals.failed,
        totals.skipped,
        totals.events_failed,
    )
    if totals.failed or totals.events_failed:
        sys.exit(1)
    sys.exit(0)


if __name__ == '__main__':
    main()
