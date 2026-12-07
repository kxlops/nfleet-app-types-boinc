#!/usr/bin/env python3
"""nfleet probe for the boinc type: prints one JSON line about the BOINC client in this container.

It asks the client through its own command-line tool (boinccmd.py) and never reads the client's
state files. What the project's server said in its latest reply comes from the client's message
log (the last MESSAGE_WINDOW messages).

The app's identity is IDENTITY_FILE in the data folder: 32 random hex digits that the first probe
run of an app writes, once, and every run reports in the top-level field `identity`. It is part of
the data folder, so it stays the same across a restart, a backup and its restore, and a move, and
two apps made apart have two. nfleet refuses to run two apps with one identity. The client prints
no value that would do: the cross-project ID belongs to the account (every app of one account has
the same) and is empty until a project answers, and the host's CPID is not among what boinccmd
prints.

Every number is sent as the client prints it: the probe converts none (BOINC has no smallest
unit; credit and seconds are decimal numbers). What the manifest declares says how each is shown.
The counts of tasks are the probe's own, from the client's task list. The client's own record
goes along unchanged in metrics.client_record (see client_record below), so that a value no page
shows today is stored from the first run.

What each status means:

  starting    the client does not answer on its local RPC port, in the container's first two
              minutes (after that a client that does not answer is degraded)
  connecting  the client answers, and its project is not attached yet or has not yet accepted
              this computer under the account key
  ok          a project is attached, knows the account and may send work
  degraded    someone has to act. checks.configuration is false: no project or account key is
              set, the client refused to add the project, or the project's server refused the
              account key the client is attached with (checks.project_account is then false
              too). Or metrics.needs_attention is true
              on an attached project: it is suspended, set to "no new tasks" without the
              operator command, or has ended, computing or the network was switched off by hand,
              or BOINC is out of the disk space it may use, or finished tasks were not reported
              before their deadline (the project does not take the client's reports). A project set to "no new tasks" by
              `nfleet app command <app-id> no-new-tasks` (which leaves NO_NEW_TASKS_FILE in the
              data folder) is a warning that says how many tasks are left, and the status stays ok
  error       the probe itself failed: boinccmd printed something this parser does not know, or
              the client refused the request. Nothing is reported as a number in that case.

`probe.py --health` is the Docker healthcheck: exit code 0 when the client answers.
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import boinccmd  # noqa: E402

CONFIG_PATH = os.environ.get("NFLEET_NODE_JSON", "/nfleet-node.json")
ATTACH_STATE_FILE = "nfleet_attach.json"
# The note the operator command no-new-tasks leaves in the data folder (commands.py), and
# allow-new-tasks removes: {"set_at": "<UTC>", "app_id": "<id>", "projects": ["<master URL>"]}.
NO_NEW_TASKS_FILE = "nfleet_no_new_tasks.json"

# The app's identity (see the top of this file).
IDENTITY_FILE = "nfleet_identity"
IDENTITY_RE = re.compile(r"^[0-9a-f]{32}$")

# How long after the container started a client that does not answer is still starting. The same
# number as telemetry.readiness.startup_grace_seconds in manifest.yaml.
STARTING_SECONDS = 120

# How many of the client's latest messages the probe reads for the server's replies. A reply is
# about 6 messages, and the client asks at least every few hours while it has work to report.
MESSAGE_WINDOW = 400

# How a BOINC server words its refusal of an account key (sched/handle_request.cpp,
# authenticate_user, in English: the client asks in its own language, which is English here).
ACCOUNT_KEY_REFUSED = ("Invalid or missing account key",)

# The one reason for not computing (lib/str_util.cpp, suspend_reason_string) that is neither the
# client's own doing nor passing: BOINC has filled the disk space it may use.
SUSPEND_REASON_DISK = "need disk space - check preferences"


def container_age_seconds(stat_path="/proc/1/stat", uptime_path="/proc/uptime"):
    """Seconds since the container's first process started, or None when that cannot be read."""
    try:
        with open(stat_path, encoding="ascii") as handle:
            # Field 22 of /proc/<pid>/stat is the start time in clock ticks since boot; the
            # fields are counted after the process name, which is in brackets and may hold spaces.
            start_ticks = int(handle.read().rsplit(")", 1)[1].split()[19])
        with open(uptime_path, encoding="ascii") as handle:
            uptime = float(handle.read().split()[0])
        return max(0.0, uptime - start_ticks / os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError):
        return None


