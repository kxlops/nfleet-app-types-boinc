# BOINC Client (`boinc`) App Type

Runs the [BOINC](https://boinc.berkeley.edu/) volunteer computing client on a computer's spare
capacity: the computer works on tasks of a scientific project you choose. CPU only in this
version. There is no wallet and no money is earned; BOINC counts work in *credit*, and nfleet
shows the credit the project grants as the app's income.

- Image: built on each host from `Dockerfile` using a digest-pinned `ubuntu:24.04` base image and
  the official `boinc-client` 8.2.13 Linux `.deb` from `BOINC/boinc` GitHub Releases (verified by
  SHA-256, for x86-64 computers). The scripts in `runtime/` run in it with its Python 3.12 and the
  standard library only. The probe also checks `BOINC/boinc` GitHub Releases every 6 hours so
  nfleet's Updates page reports the latest official BOINC client version.
- Host requests: none. The app gets its own container and data folder and reaches the internet
  outbound only. It runs as an unprivileged user (uid 31416) with a read-only root filesystem and
  no capabilities.
- One app works for one project. To work for a second project, create a second app.

## What you need from the BOINC project first

1. An account at the project (create it on the project's web site, not through nfleet).
2. The project's **master URL**, as its site gives it, for example `https://boinc.bakerlab.org/rosetta/`.
3. Your **account key** for that project. Use the **weak account key** where the project offers
   one (on your account page, under "Account keys"): it can attach computers to your account and
   cannot log in or change the account. nfleet keeps the key in a file of its own, readable by
   you only but not encrypted; see the last section.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `application.project_url` | empty | The project's master URL. |
| `application.account_key` | not set | Your account key at that project: a secret setting, set with `nfleet app secret set` (below). A deploy refuses while it is not set. |
| `application.disk_gib` | 10 | Disk space BOINC may use on the computer, in GiB. |
| `resources.cpus` | 2 | CPU limit. BOINC runs one task per CPU, rounded up (0.5 runs one task, 2.5 run three). |
| `resources.memory_bytes` | 2 GiB | Memory limit. BOINC tasks may use 90% of it. |

The project and the account key are read automatically **once**, when the app's data folder has no
project yet. After that the app keeps the project and key it was attached with, until you
explicitly re-attach it with `nfleet app command <id> reattach-project --execute` (below).
The other three settings can be changed at any time with `nfleet update app`.

While the computer is in use, the app is throttled to half its CPUs (the schedule of the
computer or workspace decides when that is). BOINC's own "computer in use" rules are switched
off inside the container: nfleet decides when and how much the app computes.

The client counts its CPUs only when it starts, and Docker does not tell it when nfleet changes
the container's limits. So nfleet-node runs `limits.py` in the container (the type's
`limits_cmd`) when the container has started and at every change: it writes the new number of
CPUs and the memory share into the client's configuration and asks the running client to read it
again. The client then runs one task per CPU it may use now; a task above the new count is
paused (quit and resumed from its checkpoint, or kept in memory when it has none yet). The
metric "CPUs in use" shows the count the client works with. An app in a host pool with no CPUs of
its own is told the pool's CPUs, which it shares with the pool's other apps.

## Try it on one host

```bash
nfleet type register boinc                 # from a catalog that lists it; shows "host requests: none"
nfleet app create boinc <host> --set application.project_url=<master URL> --execute
```

The account key is a secret setting: no command takes it on its command line (`--set
application.account_key=…` is refused). Set it from standard input, which does not echo on a
terminal, or from a file:

```bash
nfleet app secret set boinc-0001 application.account_key          # asks for the key
nfleet app secret set boinc-0001 application.account_key --from-file ~/rosetta-weak-key.txt
nfleet app secret list boinc-0001                                 # says whether it is set, never the key
```

```bash
nfleet app deploy boinc-0001               # the plan; nothing is changed
nfleet app deploy boinc-0001 --execute
nfleet status
```

The app is `CONNECTING` until the project has answered for the first time (a minute or two), then
`RUNNING`. The first tasks arrive some minutes later. On the host, `docker logs boinc-0001`
shows the client's own log, and `docker exec boinc-0001 boinccmd --get_project_status` what the
client knows about the project.

## What the states mean

| State | Meaning |
|---|---|
| `STARTING` | The client does not answer yet (the container's first two minutes). |
| `CONNECTING` | The client runs. The project is not attached yet, or it has not yet accepted this computer under the account key. If this stays for more than a few minutes, the account key is wrong or the project cannot be reached; `docker logs` shows what the project answered. |
| `RUNNING` | The project is attached, knows the account and may send work. |
| `DEGRADED` | Someone has to act; the app's warning says what. No project URL or account key is set. The client refused to add the project (an invalid URL). The project's server refused the account key the client is attached with (for example after the key was replaced at the project: the client keeps the key it was first attached with). Finished tasks stay on the client past their report deadline: the project does not take its reports. The project is suspended, set to "no new tasks" other than with the operator command below, or has ended. Computing or network use was switched off by hand. BOINC has used the disk space it may use. Also: the client does not answer after the first two minutes, or the probe could not read what the client printed. |

## Operator commands

`nfleet app command boinc-0001` lists them; `--execute` runs one in the running container.

| Command | What it does |
|---|---|
| `update-project` | The client reports its finished tasks to the project and asks for new work now. |
| `no-new-tasks` | The client takes no new tasks: it finishes and reports the ones it has. The app stays `RUNNING`, with a warning that says since when and how many tasks are left. |
| `allow-new-tasks` | The client takes new tasks again, and the warning goes away. |
| `reattach-project` | Detaches any currently attached project (dropping unfinished and unreported tasks and clearing any `no-new-tasks` note) and re-attaches using the app's current `application.project_url` and `application.account_key`. Use this after rotating an account key or changing the project URL. |

To empty a client before a move or an archive: run `nfleet app command boinc-0001 no-new-tasks
--execute`, wait until the app's warning in `nfleet status` says that no task is left
(`update-project` reports finished tasks sooner than the client does by itself), then move or
archive the app. On the new computer, `allow-new-tasks` takes work again.

`no-new-tasks` leaves a note, `nfleet_no_new_tasks.json`, in the client's data folder, and
`allow-new-tasks` removes it. The note is how the probe tells a stop of new work you asked for (a
warning) from one set some other way (the app is `DEGRADED`).

## Metrics

| Metric | Meaning |
|---|---|
| Tasks running | Tasks the client is executing now. nfleet reads this as the app's work in progress. |
| Tasks waiting | Tasks on the client that are not finished and not running. |
| Tasks completed, Tasks failed | The client's own counters since the project was attached. nfleet derives the 1 hour to 30 day figures from them. |
| Credit, Recent average credit | The credit the project has granted this computer, and BOINC's recent average per day. |
| Tasks to report | Finished tasks the project has not taken yet. The client reports them on its next request, so a few are normal. |
| Reports overdue | Finished tasks still on the client after their report deadline. More than 0 makes the app `DEGRADED`: the project does not take the client's reports, and the credit for those tasks may be lost. |
| Failed requests | Requests to the project's server that failed in a row; a warning while it is more than 0. |
| Server message | What the project's server told the user in its latest reply (BOINC's "Message from server"), in the server's words. A message about the account key makes the app `DEGRADED`; any other is a warning. |
| Project | The project the client is attached to. |
| CPUs in use | The number of CPUs the client works with, one task per CPU. It follows the app's CPU limit, and halves while the computer is in use. |
| Needs attention | Yes while someone has to act; the app's warning says what, and the app is `DEGRADED`. |
| Computing suspended | Why the client is not computing, in BOINC's words; empty while it computes. |
| As the client prints it | The client's own record, unchanged: every field of `boinccmd --get_project_status` and the status and modes of `--get_cc_status`. |

In the Web UI the app and the type have an **Earnings** tab: "Credit granted" is the rise of
Credit over the chosen period, per day, with the client's own total beside it. Credit is the
project's measure of validated work, not money; a project grants it after it has checked a task,
which can be days after the task finished.

The probe sends every number as the client prints it and converts none. What no page shows
today is still stored: the client's own record goes with every sample, so a later version of
the type can show more of it. That record holds your user name and cross-project ID at the
project, as the client prints them, and never the account key. Not in it: the project's GUI
links, the list of tasks (the probe sends its counts) and the client's description of the
computer.

## Backup, restore and moves

The whole data folder is backed up: the client's identity at the project, the account file, the
tasks in progress and the programs the project downloaded. The container is stopped for the
copy and started again afterwards; BOINC resumes its tasks from their checkpoints. A backup can
be as large as `application.disk_gib`. After a restore or a move to another computer the app is
the same computer to the project and continues its tasks. A client set to take no new tasks
stays so: BOINC keeps that in the data folder, and the note of `no-new-tasks` is in the same
folder, so both are in the backup and come back with a restore or a move; the app shows the same
warning there until you run `allow-new-tasks`.

The app's identity is a random value its probe writes once into `nfleet_identity` in the data
folder, so it goes with every backup, restore and move, and two apps made apart have two.
nfleet refuses to start, restart, move or import an app whose identity another app that is not
archived holds (`IDENTITY_CONFLICT`), so a restored copy does not run beside the original: the
project would see one computer reporting from two places. Two apps that report one identity
anyway (a data folder copied by hand) raise the alert `identity_conflict`.

## Where the account key ends up

`application.account_key` is a secret setting (the schema marks it `sensitive: true`). On the
controller nfleet keeps it in `.secrets/<id>.yaml`, mode 0600 (inside a mode 0700, gitignored
`.secrets/` directory), as plain text: it is not in
`app.yaml`, `state.db`, nfleet's command log, a plan, a backup manifest, the output of a command,
the Web UI or the operations API (`nfleet app secret list` and the API say only whether it is set).
`nfleet controller backup` carries the file, because it backs up the whole workspace, and says so.

On the host it is in `/var/lib/nfleet/apps/<id>/node.json`, which only the container's user
(uid 31416) and root can read, and in BOINC's own `account_<project>.xml` in the app's data
folder, and so in every backup archive of the app (nfleet does not read that file). It is also
an argument of the `boinccmd --project_attach` command for about a second, the one time the
client attaches the project, and visible in the computer's process list for that second. It is
not in the compose file, in `docker inspect`, or in the app's telemetry.

To rotate or fix a rejected account key:

1. Update or look up your current weak account key on the project's web site (BOINC derives the
   weak account key from the account's password, so changing the password replaces it).
2. Store the new key in nfleet: `nfleet app secret set <id> application.account_key`.
3. Push the updated `node.json` to the host: `nfleet update app <id> --execute` (the container is
   recreated so it sees the new key).
4. Re-attach the project inside the running client:
   `nfleet app command <id> reattach-project --execute` (or choose **Reattach project** in the Web
   UI app Actions menu).

Because BOINC keeps the key it first attached with in its data folder, step 4 is what detaches the
old project registration (dropping any unfinished or unreported tasks) and attaches it again with the
new key — no SSH or `docker exec` commands needed.
