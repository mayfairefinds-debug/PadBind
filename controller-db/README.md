# Community controller database

Each JSON file is a tested model report and physical layout, named by its SHA-256 signature. No seed entries are invented. Matching uses USB IDs, device name, exact capabilities, axis ranges and interface descriptors; it excludes serial numbers and USB ports. Firmware modes with different capabilities produce separate entries.

PadBind's **Confirm & share** exports a validated report and submits a GitHub issue using the contributor's GitHub CLI login. The submission workflow opens a pull request. A maintainer checks the tested inputs and layout and merges it. Everyone receives the catalog with their next repository update or release. Existing per-device preferences take precedence.

Enable **Settings → Actions → General → Workflow permissions → Allow GitHub Actions to create and approve pull requests** in the repository. Issues and Actions must be enabled. No shared application token is shipped. Invalid submissions fail validation and create no database entry.

Manual import: `/usr/bin/python3 padbind.py --import-controller /path/to/export.json`, then include the generated `controller-db/<signature>.json` in a pull request. The standalone importer in `controller_catalog.py` also works without evdev.

Records contain reported codes, ranges, tested source IDs, selected picture, learned control positions and custom coordinates. Keyboard mappings remain in personal profiles and are never submitted. A report is a contributor's confirmation, not proof that every advertised input works: `observed_sources` explicitly lists which inputs they tested.