def load_config(path=CONFIG_PATH):
    """The app's settings as nfleet renders them from node.json.j2: {"application": {...}}."""
    with open(path, encoding="utf-8") as handle:
        application = json.load(handle)["application"]
    if not isinstance(application, dict):
        raise ValueError("%s: application is not an object" % path)
    return application


def read_attach_state(data_dir=None):
    """What start.py recorded about attaching the project ({} when it has not tried yet).
    The file never holds the account key."""
    path = os.path.join(data_dir or boinccmd.DATA_DIR, ATTACH_STATE_FILE)
    try:
        with open(path, encoding="utf-8") as handle:
            state = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as err:
        return {"error": "cannot read %s: %s" % (ATTACH_STATE_FILE, err)}
    return state if isinstance(state, dict) else {}


def read_no_new_tasks_note(data_dir=None):
    """The note of the operator command no-new-tasks, or None when there is none. A note that
    cannot be read is none: the project's "no new tasks" is then on the attention list."""
    path = os.path.join(data_dir or boinccmd.DATA_DIR, NO_NEW_TASKS_FILE)
    try:
        with open(path, encoding="utf-8") as handle:
            note = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(note, dict) or not isinstance(note.get("set_at"), str):
        return None
    return note


def note_covers(note, project):
    projects = note.get("projects") if note else None
    return bool(note) and (not isinstance(projects, list) or project["master_url"] in projects)


def note_date(note):
    """2026-11-13T10:05:00Z -> 2026-11-13 10:05 UTC"""
    at = note.get("set_at", "")
    if len(at) >= 16 and at[10] == "T":
        return "%s %s UTC" % (at[:10], at[11:16])
    return at


def describe_tasks_left(tasks, url):
    """"4 tasks left (1 running, 1 ready to report)" for the tasks the client still holds for the
    project; "" when it holds none. A finished task stays on the client until it is reported."""
    mine = [task for task in tasks if task["project_url"] == url]
    if not mine:
        return ""
    running = sum(1 for task in mine if task["active_task_state"] == "EXECUTING")
    ready = sum(1 for task in mine if task["ready_to_report"])
    return "%d task%s left (%d running, %d ready to report)" % (len(mine), "" if len(mine) == 1 else "s", running, ready)


def describe_overdue(tasks, url, now):
    """(count, text) of the project's finished tasks still on the client past their report
    deadline: a client reports such a task at once, so one that stays means the project does not
    take the reports."""
    overdue = [task for task in tasks if task["project_url"] == url and task["ready_to_report"] and task["report_deadline"] < now]
    if not overdue:
        return 0, ""
    oldest = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(min(task["report_deadline"] for task in overdue)))
    return len(overdue), "%d finished task%s not reported before %s deadline (the first was due %s)" % (
        len(overdue), "" if len(overdue) == 1 else "s", "its" if len(overdue) == 1 else "their", oldest)


def client_record(cc_status, projects, account_key=""):
    """The source's own record for metrics.client_record, a payload: every field of each attached
    project as `boinccmd --get_project_status` printed it (text for text, under the client's own
    field names), and the client's status and modes as `--get_cc_status` printed them. Not in it:
    the project's GUI URLs, the task list (too large for a sample; the probe sends its counts)
    and the computer's description of --get_host_info. The client prints no account key; a field
    that held the app's key anyway would be left out."""
    key = str(account_key or "").strip()
    return {
        "project_status": [
            {name: value for name, value in project["printed"].items() if not (key and key in value)}
            for project in projects
        ],
        "cc_status": cc_status,
    }


