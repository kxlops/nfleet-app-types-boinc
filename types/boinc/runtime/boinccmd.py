"""Run the BOINC client's own command-line tool, boinccmd, and parse what it prints.

boinccmd has no machine-readable output. The parsers below follow the print functions of
BOINC 8.0.4 (lib/gui_rpc_client_print.cpp, the version in the pinned image) and are held to
captured output in tests/fixtures. A shape they do not know raises ShapeError: nothing here
turns a line it cannot read into a zero.

Standard library only: this file runs inside the app container and in the test runner.
"""
import os
import re
import subprocess
import time

DATA_DIR = os.environ.get("BOINC_DATA_DIR", "/var/lib/boinc")
BOINCCMD = os.environ.get("BOINCCMD", "boinccmd")
CALL_TIMEOUT_SECONDS = 6

# The fixed words boinccmd prints (lib/str_util.cpp). A word outside these sets is a shape
# this parser does not know.
RUN_MODES = {"always", "according to prefs", "never", "unknown"}
NETWORK_STATUSES = {
    "online", "need connection", "don't need connection", "reference site lookup pending", "unknown",
}
TASK_STATES = {
    "new", "downloading", "downloaded", "compute error", "uploading", "uploaded", "aborted",
    "upload failed", "unknown",
}
TASK_STATES_NOT_FINISHED = {"new", "downloading", "downloaded"}
ACTIVE_TASK_STATES = {
    "UNINITIALIZED", "EXECUTING", "SUSPENDED", "ABORT_PENDING", "EXITED", "WAS_SIGNALED",
    "EXIT_UNKNOWN", "ABORTED", "COULDNT_START", "QUIT_PENDING", "COPY_PENDING", "Unknown",
}

PROJECTS_HEADER = "======== Projects ========"
TASKS_HEADER = "======== Tasks ========"
_BLOCK_START = re.compile(r"^\d+\) -+$")
_FIELD = re.compile(r"^   ([^:]+): ?(.*)$")
_VERSION = re.compile(r"^Client version: (\d+\.\d+\.\d+)$")
_MESSAGE_COUNT = re.compile(r"^Greatest message sequence number: (\d+)$")
# One message of --get_messages (boinc_cmd.cpp): "<seqno>: <dd-Mon-yyyy hh:mm:ss> (<priority>)
# [<project name>] <body>". A body may run over more lines; those lines do not start this way.
_MESSAGE = re.compile(r"^(\d+): (\d\d-[A-Z][a-z]{2}-\d{4} \d\d:\d\d:\d\d) \(([^)]*)\) \[([^\]]*)\] ?(.*)$")
# The client's own words around a scheduler request (client/cs_scheduler.cpp): a reply the client
# could read, and the prefix it puts before what the server marked as a notice to the user.
SCHEDULER_REPLY_DONE = "Scheduler request completed"
SERVER_NOTICE_PREFIX = "Message from server: "
# The time format of a task's dates (time_to_string of RESULT::print, ctime without the newline),
# in the client's local time.
TASK_TIME_FORMAT = "%a %b %d %H:%M:%S %Y"


class ClientDown(Exception):
    """The client does not answer on its local RPC port."""


class CommandError(Exception):
    """boinccmd reached the client and the client refused or failed the request."""


class ShapeError(Exception):
    """boinccmd printed something this parser does not know."""


