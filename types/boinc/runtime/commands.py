#!/usr/bin/env python3
"""The operator commands of the boinc type (manifest.yaml operator_commands).

An operator runs one with `nfleet app command <app-id> <name> --execute`; nfleet runs
`python3 /managed/commands.py <name>` in the app's running container, with NFLEET_APP_ID,
NFLEET_COMMAND and NFLEET_COMMAND_TIMEOUT_SECONDS. Each acts on every project the client is
attached to (one, for an app of this type), with the client's own operations in BOINC 8.0.4
(lib/gui_rpc_client_ops.cpp, RPC_CLIENT::project_op):

  update-project   `boinccmd --project <URL> update`: the client reports its finished tasks and
                   asks for new work now, unless it takes no new tasks
  no-new-tasks     `boinccmd --project <URL> nomorework`: the client finishes and reports the
                   tasks it has and asks for no new ones. It also leaves a note in the client's
                   data folder (NO_NEW_TASKS_FILE), which tells the probe that the operator asked
                   for it: the probe then reports a warning, not a fault
  allow-new-tasks   `boinccmd --project <URL> allowmorework`, and the note is removed
  reattach-project  `boinccmd --project <URL> detach` for any attached project (dropping
                    unfinished and unreported tasks and clearing any no-new-tasks note), then
                    `boinccmd --project_attach <project_url> <account_key>` using the app's
                    current settings in node.json (so a rotated account key or changed project
                    URL takes effect without running docker commands)

The client keeps the "no new tasks" flag of a project in client_state.xml, in the same data
folder as the note, so both travel together through a backup, a restore and a move.

Exit code 0 when the client did what was asked, 1 when it did not (the client does not answer or
refused), 2 for a name that is not a command, missing project/key settings, or a client attached
to no project (for commands that act on an attached project).
"""
import datetime
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import boinccmd  # noqa: E402
import probe  # noqa: E402
import start  # noqa: E402

COMMANDS = ("update-project", "no-new-tasks", "allow-new-tasks", "reattach-project")
OPS = {"update-project": "update", "no-new-tasks": "nomorework", "allow-new-tasks": "allowmorework"}

# How long a command waits for a client that does not answer yet; nfleet waits 60 s for the run.
RPC_WAIT_SECONDS = 10


def wait_for_client(run, sleep, monotonic=time.monotonic):
    deadline = monotonic() + RPC_WAIT_SECONDS
    while True:
        try:
            boinccmd.parse_cc_status(run("--get_cc_status"))
            return
        except boinccmd.ClientDown:
            if monotonic() > deadline:
                raise
            sleep(1)


