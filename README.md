# nfleet App Types: BOINC

[BOINC](https://boinc.berkeley.edu/) volunteer computing for [nfleet](https://kxlops.github.io/nfleet-docs/)
([releases](https://github.com/kxlops/nfleet-releases)):
your computers work on tasks of a scientific project you choose, using their spare capacity. nfleet
throttles the client while someone uses the computer and lets the person at the computer pause it.

| Type | What it runs | Needs |
|---|---|---|
| [`boinc`](types/boinc/README.md) | The official BOINC client (8.2.13, built from pinned Ubuntu 24.04 + verified `.deb`), CPU only, one project per app | nfleet 0.2.0+; an x86-64 computer; 1+ CPUs, 2 GiB RAM, disk you choose |

There is no wallet and nothing is earned: BOINC counts work in *credit*.

## What this needs

This repository holds an *App Type*: a package that tells nfleet how to run one application. It does
nothing on its own. nfleet installs it from the catalog below, deploys it to your computers,
schedules it, backs it up and watches it.

- **nfleet 0.2.0 or newer**, from [nfleet's releases](https://github.com/kxlops/nfleet-releases/releases).
  Each version of the type states the oldest nfleet it works with (`requires_nfleet` in
  `manifest.yaml`). An older nfleet does not offer that version, and tells you why.
- **On each computer that runs it:** Linux on x86-64 (`linux/amd64`), OpenSSH and Docker Engine. The
  type builds the container image on the host from a digest-pinned Ubuntu base and the official
  SHA-256-verified BOINC client `.deb` release.
- **An account at a BOINC project** and its account key (see [Projects that fit](#projects-that-fit)).

## Install

The catalog is `https://kxlops.github.io/nfleet-app-types-boinc/index.yaml`. A workspace made by a
current nfleet lists it already. Otherwise add it under `types.catalogs` in `nfleet.yaml`:

```yaml
types:
  catalogs:
    - url: https://kxlops.github.io/nfleet-app-types-boinc/index.yaml
      public_keys: ["RWRglNNNA/dNI33yyEJm9Unzsstt9ll4Solu8Bspd+xJyCpsrIZB5mT+"]
```

The catalog is signed with [minisign](https://jedisct1.github.io/minisign/) (`index.yaml.minisig`
beside it). With `public_keys`, nfleet uses the catalog only when its signature is by that key; the
catalog names each archive's SHA-256, which nfleet checks at every install.

Then:

```bash
nfleet type search                        # what the catalogs offer
nfleet type register boinc                # the latest version, its SHA-256 checked
```

How to create, deploy and run an app, set the account key and read the app's states is in
[types/boinc/README.md](types/boinc/README.md).

What changed in each version is in [CHANGELOG.md](CHANGELOG.md). Every published version is tagged
`<type>-v<version>` (for example `boinc-v0.1.8`) and has a
[Release](https://github.com/kxlops/nfleet-app-types-boinc/releases) with its notes and archive.

## Projects that fit

The type runs any BOINC project: the project is a setting (`application.project_url`), so one app
works for one project and a second project is a second app. What a project needs from the computer
decides whether it fits:

- **Fits:** projects whose tasks run as ordinary CPU programs, such as NumberFields@home,
  Rosetta@home, World Community Grid and the CPU work of Einstein@Home. The client runs as an
  unprivileged user with a read-only root filesystem and no extra rights on the computer.
- **Does not fit (yet):** GPU tasks (this version has no GPU), and tasks that run in VirtualBox
  (for example parts of LHC@home), which need kernel modules on the computer.
- **Check the project's own requirements** for memory and disk per task: they are the app's
  `resources.memory_bytes` and `application.disk_gib` settings.

Tested with a real client: NumberFields@home. Other projects are expected to work as described above
but have not been run with this type; please report what you find.

## Develop

A type is plain files: YAML, Python and shell, nothing compiled.

```bash
make test        # the public check, the version check and the package tests (python3 + PyYAML)
make lint        # every package packs with no warnings (needs the nfleet binary)
make dist        # dist/<name>-<version>.tar.gz and dist/index.yaml, usable as a file:// catalog
```

Raise `version` in `manifest.yaml` whenever a package's content changes: archives are
deterministic, and a changed folder under an unchanged version would differ from what operators
have installed. Add the version's notes to `CHANGELOG.md` in the same change. `make test` holds
both: a version without notes fails, and so does a change to a version that is already tagged.

Fixtures under `tests/fixtures/` are real captured output wherever possible, with every value that
would lead to a person, an account or a computer replaced by a made-up value of the same form.
`make test` refuses anything of a private shape (`tools/public_check.py`).

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Security reports: see
[SECURITY.md](SECURITY.md).

## License

Copyright 2026 The nfleet Authors. Licensed under [Apache-2.0](LICENSE).

The BOINC client itself is not part of this repository: the type builds its container from the
official `BOINC/boinc` Linux `.deb` release package, under its own license. This project is not affiliated with or endorsed by the BOINC project
or the University of California, Berkeley; BOINC and the names of the projects above belong to their
owners.
