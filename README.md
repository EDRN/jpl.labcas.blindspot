# 🦮 JPL LabCAS Blindspot

Blindspot is a set of tools supporting the JPL LabCAS imaging workflow for the Early Detection Research Network (EDRN). It is named "Blindspot" because it is used to patch DICOM files and metadata in Solr with information from the DMCC image event API, enabling them to be "blinded" to researchers to avoid bias when analyzing the data.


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

`PatientID` is taken from the path: each **immediate subfolder** of `SOURCE` is the patient ID for every DICOM beneath it. For example, under `tests/dicom/collection/site`, files in `…/site/1234567/…` get patient ID `1234567`. If `SOURCE` is instead `tests/dicom/collection`, those same files get patient ID `site`.

Relative paths under `SOURCE` are preserved under `TARGET`. To use a different deid recipe file:

    redact --config /path/to/custom.deid SOURCE TARGET


### ⏳ The Workflow

- Receive data from S3 or Aspera to SOURCE
- Run `redact SOURCE INGESTION` (see above)
- Run [validator](https://github.com/EDRN/jpl.labcas.validator) on INGESTION
- Send reports
- If approved after reports, publish INGESTION to LabCAS
- Await approval of INGESTION version in LabCAS
- If approved, …


## 🔧 Development

Install the development version from the git-cloned source with:

    pip install --editable '.[dev]'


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