def envelope(status, checks, metrics, components=None):
    out = {"ready": status == "ok", "status": status, "checks": checks, "metrics": metrics, "events": []}
    if components:
        out["components"] = components
    return out


def probe_error(message, checks):
    # With readiness rules in the manifest, nfleet takes the app's state from the checks and
    # reads the probe's own status only for a few words; "error" is the one that says the
    # probe failed.
    return envelope("error", checks, {"error": message})


def evaluate(config, attach_state, cc_status, projects, tasks, version, host_info=None, note=None, messages=(), now=None):
    """Turns what the client reported into the probe envelope. All inputs are already parsed;
    note is the note of the operator command no-new-tasks (None when there is none), messages the
    client's latest messages, now the time to hold report deadlines to (default: the clock)."""
    now = time.time() if now is None else now
    checks = {"configuration": True, "client_rpc": True, "project_attached": False, "project_account": False}
    warnings = []
    attention = []

    project_url = str(config.get("project_url") or "").strip()
    account_key = str(config.get("account_key") or "").strip()
    if not projects and not (project_url and account_key):
        checks["configuration"] = False
        missing = [name for name, value in (("application.project_url", project_url), ("application.account_key", account_key)) if not value]
        warnings.append("not attached to a BOINC project: set %s for this app" % " and ".join(missing))

    checks["project_attached"] = bool(projects)
    # A project fills in the user's name and cross-project ID with its first answer to this
    # computer. Until then the account key has not been accepted.
    accepted = [project for project in projects if project["user_name"] or project["cross_project_id"]]
    checks["project_account"] = bool(projects) and len(accepted) == len(projects)
    if projects and not checks["project_account"]:
        warnings.append(
            "the project has not accepted this computer yet; if this stays for more than a few minutes, "
            "the account key is wrong or the project cannot be reached (set a new key with 'nfleet app secret set', "
            "push it with 'nfleet update app', and run 'nfleet app command <app-id> reattach-project --execute')"
        )
    if not projects and checks["configuration"]:
        attach_error = str(attach_state.get("error") or "").strip()
        if attach_error:
            # A project the client will not add is a setting to correct. nfleet reads a false
            # "configuration" check as degraded; any other false check would read as connecting.
            checks["configuration"] = False
            attention.append("attaching the project failed: %s" % attach_error)
        else:
            warnings.append("waiting for the client to attach %s" % project_url)

    server_said = []
    overdue_total = 0
    for project in projects:
        label = project["name"] or project["master_url"]
        replied_at, notices = boinccmd.server_notices(messages, project["name"])
        for notice in notices:
            server_said.append(notice if len(projects) == 1 else "%s: %s" % (label, notice))
            if notice.startswith(ACCOUNT_KEY_REFUSED):
                # The key is a setting to correct: nfleet reads a false "configuration" check as
                # degraded, where a false project_account alone would read as connecting.
                checks["configuration"] = False
                checks["project_account"] = False
                refused_app_id = (note or {}).get("app_id") or "<app-id>"
                attention.append(
                    "the project %s refused the account key this client is attached with (its reply at %s client time: \"%s\"); "
                    "set the new key with 'nfleet app secret set %s application.account_key', push it with "
                    "'nfleet update app %s --execute', then run 'nfleet app command %s reattach-project --execute'"
                    % (label, replied_at, notice, refused_app_id, refused_app_id, refused_app_id))
            else:
                warnings.append("the project %s says: %s" % (label, notice))
        overdue, overdue_text = describe_overdue(tasks, project["master_url"], now)
        overdue_total += overdue
        if overdue:
            attention.append("%s: %s; the project does not take the client's reports" % (label, overdue_text))
        if project["rpc_failures"]:
            warnings.append("the last %d request%s to the project %s failed; the client tries again later"
                            % (project["rpc_failures"], "" if project["rpc_failures"] == 1 else "s", label))
        if project["ended"]:
            attention.append("the project %s has ended" % label)
        if project["suspended"]:
            attention.append("the project %s is suspended; resume it with: boinccmd --project %s resume" % (label, project["master_url"]))
        app_id = (note or {}).get("app_id") or "<app-id>"
        allow = "nfleet app command %s allow-new-tasks --execute" % app_id
        if project["no_new_work"] and note_covers(note, project):
            left = describe_tasks_left(tasks, project["master_url"]) or "no task is left: the app can be moved or archived"
            warnings.append("new tasks from %s were stopped on %s with 'nfleet app command %s no-new-tasks': %s; take new tasks again with: %s"
                            % (label, note_date(note), app_id, left, allow))
        elif project["no_new_work"]:
            attention.append("the project %s is set to no new tasks, and not with nfleet's no-new-tasks; take new tasks again with: %s" % (label, allow))
        elif note_covers(note, project):
            warnings.append("the project %s takes new tasks, but the note of no-new-tasks from %s is still in the data folder; %s removes it" % (label, note_date(note), allow))
    # A mode of "never" is set by hand. The client names the reason ("user request") only some
    # seconds after the mode changed, so the mode is what is read.
    cpu_reason = cc_status["cpu"]["suspend_reason"]
    if cc_status["cpu"]["mode"] == "never":
        attention.append("computing was switched off by hand (run mode never); switch it back with: boinccmd --set_run_mode auto")
    elif cpu_reason == SUSPEND_REASON_DISK:
        attention.append("computing is suspended: BOINC has used the disk space it may use; raise application.disk_gib or free space on the computer")
    if cc_status["network"]["mode"] == "never":
        attention.append("network use was switched off by hand (network mode never); switch it back with: boinccmd --set_network_mode auto")

    running, queued = boinccmd.count_tasks(tasks)
    metrics = {
        "tasks_running": running,
        "tasks_queued": queued,
        "tasks_completed_total": sum(project["jobs_succeeded"] for project in projects),
        "tasks_failed_total": sum(project["jobs_failed"] for project in projects),
        # The client prints credit with six decimals. One project (the type's case) is sent as
        # printed; the sum of several is held to the same six decimals.
        "credit_total": round(sum(project["host_total_credit"] for project in projects), 6),
        "credit_average": round(sum(project["host_expavg_credit"] for project in projects), 6),
        "tasks_to_report": sum(1 for task in tasks if task["ready_to_report"]),
        "tasks_report_overdue": overdue_total,
        "scheduler_rpc_failures": sum(project["rpc_failures"] for project in projects),
        "project": ", ".join(project["name"] or project["master_url"] for project in projects),
        # Sent on every run, also when empty or false: nfleet repeats a key a run leaves out.
        "suspend_reason": cpu_reason,
        # The server's notices in its latest reply, in its own words; empty when it said none.
        "server_message": "; ".join(server_said),
        "needs_attention": bool(attention),
        # The client's own record, unchanged (a payload: stored and shown as reported).
        "client_record": client_record(cc_status, projects, account_key),
    }
    if host_info is not None:
        # The CPUs the client works with: the limit nfleet-node told it last (limits.py), or the
        # app's own CPUs from start.py.
        metrics["usable_cpus"] = host_info["cpus"]
    text = "; ".join(attention + warnings)
    if text:
        metrics["probe_warning"] = text

    # The order of nfleet's readiness rules (manifest.yaml, telemetry.readiness): a false
    # configuration check, then the connecting checks, then needs_attention.
    if not checks["configuration"]:
        status = "degraded"
    elif not (checks["project_attached"] and checks["project_account"]):
        status = "connecting"
    elif attention:
        status = "degraded"
    else:
        status = "ok"
    components = [{"name": "boinc_client", "label": "BOINC client", "version": version}]
    return envelope(status, checks, metrics, components)


