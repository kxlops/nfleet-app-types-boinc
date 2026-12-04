#!/usr/bin/env python3
"""Container entrypoint of the boinc type.

1. Writes the client's configuration into its data folder from the app's settings:
   the number of CPUs it may use, the memory and disk it may use, and no GPU.
2. Starts a small helper that attaches the client to the project of the app's settings, once,
   when the data folder has no project yet.
3. Replaces itself with the BOINC client, so the client is the container's main process.

The client sees the whole computer, not the container's limits: without step 1 it would start
one task per CPU of the computer and plan for all of its memory.
"""
import json
import math
import os
import secrets
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import boinccmd  # noqa: E402
from probe import ATTACH_STATE_FILE, CONFIG_PATH, load_config  # noqa: E402

CLIENT = os.environ.get("BOINC_CLIENT", "/usr/bin/boinc")
RPC_PASSWORD_FILE = "gui_rpc_auth.cfg"
# Share of the app's memory limit that BOINC tasks may use; the rest is for the client itself.
MEMORY_SHARE_FOR_TASKS = 0.9
RPC_WAIT_SECONDS = 120
ATTACH_RETRY_SECONDS = (60, 120, 300, 600)


def log(message):
    print("nfleet-boinc: %s" % message, flush=True)


def write_file(path, text, mode=0o644):
    """Writes through a temporary file so the client never reads half a file."""
    temporary = "%s.nfleet-tmp" % path
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(temporary, mode)
    os.replace(temporary, path)


def usable_cpus(cpus):
    """BOINC runs whole tasks: half a CPU still runs one task, 2.5 CPUs run three."""
    return max(1, math.ceil(float(cpus) - 1e-9))


def host_memory_bytes(meminfo_path="/proc/meminfo"):
    """The memory size the client measures: the computer's, also inside a container."""
    with open(meminfo_path, encoding="ascii") as handle:
        for line in handle:
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    raise ValueError("%s has no MemTotal line" % meminfo_path)


def memory_percent(memory_limit_bytes, host_bytes):
    """BOINC takes its memory limit as a percentage of the computer's memory. Returns the
    percentage that equals MEMORY_SHARE_FOR_TASKS of the app's limit."""
    if memory_limit_bytes <= 0 or host_bytes <= 0:
        raise ValueError("memory limit %r and host memory %r must be positive" % (memory_limit_bytes, host_bytes))
    return min(100.0, round(memory_limit_bytes * MEMORY_SHARE_FOR_TASKS / host_bytes * 100, 4))


def cc_config_xml(ncpus):
    return (
        "<cc_config>\n"
        "  <log_flags>\n"
        "    <task>1</task>\n"
        "    <file_xfer>1</file_xfer>\n"
        "    <sched_ops>1</sched_ops>\n"
        "  </log_flags>\n"
        "  <options>\n"
        "    <ncpus>%d</ncpus>\n"
        "    <no_gpus>1</no_gpus>\n"
        "  </options>\n"
        "</cc_config>\n" % ncpus
    )


def global_prefs_override_xml(disk_gib, ram_percent):
    # nfleet decides when and how much this app may compute (its CPU limit and the schedule of
    # the computer it runs on), so BOINC's own "computer in use" rules are switched off.
    return (
        "<global_preferences>\n"
        "  <run_on_batteries>1</run_on_batteries>\n"
        "  <run_if_user_active>1</run_if_user_active>\n"
        "  <suspend_cpu_usage>0</suspend_cpu_usage>\n"
        "  <cpu_usage_limit>100</cpu_usage_limit>\n"
        "  <max_ncpus_pct>100</max_ncpus_pct>\n"
        "  <disk_max_used_gb>%s</disk_max_used_gb>\n"
        "  <disk_max_used_pct>100</disk_max_used_pct>\n"
        "  <disk_min_free_gb>1</disk_min_free_gb>\n"
        "  <ram_max_used_busy_pct>%s</ram_max_used_busy_pct>\n"
        "  <ram_max_used_idle_pct>%s</ram_max_used_idle_pct>\n"
        "</global_preferences>\n" % (disk_gib, ram_percent, ram_percent)
    )