def _cut(text, limit=200):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def run(*args, timeout=CALL_TIMEOUT_SECONDS):
    """Runs boinccmd in the client's data folder, where it finds the RPC password by itself
    (gui_rpc_auth.cfg), and returns what it printed on stdout."""
    try:
        done = subprocess.run(
            [BOINCCMD, *args], cwd=DATA_DIR, capture_output=True, text=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        raise ClientDown("boinccmd %s got no answer within %d s" % (args[0], timeout))
    except OSError as err:
        raise CommandError("boinccmd could not be run: %s" % err)
    if done.returncode != 0:
        said = _cut(done.stderr or done.stdout or "exit code %d and no message" % done.returncode)
        # boinc_cmd.cpp: "can't connect to local host", exit code 1, before any request is sent.
        if "can't connect" in said:
            raise ClientDown(said)
        raise CommandError("boinccmd %s: %s" % (args[0], said))
    return done.stdout


def parse_client_version(text):
    """`boinccmd --client_version` prints one line: Client version: 8.0.4"""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    match = _VERSION.match(lines[0]) if len(lines) == 1 else None
    if not match:
        raise ShapeError("--client_version: expected one line 'Client version: N.N.N', got %r" % _cut(text))
    return match.group(1)


def parse_cc_status(text):
    """`boinccmd --get_cc_status`: one line for the network connection, then five lines each for
    CPU, GPU and Network (CC_STATUS::print). Returns
    {"network_status": str, "cpu"|"gpu"|"network": {"suspend_reason": str, "mode": str, "perm_mode": str}}
    where suspend_reason is "" while not suspended."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    prefix = "network connection status: "
    if not lines or not lines[0].startswith(prefix):
        raise ShapeError("--get_cc_status: the first line is not %r: %r" % (prefix.strip(), _cut(lines[0] if lines else "")))
    out = {"network_status": lines[0][len(prefix):]}
    if out["network_status"] not in NETWORK_STATUSES:
        raise ShapeError("--get_cc_status: unknown network connection status %r" % _cut(out["network_status"]))
    at = 1
    for name in ("CPU", "GPU", "Network"):
        block = lines[at:at + 5]
        if len(block) != 5 or block[0] != name + " status":
            raise ShapeError("--get_cc_status: expected the five lines of '%s status' at line %d, got %r" % (name, at + 1, _cut(block)))
        if block[1] == "not suspended":
            reason = ""
        elif block[1].startswith("suspended: ") and block[1][len("suspended: "):]:
            reason = block[1][len("suspended: "):]
        else:
            raise ShapeError("--get_cc_status: %s status: expected 'not suspended' or 'suspended: <reason>', got %r" % (name, _cut(block[1])))
        modes = {}
        for line, label in ((block[2], "current mode: "), (block[3], "perm mode: ")):
            if not line.startswith(label) or line[len(label):] not in RUN_MODES:
                raise ShapeError("--get_cc_status: %s status: expected '%s<mode>', got %r" % (name, label, _cut(line)))
            modes[label] = line[len(label):]
        if not block[4].startswith("perm becomes current in "):
            raise ShapeError("--get_cc_status: %s status: expected 'perm becomes current in N sec', got %r" % (name, _cut(block[4])))
        out[name.lower()] = {"suspend_reason": reason, "mode": modes["current mode: "], "perm_mode": modes["perm mode: "]}
        at += 5
    if at != len(lines):
        raise ShapeError("--get_cc_status: %d more lines than CPU, GPU and Network: %r" % (len(lines) - at, _cut(lines[at])))
    return out


def _blocks(text, header, what):
    """Splits a boinccmd list into its numbered blocks ("1) -----------") of lines."""
    lines = text.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines or lines[0].strip() != header:
        raise ShapeError("%s: the first line is not %r: %r" % (what, header, _cut(lines[0] if lines else "")))
    blocks = []
    for number, line in enumerate(lines[1:], start=2):
        if _BLOCK_START.match(line):
            blocks.append([])
        elif not line.strip():
            continue
        elif not blocks:
            raise ShapeError("%s: line %d comes before the first numbered entry: %r" % (what, number, _cut(line)))
        else:
            blocks[-1].append(line)
    return blocks


def _fields(lines, what, nested=()):
    """Reads the "   key: value" lines of one block. nested maps a heading line such as
    "GUI URL:" to the keys of the sub-entry that follows it; those are skipped."""
    fields = {}
    skipping = None
    for line in lines:
        if line in nested:
            skipping = nested[line]
            continue
        match = _FIELD.match(line)
        if not match:
            if skipping is not None:
                continue  # a description that runs over more than one line
            raise ShapeError("%s: a line that is not '   key: value': %r" % (what, _cut(line)))
        key, value = match.group(1), match.group(2).strip()
        if skipping is not None and key in skipping:
            continue
        skipping = None
        if key in fields:
            raise ShapeError("%s: the field %r is printed twice" % (what, key))
        fields[key] = value
    return fields


def _text(fields, key, what):
    if key not in fields:
        raise ShapeError("%s: no field %r" % (what, key))
    return fields[key]


def _yes_no(fields, key, what):
    value = _text(fields, key, what)
    if value not in ("yes", "no"):
        raise ShapeError("%s: %r is %r, expected yes or no" % (what, key, _cut(value)))
    return value == "yes"


def _number(fields, key, what, kind):
    value = _text(fields, key, what)
    try:
        number = kind(value)
    except ValueError:
        raise ShapeError("%s: %r is %r, expected a number" % (what, key, _cut(value)))
    if number != number or number in (float("inf"), float("-inf")) or number < 0:
        raise ShapeError("%s: %r is %r, expected a number that is not negative" % (what, key, _cut(value)))
    return number


def parse_projects(text):
    """`boinccmd --get_project_status` (PROJECTS::print, PROJECT::print). One dict per attached
    project; an empty list when the client is attached to none. "printed" holds every field of the
    project as the client printed it."""
    projects = []
    for index, lines in enumerate(_blocks(text, PROJECTS_HEADER, "--get_project_status"), start=1):
        what = "--get_project_status: project %d" % index
        fields = _fields(lines, what, nested={"GUI URL:": ("name", "description", "URL")})
        projects.append({
            "name": _text(fields, "name", what),
            "master_url": _text(fields, "master URL", what),
            "user_name": _text(fields, "user_name", what),
            "cross_project_id": _text(fields, "cross-project ID", what),
            "suspended": _yes_no(fields, "suspended via GUI", what),
            "no_new_work": _yes_no(fields, "don't request more work", what),
            "ended": _yes_no(fields, "ended", what),
            "jobs_succeeded": _number(fields, "jobs succeeded", what, int),
            "jobs_failed": _number(fields, "jobs failed", what, int),
            "host_total_credit": _number(fields, "host_total_credit", what, float),
            "host_expavg_credit": _number(fields, "host_expavg_credit", what, float),
            # Scheduler requests to the project that failed in a row (a reply resets it to 0).
            "rpc_failures": _number(fields, "nrpc_failures", what, int),
            # Every field of the project as printed, text for text: the source's own record. The
            # entries under "GUI URL:" (links to the project's site) are not part of it.
            "printed": dict(fields),
        })
        if not projects[-1]["master_url"]:
            raise ShapeError("%s: the master URL is empty" % what)
    return projects


def parse_tasks(text):
    """`boinccmd --get_tasks` (RESULTS::print, RESULT::print). One dict per task on the client."""
    tasks = []
    for index, lines in enumerate(_blocks(text, TASKS_HEADER, "--get_tasks"), start=1):
        what = "--get_tasks: task %d" % index
        fields = _fields(lines, what)
        task = {
            "name": _text(fields, "name", what),
            "project_url": _text(fields, "project URL", what),
            "state": _text(fields, "state", what),
            "active_task_state": _text(fields, "active_task_state", what),
            "ready_to_report": _yes_no(fields, "ready to report", what),
            "report_deadline": _task_time(fields, "report deadline", what),
        }
        if task["state"] not in TASK_STATES:
            raise ShapeError("%s: unknown state %r" % (what, _cut(task["state"])))
        if task["active_task_state"] not in ACTIVE_TASK_STATES:
            raise ShapeError("%s: unknown active_task_state %r" % (what, _cut(task["active_task_state"])))
        tasks.append(task)
    return tasks


def _task_time(fields, key, what):
    """A task's date as seconds since the epoch; the client prints it in its local time."""
    value = _text(fields, key, what)
    try:
        return time.mktime(time.strptime(value, TASK_TIME_FORMAT))
    except (ValueError, OverflowError):
        raise ShapeError("%s: %r is %r, expected a date such as 'Fri Nov 20 12:47:56 2026'" % (what, key, _cut(value)))


def parse_message_count(text):
    """`boinccmd --get_message_count` prints one line: Greatest message sequence number: 212"""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    match = _MESSAGE_COUNT.match(lines[0]) if len(lines) == 1 else None
    if not match:
        raise ShapeError("--get_message_count: expected 'Greatest message sequence number: N', got %r" % _cut(text))
    return int(match.group(1))


def parse_messages(text):
    """`boinccmd --get_messages <seqno>`: the client's message log after that number, oldest
    first. One dict per message: seqno, time (as printed, the client's local time), priority,
    project (the project's name, "" for the client's own) and body."""
    messages = []
    for line in text.splitlines():
        match = _MESSAGE.match(line)
        if match:
            seqno, at, priority, project, body = match.groups()
            messages.append({"seqno": int(seqno), "time": at, "priority": priority, "project": project, "body": body.strip()})
        elif not line.strip():
            continue
        elif messages:
            messages[-1]["body"] = (messages[-1]["body"] + " " + line.strip()).strip()
        else:
            raise ShapeError("--get_messages: a line before the first message: %r" % _cut(line))
    return messages


def server_notices(messages, project_name):
    """What the project's server said to the user in its latest reply the client read: the
    "Message from server: " bodies logged after the project's last "Scheduler request completed".
    Returns (time of that reply as printed, [notices]); (None, []) when the messages hold no reply
    of the project (the client restarted since, or the reply is older than the messages asked for).
    """
    if not project_name:
        return None, []
    mine = [message for message in messages if message["project"] == project_name]
    last = max((index for index, message in enumerate(mine) if message["body"].startswith(SCHEDULER_REPLY_DONE)), default=None)
    if last is None:
        return None, []
    notices = [message["body"][len(SERVER_NOTICE_PREFIX):].strip() for message in mine[last + 1:]
               if message["body"].startswith(SERVER_NOTICE_PREFIX)]
    return mine[last]["time"], [_cut(notice, 300) for notice in notices if notice]


def count_tasks(tasks):
    """(running, queued): tasks the client is executing now, and tasks it holds that are not
    finished and not executing (downloading, waiting for a CPU, or suspended)."""
    running = sum(1 for task in tasks if task["active_task_state"] == "EXECUTING")
    queued = sum(
        1 for task in tasks
        if task["state"] in TASK_STATES_NOT_FINISHED and task["active_task_state"] != "EXECUTING"
    )
    return running, queued


def parse_host_info(text):
    """`boinccmd --get_host_info` (HOST_INFO::print). Returns {"cpus": int}: the number of CPUs the
    client works with, which is the ncpus of cc_config.xml when that is set."""
    fields = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        key, sep, value = line.strip().partition(": ")
        if not sep and line.strip().endswith(":"):
            key, value = line.strip()[:-1], ""
        elif not sep:
            continue  # the lines of a GPU's description
        fields.setdefault(key, value.strip())
    if "#CPUS" not in fields:
        raise ShapeError("--get_host_info: no line '#CPUS: N': %r" % _cut(text))
    try:
        cpus = int(fields["#CPUS"])
    except ValueError:
        raise ShapeError("--get_host_info: #CPUS is %r, expected a whole number" % _cut(fields["#CPUS"]))
    if cpus < 1:
        raise ShapeError("--get_host_info: #CPUS is %d, expected 1 or more" % cpus)
    return {"cpus": cpus}
