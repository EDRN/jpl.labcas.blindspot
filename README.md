# 🦮 JPL LabCAS Blindspot

Blindspot is a set of tools supporting the JPL LabCAS imaging workflow for the Early Detection Research Network (EDRN). It is named "Blindspot" because it is used to patch DICOM files and metadata in Solr with information from the DMCC image event API, enabling them to be "blinded" to researchers to avoid bias when analyzing the data.

This repository contains the source code for the Blindspot software, including the code for the tools and the code for the website. It's based on @hoodriverheather's [EDRN Imaging Collection Workflow - UID revison](https://docs.google.com/document/d/1w-YIa_8W8HHE1qSybeBpD9MjWfELI5_P4K8l28Kbol0/edit?tab=t.0#heading=h.vq76ut3y2dse).

Why is this called the "UID revision"? Don't know 🤷


## 🎯 Features

- TBD


## 📦 Installation

This software requires Python 3.12 or higher. Install it from [PyPI](https://pypi.org/project/jpl.labcas.blindspot/) with:

    pip install jpl.labcas.blindspot==VERSION

Replace `VERSION` with the version you want to install. Use a `pip` from a virtual environment to avoid conflicts with other packages. See [this guide for virtual environments](https://docs.python.org/3/tutorial/venv.html) for more.


## 🚀 Usage

Using this software first requires preparing the data to be "ingested" ("published") into LabCAS on the local disk. The processing then happens in phases:

0. "Raw": raw data from S3 or Aspera
1. "QC": ingestion for header redaction and quality control
2. "Interim": standardized de-identification and scrubbing of site identity
3. "Blinded": study-specific blinding and concealment of participant linkage




### 🕶️ Header redaction with `redact`

Phase one (ingestion QC header redaction) uses [pydicom/deid](https://github.com/pydicom/deid) with the bundled recipe [`deid.dicom.ingestion-redaction`](src/jpl/labcas/blindspot/configs/deid.dicom.ingestion-redaction). The `redact` console script applies that recipe and writes redacted copies under a separate target folder (`SOURCE` is never modified):

    redact SOURCE TARGET

`PatientID` is taken from the path: each **immediate subfolder** of `SOURCE` is the patient ID for every DICOM beneath it. For example, under `tests/dicom/spot-check/site-name`, files in `…/site-name/1234567/…` get patient ID `1234567`. If `SOURCE` is instead `tests/dicom/spot-check`, those same files get patient ID `site-name`.

Relative paths under `SOURCE` are preserved under `TARGET`. To use a different deid recipe file:

    redact --config /path/to/custom.deid SOURCE TARGET


### 🧼 Interim scrubbing with `scrub`

Phase two (Interim / Public-Ready) applies EDRN Imaging Collection Workflow section 2: the DICOM PS3.15 Basic Application Level Confidentiality Profile with EDRN options (2.1), EDRN header updates from the DMCC image event API (2.2), the EDRN date shift (2.3), keyed deterministic `2.25` UID regeneration (2.4), and sanitized output paths (2.5). `SOURCE` is never modified.

    export BLINDSPOT_UID_KEY='your-shared-secret'
    scrub --events-json tests/api-test-data.json --pixel-data-reviewed SOURCE TARGET

Or with the live DMCC API (prompts for the client secret unless `CLIENT_SECRET` is set):

    export BLINDSPOT_UID_KEY='your-shared-secret'
    export CLIENT_SECRET='your-client-secret'
    scrub --protocol 430 --pixel-data-reviewed SOURCE TARGET

Each **immediate subfolder** of `SOURCE` is an internal image event identifier matched to `imageEventIdentifier` from the DMCC. Output is written under `TARGET/E-<ImageEventExternalID>/…`. Path components that expose internal or site identifiers cause the file to fail (not written). Kept free-text descriptors are listed in `TARGET/../scrub-review.csv` (or `--review-file`) for human sign-off.

Per PS3.15 section E.1.1, the File Meta Information of each output file is replaced with one describing Blindspot as the de-identifying application: only the transfer syntax and the media storage SOP class and instance UIDs are carried over, while Implementation Class UID (0002,0012), Implementation Version Name (0002,0013), and Source Application Entity Title (0002,0016) are set to Blindspot's own values and every other group 0002 element is dropped. Institution Name (0008,0080) and Station Name (0008,1010) are removed rather than replaced with a dummy value.

When `--protocol 354` (LTP2) is specified, PET images are skipped and never written to `TARGET`. A file is PET when its `Modality` (0008,0060) is `PT` or, failing that, when its `SOPClassUID` (0008,0016) is PET Image Storage (`1.2.840.10008.5.1.4.1.1.128`). Skipped PET files are counted as skipped, not failed. No other protocol skips PET.

Required: `--uid-key` or `BLINDSPOT_UID_KEY` (must stay stable across runs). Useful options: `--uid-map`, `--save-recipe`, `--clean-graphics`, `--clean-structured-content`, `-n` / `--dry-run`.


### 🙈 Blinded analysis with `blind`

Phase three (Blinded Analysis) applies EDRN Imaging Collection Workflow section 3 to the Interim output of `scrub`: event-level identifiers and header updates (3.1), dates fixed to `19600101` with Interim times preserved (3.2), UID regeneration with a separate blinding key (3.3), visit/linkage descriptor checks and flattened output paths (3.4), and LTP2 study-specific rules when `--protocol 354` is given (3.5.1). `SOURCE` is never modified.

    export BLINDSPOT_BLIND_UID_KEY='a-different-secret'
    blind --protocol 354 --events-json tests/api-test-data.json INTERIM BLINDED

Or with the live DMCC API (prompts for the client secret unless `CLIENT_SECRET` is set):

    export BLINDSPOT_BLIND_UID_KEY='a-different-secret'
    export CLIENT_SECRET='your-client-secret'
    blind --protocol 354 INTERIM BLINDED

Each **immediate subfolder** of `SOURCE` is an Interim `E-<ImageEventExternalID>` folder matched against `imageEventExternalID` from the DMCC. Output is flattened to `TARGET/E-<ImageEventExternalID>/<hash>.dcm` (where `<hash>` is the first 32 hex characters of `sha256` of the final `SOPInstanceUID`), concealing source folder names and filenames. When `--protocol 354` (LTP2) is specified, only Baseline events are included, `ClinicalTrialTimePointID` is set to `BASELINE` rather than blank, and PET images are skipped (detected the same way as in `scrub`). Kept descriptors and any multi-day events are recorded in `TARGET/../blind-review.csv` (or `--review-file`) for human sign-off.

Required: `-p` / `--protocol`, plus `--blind-uid-key` or `BLINDSPOT_BLIND_UID_KEY` (must differ from `BLINDSPOT_UID_KEY`) unless `--retain-interim-uids` is passed. Useful options: `--retain-interim-uids`, `--uid-map`, `--review-file`, `-n` / `--dry-run`.


### ⏳ The Workflow

- Receive data from S3 or Aspera to SOURCE
- Run `redact SOURCE INGESTION` (see above)
- Run [validator](https://github.com/EDRN/jpl.labcas.validator) on INGESTION
- Send reports
- If approved after reports, publish INGESTION to LabCAS
- Await approval of INGESTION version in LabCAS
- If approved, run `scrub INGESTION INTERIM` (see above)
- Run `blind --protocol PROTOCOL INTERIM BLINDED` (see above)
- …


## 🔧 Development

Install the development version from the git-cloned source with:

    git clone https://github.com/EDRN/jpl.labcas.blindspot.git
    cd jpl.labcas.blindspot
    pre-commit install
    python -m venv .venv
    source .venv/bin/activate
    pip install --editable '.[dev]'

The pre-commit hooks will automatically run the secrets detection. If new secrets are discovered, you can run

    ./support/detect-secrets-baseline.sh scan
    ./support/detect-secrets-baseline.sh audit

then review if there are actual secrets that may need to be masked or which are not actual secrets. Finally, run

    git add .secrets.baseline

then continue to with the commit.


### 🧪 Testing

Run the tests with:

    pytest



## 📄 License

This is open source software licensed by the California Institute of Technology under the Apache 2.0 license. See [LICENSE.md](LICENSE.md) for details.


## 🤝 Contributing

Issues and pull requests welcome on GitHub: https://github.com/EDRN/jpl.labcas.blindspot/issues. See also the EDRN [Code of Conduct](https://github.com/EDRN/.github/blob/main/CODE_OF_CONDUCT.md) and [Contributors' Guide](https://github.com/EDRN/.github/blob/main/CONTRIBUTING.md).

## 👤 Authors

- [Sean Kelly](https://github.com/nutjob4life)


## ©️ Copyright

Copyright © 2026 California Institute of Technology. U.S. Government sponsorship acknowledged.