def write_note(data_dir, app_id, urls, now):
    note = {"set_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "app_id": app_id, "projects": urls}
    start.write_file(os.path.join(data_dir, probe.NO_NEW_TASKS_FILE), json.dumps(note, sort_keys=True) + "\n")


def remove_note(data_dir):
    try:
        os.remove(os.path.join(data_dir, probe.NO_NEW_TASKS_FILE))
        return True
    except FileNotFoundError:
        return False


def scrub_secret(text, secret):
    if secret:
        return str(text).replace(secret, "<account key>")
    return str(text)


def reattach_project(run, sleep, data_dir, config_path, app_id):
    try:
        config = probe.load_config(config_path)
    except (OSError, ValueError, KeyError, TypeError) as err:
        print("nfleet-boinc reattach-project: cannot read the app's settings from %s: %s" % (config_path, err), file=sys.stderr)
        return 1
    project_url = str(config.get("project_url") or "").strip()
    account_key = str(config.get("account_key") or "").strip()
    if not (project_url and account_key):
        missing = [k for k, v in (("application.project_url", project_url), ("application.account_key", account_key)) if not v]
        print("nfleet-boinc reattach-project: %s must be set before re-attaching (set the key with 'nfleet app secret set %s application.account_key' and push it with 'nfleet update app %s --execute')."
              % (" and ".join(missing), app_id, app_id), file=sys.stderr)
        return 2
    detached = []
    try:
        wait_for_client(run, sleep)
        projects = boinccmd.parse_projects(run("--get_project_status"))
        for project in projects:
            run("--project", project["master_url"], "detach")
            detached.append(project["name"] or project["master_url"])
        remove_note(data_dir)
        run("--project_attach", project_url, account_key, timeout=30)
        after = boinccmd.parse_projects(run("--get_project_status"))
    except (OSError, boinccmd.ClientDown, boinccmd.CommandError, boinccmd.ShapeError) as err:
        safe = scrub_secret(err, account_key)
        if detached:
            start.record_attach(data_dir, attached=False, error=safe)
        print("nfleet-boinc reattach-project: the client did not do it: %s" % safe, file=sys.stderr)
        return 1
    if not after:
        msg = "the client did not add the project %s; check the project URL and account key" % project_url
        start.record_attach(data_dir, attached=False, error=msg)
        print("nfleet-boinc reattach-project: %s" % msg, file=sys.stderr)
        return 1
    start.record_attach(data_dir, attached=True, error="")
    if detached:
        print("Detached %s and re-attached %s using the app's configured account key. Give the client a minute or two to contact the project and fetch new tasks."
              % (", ".join(detached), project_url))
    else:
        print("Attached %s using the app's configured account key. Give the client a minute or two to contact the project and fetch new tasks."
              % project_url)
    return 0


def main(argv=None, env=None, run=None, sleep=time.sleep, data_dir=None, now=None, config_path=None):
    argv = sys.argv if argv is None else argv
    env = os.environ if env is None else env
    run = run or boinccmd.run
    data_dir = data_dir or boinccmd.DATA_DIR
    config_path = config_path or probe.CONFIG_PATH
    name = argv[1] if len(argv) == 2 else ""
    if name not in COMMANDS:
        print("nfleet-boinc commands: expected one of %s, got %r" % (", ".join(COMMANDS), " ".join(argv[1:])), file=sys.stderr)
        return 2
    app_id = env.get("NFLEET_APP_ID", "") or "<app-id>"
    if name == "reattach-project":
        return reattach_project(run, sleep, data_dir, config_path, app_id)
    try:
        wait_for_client(run, sleep)
        projects = boinccmd.parse_projects(run("--get_project_status"))
        if not projects:
            print("The client is attached to no project, so there is nothing to %s." % name.replace("-", " "), file=sys.stderr)
            return 2
        for project in projects:
            run("--project", project["master_url"], OPS[name])
        if name == "no-new-tasks":
            write_note(data_dir, app_id, [project["master_url"] for project in projects], now or datetime.datetime.now(datetime.timezone.utc))
        elif name == "allow-new-tasks":
            remove_note(data_dir)
        tasks = boinccmd.parse_tasks(run("--get_tasks"))
    except (OSError, boinccmd.ClientDown, boinccmd.CommandError, boinccmd.ShapeError) as err:
        print("nfleet-boinc %s: the client did not do it: %s" % (name, err), file=sys.stderr)
        return 1
    for project in projects:
        label = project["name"] or project["master_url"]
        held = probe.describe_tasks_left(tasks, project["master_url"]) or "no task is left"
        if name == "update-project":
            print("%s: the client reports its finished tasks and asks for new work now%s; %s." % (
                label, " (it takes no new tasks, so it asks for none)" if project["no_new_work"] else "", held))
        elif name == "no-new-tasks":
            if held != "no task is left":
                print("%s: the client takes no new tasks; it finishes and reports what it has: %s. When no task is left the app can be moved or archived; the app's warning in 'nfleet status' says how many are left." % (label, held))
            else:
                print("%s: the client takes no new tasks, and no task is left: the app can be moved or archived." % label)
            print("Take new tasks again with: nfleet app command %s allow-new-tasks --execute" % app_id)
        else:
            print("%s: the client takes new tasks again; %s." % (label, held))
    return 0


if __name__ == "__main__":
    sys.exit(main())
