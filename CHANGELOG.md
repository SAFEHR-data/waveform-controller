# Changelog

All notable changes to this project are recorded here.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project uses [semantic versioning](https://semver.org).

See also [our versioning and release doc](docs/develop.md).

Each release records the commit IDs of PIXL and the private queries repo it was tested with
(as pinned in [the pytest workflow](.github/workflows/pytest.yml)).

## Unreleased

(Add PR change descriptions here, then move to a release header when released)

## [1.0.0] - 2026-12-16

First production release.

Tested with:
- PIXL `367da6956fa10e3768e03fb0645904348f015a08`
- waveform-private-queries `941e09135241aaca16d1db770068f022b3b2f45a`

### Added
- Waveform data received from Emap is written to daily CSV files, then converted by a snakemake
  pipeline into pseudonymised parquet files and uploaded by FTPS (#13, #25, #34)
- Real hashing of identifiers via the PIXL hasher, backed by Azure key vault (#35)
- Patient opt-outs are respected (#63)
- Channel data included in the output (#41)
- Low frequency waveform data can be included in the parquet files (#83)
- Daily summary of CSNs processed (#44)
- EHR data queries, using the private queries repo (#103, #116)
- Script for extracting data on the DSH (#111)
- Monitoring via OpenTelemetry and Grafana, including a disk free space gauge (#87, #91, #94)
- Janitoring script to clean up old files (#99)
- Configurable instance name, to tell production and dev deployments apart (#53)
- Deployment documentation, including disk space estimates and how to replay HL7 messages (#64, #71, #117)

### Changed
- All timestamps in the waveform CSV are ISO 8601 in UTC, and parquet uses its own timestamp format (#109)
- Output files are stored in daily subdirectories (#60)
- The CSV age threshold and the "yesterday" processing window (N days ago) are configurable (#55, #61, #113)
- Docker images and libraries are pinned, and match the versions used by PIXL (#51, #69, #81, #100)
- Upgraded Python and uv to remove weak TLS keys (#120)

### Fixed
- Several FTPS upload issues (#90)
- Location visits that abut each other are queried correctly (#27)
- The hasher has the internet access it needs to reach Azure (#95)