def client_down(err, age_seconds):
    """The client does not answer: starting in the container's first STARTING_SECONDS, and a
    state someone has to look at after that. nfleet's readiness rule for the client_rpc check
    says the same; a probe that kept saying "starting" would hold the app in STARTING for good."""
    checks = {"client_rpc": False}
    if age_seconds is not None and age_seconds < STARTING_SECONDS:
        return envelope("starting", checks, {"probe_warning": "the BOINC client does not answer yet: %s" % err})
    return envelope("degraded", checks, {"probe_warning": "the BOINC client does not answer: %s" % err})


def collect(run=None, age_seconds=container_age_seconds):
    run = run or boinccmd.run
    checks = {"client_rpc": False}
    try:
        config = load_config(CONFIG_PATH)
    except (OSError, ValueError, KeyError, TypeError) as err:
        return probe_error("cannot read the app's settings from %s: %s" % (CONFIG_PATH, err), {"configuration": False})
    try:
        cc_text = run("--get_cc_status")
    except boinccmd.ClientDown as err:
        return client_down(err, age_seconds())
    except boinccmd.CommandError as err:
        return probe_error(str(err), checks)
    checks["client_rpc"] = True
    try:
        cc_status = boinccmd.parse_cc_status(cc_text)
        projects = boinccmd.parse_projects(run("--get_project_status"))
        tasks = boinccmd.parse_tasks(run("--get_tasks"))
        version = boinccmd.parse_client_version(run("--client_version"))
        host_info = boinccmd.parse_host_info(run("--get_host_info"))
        newest = boinccmd.parse_message_count(run("--get_message_count"))
        messages = boinccmd.parse_messages(run("--get_messages", str(max(0, newest - MESSAGE_WINDOW))))
    except boinccmd.ClientDown as err:
        return client_down(err, age_seconds())
    except boinccmd.ShapeError as err:
        return probe_error("boinccmd printed a shape this probe does not know (%s)" % err, checks)
    except boinccmd.CommandError as err:
        return probe_error(str(err), checks)
    return evaluate(config, read_attach_state(), cc_status, projects, tasks, version, host_info, read_no_new_tasks_note(), messages)