def write_client_config(config, data_dir, host_bytes):
    ncpus = usable_cpus(config["cpus"])
    ram_percent = memory_percent(int(config["memory_bytes"]), host_bytes)
    disk_gib = int(config["disk_gib"])
    if disk_gib < 1:
        raise ValueError("disk_gib is %r, expected 1 or more" % config["disk_gib"])
    write_file(os.path.join(data_dir, "cc_config.xml"), cc_config_xml(ncpus))
    write_file(os.path.join(data_dir, "global_prefs_override.xml"), global_prefs_override_xml(disk_gib, ram_percent))
    password_path = os.path.join(data_dir, RPC_PASSWORD_FILE)
    if not os.path.exists(password_path) or os.path.getsize(password_path) < 16:
        # The client's RPC port listens inside the container only. The password is the client's
        # own guard on it; boinccmd reads it from this file.
        write_file(password_path, secrets.token_hex(16) + "\n", mode=0o600)
    return ncpus, ram_percent, disk_gib


def record_attach(data_dir, **state):
    state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    write_file(os.path.join(data_dir, ATTACH_STATE_FILE), json.dumps(state, sort_keys=True) + "\n")


def attach_once(project_url, account_key, run=boinccmd.run):
    """Asks the client to attach the project. Returns "" when the project is attached afterwards,
    otherwise why not. The account key is an argument of the short-lived boinccmd process and is
    in no message this function returns."""
    try:
        if boinccmd.parse_projects(run("--get_project_status")):
            return ""
        run("--project_attach", project_url, account_key, timeout=30)
        if boinccmd.parse_projects(run("--get_project_status")):
            return ""
    except boinccmd.ClientDown as err:
        return "the client does not answer: %s" % err
    except (boinccmd.CommandError, boinccmd.ShapeError) as err:
        return str(err).replace(account_key, "<account key>")
    return (
        "the client did not add the project %s; its log says why "
        "(an invalid URL, for example): docker logs <app id>" % project_url
    )


def attach_helper(config, data_dir, sleep=time.sleep, run=boinccmd.run):
    """Runs beside the client until the data folder has a project. A data folder that already
    has one is left as it is: the app keeps the project and identity it was first attached with."""
    project_url = str(config.get("project_url") or "").strip()
    account_key = str(config.get("account_key") or "").strip()
    deadline = time.monotonic() + RPC_WAIT_SECONDS
    while True:
        try:
            projects = boinccmd.parse_projects(run("--get_project_status"))
            break
        except (boinccmd.ClientDown, boinccmd.CommandError, boinccmd.ShapeError) as err:
            if time.monotonic() > deadline:
                record_attach(data_dir, attached=False, error="the client did not answer within %d s: %s" % (RPC_WAIT_SECONDS, err))
                log("attach: giving up, the client did not answer: %s" % err)
                return 1
            sleep(2)
    if projects:
        log("attach: already attached to %s" % ", ".join(project["master_url"] for project in projects))
        record_attach(data_dir, attached=True, error="")
        return 0
    if not (project_url and account_key):
        log("attach: no project_url and account_key in the app's settings; the client stays unattached")
        record_attach(data_dir, attached=False, error="")
        return 0
    attempt = 0
    while True:
        log("attach: asking the client to attach %s" % project_url)
        error = attach_once(project_url, account_key, run=run)
        record_attach(data_dir, attached=not error, error=error)
        if not error:
            log("attach: attached to %s" % project_url)
            return 0
        wait = ATTACH_RETRY_SECONDS[min(attempt, len(ATTACH_RETRY_SECONDS) - 1)]
        log("attach: %s; next try in %d s" % (error, wait))
        attempt += 1
        sleep(wait)


def spawn_detached(function):
    """Runs function in a process of its own that outlives the exec below. The double fork hands
    it to the container's init, so the client never has a child it does not know."""
    pid = os.fork()
    if pid:
        os.waitpid(pid, 0)
        return
    try:
        os.setsid()
        if os.fork() == 0:
            code = 1
            try:
                code = function()
            except Exception as err:  # the helper never takes the client down
                log("attach: helper failed: %s: %s" % (type(err).__name__, err))
            finally:
                os._exit(code)
    finally:
        os._exit(0)


def main():
    data_dir = boinccmd.DATA_DIR
    os.chdir(data_dir)
    config = load_config(CONFIG_PATH)
    ncpus, ram_percent, disk_gib = write_client_config(config, data_dir, host_memory_bytes())
    log("client may use %d CPUs, %s%% of the computer's memory for tasks and %d GiB of disk" % (ncpus, ram_percent, disk_gib))
    spawn_detached(lambda: attach_helper(config, data_dir))
    sys.stdout.flush()
    os.execv(CLIENT, [CLIENT, "--dir", data_dir, "--no_gpus"])


if __name__ == "__main__":
    main()
