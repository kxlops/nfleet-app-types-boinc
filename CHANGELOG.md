# Changelog

Every published version of a type in this repository, newest first. A published version is tagged
`<type>-v<version>` (for example `boinc-v0.1.8`), and its GitHub Release carries the notes below and
the archive with its SHA-256. nfleet installs the same archive from the catalog.

This file is not part of any package, so editing it changes no type's version.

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