def app_identity(data_dir=None):
    """Returns (identity, warning): the identity in IDENTITY_FILE, which this call writes when the
    data folder has none. The file is made under another name and linked into place, so two runs
    at the same time keep one identity and a crash never leaves a half-written one. A file that
    holds anything else is reported, not replaced: the identity is then ""."""
    data_dir = data_dir or boinccmd.DATA_DIR
    path = os.path.join(data_dir, IDENTITY_FILE)
    if not os.path.exists(path):
        tmp = "%s.%d.tmp" % (path, os.getpid())
        try:
            with open(tmp, "w", encoding="ascii") as handle:
                handle.write(os.urandom(16).hex() + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass
        except OSError as err:
            return "", "cannot write the app's identity to %s: %s" % (path, err)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            value = handle.read().strip()
    except OSError as err:
        return "", "cannot read the app's identity from %s: %s" % (path, err)
    if not IDENTITY_RE.match(value):
        return "", "%s does not hold an identity of 32 hex digits; nfleet reports no identity for this app until it does" % path
    return value, ""


def with_identity(result, data_dir=None):
    identity, warning = app_identity(data_dir)
    if identity:
        result["identity"] = identity
    if warning:
        metrics = result.setdefault("metrics", {})
        metrics["probe_warning"] = "; ".join(w for w in (metrics.get("probe_warning"), warning) if w)
    return result


def health():
    try:
        boinccmd.parse_cc_status(boinccmd.run("--get_cc_status"))
    except (boinccmd.ClientDown, boinccmd.CommandError, boinccmd.ShapeError) as err:
        print(err, file=sys.stderr)
        return 1
    return 0


def main(argv):
    if "--health" in argv[1:]:
        return health()
    try:
        result = collect()
    except Exception as err:  # the probe always prints its line
        result = probe_error("probe failed: %s: %s" % (type(err).__name__, err), {})
    try:
        result = with_identity(result)
    except Exception as err:  # the probe always prints its line
        result.setdefault("metrics", {})["probe_warning"] = "identity: %s: %s" % (type(err).__name__, err)
    print(json.dumps(result, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
