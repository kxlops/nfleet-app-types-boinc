# Changelog

Every published version of a type in this repository, newest first. A published version is tagged
`<type>-v<version>` (for example `boinc-v0.1.8`), and its GitHub Release carries the notes below and
the archive with its SHA-256. nfleet installs the same archive from the catalog.

This file is not part of any package, so editing it changes no type's version.

## boinc 0.3.3

- Added `always_written_settings: [application.disk_gib]` in `manifest.yaml` so existing and newly
  created BOINC apps persist their disk limit in `app.yaml` across future App Type default changes.
- Runtime scripts, image, compose template, and validation rules are unchanged.

## boinc 0.3.2

- Expanded `application.disk_gib` title and description in `settings.schema.yaml` with verified
  runtime mapping (`<disk_max_used_gb>` and `<disk_min_free_gb>1</disk_min_free_gb>` in
  `global_prefs_override.xml`, alongside the 11 GiB `admission.minimum_free_bytes` check).
- Runtime scripts, image, compose template, and validation rules are unchanged.

## boinc 0.3.1

- Updated secret-path documentation in `README.md` and `settings.schema.yaml` to match nfleet's
  `.secrets/<app-id>.yaml` layout (gitignored `0700` directory, `0600` files).
- Isolated `test_a_whole_run_through_collect` from any host `/tmp` release-cache file.
- Runtime scripts, image, compose template, and settings schema rules are unchanged.

## boinc 0.3.0

- Upgraded the BOINC client from `8.0.4` to official **`8.2.13`** (the official `boinc-client`
  Ubuntu 24.04 `.deb` from `BOINC/boinc` GitHub Releases, verified by SHA-256 on top of a
  digest-pinned `ubuntu:24.04` base image). The official Docker Hub `boinc/client:base-ubuntu`
  image had not been rebuilt since May 2025.
- Switched `deployment.image.mode` from `pull` to `build` (`Dockerfile`). Updating an existing
  app from `0.2.x` builds the new image on the host and recreates the container; the data folder,
  identity, UID/GID (`31416`), and settings are unchanged.
- `probe.py` now checks `BOINC/boinc` GitHub Releases (cached every 6 hours in `/tmp` with `ETag`
  conditional requests) and populates `latest`, `update_available`, `source`, and `checked_at` on the
  `boinc_client` component so nfleet's **Updates** page shows whether the bundled BOINC client is
  current or waiting on a new App Type release.

## boinc 0.2.1

- Removed the unused `backup.schema_version` manifest key for App Type Standard v2 strict decoding.
  Nothing in the container, its probe or its settings changes.

## boinc 0.2.0

Written for App Type Standard v2 (`schema_version: 2`). An nfleet that reads v2 does not load
0.1.8, and an nfleet that reads v1 does not load this version.

- The Web UI pages are the ones nfleet gives every type: work done (tasks completed, failed and
  running) on Overview, with tasks waiting, tasks to report, recent average credit, CPUs in use and
  the project's server message as the first figures.
- New: an **Earnings** tab. The credit the project grants is the app's income: per day, from the
  rise of the client's own total. Credit is not money.
- New metric "As the client prints it": the client's own record of the project and of its
  status, unchanged, stored with every sample. It holds your user name and cross-project ID at
  the project, and never the account key.
- "Needs attention" is marked on a page while it is yes. What makes an app `DEGRADED` is
  unchanged.
- Settings, operator commands, the compose file and the container's start are unchanged: an
  update syncs the new probe to a running app and restarts nothing.

## boinc 0.1.8

The first public version. Versions before it were not published.

- Runs the official BOINC client 8.0.4 (the `boinc/client` image, pinned by digest), CPU only, one
  project per app. The client runs unprivileged with a read-only root filesystem and asks nothing
  extra of the computer.
- Needs nfleet 0.2.0 or newer (`requires_nfleet`).
- The account key is a secret setting: `nfleet app secret set <app-id> application.account_key`.
- Throttled to half its CPUs while someone uses the computer. The client is told its new CPU and
  memory limits at every change.
- Operator commands: `update-project`, `no-new-tasks`, `allow-new-tasks`, `reattach-project`.
- Metrics: tasks running, waiting, completed, failed, to report and overdue; credit; failed
  requests; the project's server message. A refused account key or overdue reports make the app
  `DEGRADED`.
