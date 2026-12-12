# Fixtures of the boinc type

Every file here is what `boinccmd` prints. The prefix says where it comes from.

`captured-*`: taken on 2026-11-12 (UTC) from a real BOINC client 8.0.4 in the pinned image
(`boinc/client@sha256:a9629c76…e6e2`), started with this package's `start.py` under the limits of
`compose.yaml.j2` (uid 31416, read-only root, no capabilities, one CPU, 512 MiB) and attached to
no project. Not edited, with two exceptions: `captured-host_info.txt` has the container's host
name and address and the computer's CPU model, kernel version and memory, swap and disk sizes
replaced by made-up values of the same form, and `captured-cc_status-run_mode_never-first_seconds.txt` is the
capture taken right after `boinccmd --set_run_mode never`, when the client had the new mode but
still printed `not suspended` (it prints `suspended: user request` a few seconds later, which
is `captured-cc_status-run_mode_never.txt`); that first capture was written back from the
session's log, where it differs from the later one in that single line.

`captured-*-account_key_refused.txt`, `captured-tasks-ready_to_report.txt` and
`captured-message_count.txt`: taken on 2026-12-03 (UTC) from boinc-0001, a client of the pinned
image attached to NumberFields@home, after the account key it was attached with had been replaced
at the project: the server refused every request ("Invalid or missing account key") and 85
finished tasks stayed on the client past their deadline. The message log is `--get_messages 150`.
Not edited, except for values that would lead to the account. They are replaced by made-up values of
the same form:
- in the project status: the user name, the user id, the cross-project ID, the four credit
  figures, `jobs succeeded` and `elapsed time`
- in the task list: the group number in each task and work unit name, the same in both

They are the first captures of an attached client: `nrpc_failures` and the task dates are read from
them.

`unverified-*`: NOT captured. A client that is attached to a project could not be captured (the
capture client was attached to none), so these are written from the print functions of BOINC
8.0.4, `PROJECT::print` and `RESULT::print` in `lib/gui_rpc_client_print.cpp`, with invented
values. The parser is held to them, and a real attached client may still print a line they do
not have. When that happens the probe reports an error that quotes the line; replace these
files with a capture then:

    docker exec <app id> boinccmd --get_project_status
    docker exec <app id> boinccmd --get_tasks

`captured-probe.json` is the probe's own line from the capture client (captured, unchanged; taken
before boinc 0.2.0, so it has no `metrics.client_record`).
`probe-boinc.json` is that line without `metrics.probe_warning` (kept clean of warning fields for
minimal probe-envelope fixture checks; `nfleet type pack` skips reserved metric names such as
`probe_warning`).
`probe-boinc-attached.json` is what the probe makes of the unverified files (unverified).
