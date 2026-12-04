#!/usr/bin/env python3
"""The limits command of the boinc type (deployment.limits_cmd).

nfleet-node runs it inside the container when the container has started and whenever its CPU or
memory limit changes, for example when the computer's in-use window halves the CPUs. Docker
changes the container's limits without telling the program inside, and the BOINC client counts
CPUs only when it starts: without this it would go on running one task per CPU it was started
with. nfleet-node tells the limits in the environment:

  NFLEET_PROFILE        spare_capacity or in_use
  NFLEET_CPUS           the CPU limit (NFLEET_CPUS_SCOPE "app": the container's own, "pool": the
                        host pool's, shared with the other apps of the pool)
  NFLEET_MEMORY_BYTES   the memory limit, 0 for none (NFLEET_MEMORY_SCOPE "app", "pool" or "none")

The command writes the client's configuration as start.py does, with those figures, and asks the
running client to read it again (`boinccmd --read_cc_config` and `--read_global_prefs_override`).
In BOINC 8.0.4 both make the client count its usable CPUs anew (CLIENT_STATE::set_n_usable_cpus,
called from handle_read_cc_config and read_global_prefs) and schedule again. A task above the new
count is preempted: one that has checkpointed is quit and resumes from its checkpoint when a CPU
is free again (the type does not set leave_apps_in_memory), one that never checkpointed is
suspended in memory. The client is not restarted.

Exit code 0 when the client took the new figures over, 1 when it did not; nfleet-node then tries
again with its next pass.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import boinccmd  # noqa: E402
import start  # noqa: E402
from probe import CONFIG_PATH, load_config  # noqa: E402

# How long the command waits for a client that does not answer yet (the container has just
# started). nfleet-node waits 30 s for the whole run.
RPC_WAIT_SECONDS = 20


def told_limits(env):
    """(cpus, memory_bytes) from nfleet-node's variables; ValueError when they are not there."""
    try:
        cpus = float(env["NFLEET_CPUS"])
        memory = int(env["NFLEET_MEMORY_BYTES"])
    except KeyError as err:
        raise ValueError("nfleet-node did not set %s" % err)
    except ValueError:
        raise ValueError("NFLEET_CPUS=%r and NFLEET_MEMORY_BYTES=%r are not numbers" % (env.get("NFLEET_CPUS"), env.get("NFLEET_MEMORY_BYTES")))
    if cpus <= 0 or memory < 0:
        raise ValueError("NFLEET_CPUS=%r and NFLEET_MEMORY_BYTES=%r must be positive" % (env.get("NFLEET_CPUS"), env.get("NFLEET_MEMORY_BYTES")))
    return cpus, memory


def write_limits(config, data_dir, host_bytes, cpus, memory):
    """Writes cc_config.xml and global_prefs_override.xml for the told figures. A memory limit of 0
    (none) keeps the memory of the app's settings."""
    ncpus = start.usable_cpus(cpus)
    if memory <= 0:
        memory = int(config["memory_bytes"])
    ram_percent = start.memory_percent(memory, host_bytes)
    disk_gib = int(config["disk_gib"])
    start.write_file(os.path.join(data_dir, "cc_config.xml"), start.cc_config_xml(ncpus))
    start.write_file(os.path.join(data_dir, "global_prefs_override.xml"), start.global_prefs_override_xml(disk_gib, ram_percent))
    return ncpus, ram_percent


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


def main(env=None, run=None, sleep=time.sleep, data_dir=None, host_bytes=None, config_path=CONFIG_PATH):
    env = os.environ if env is None else env
    run = run or boinccmd.run
    data_dir = data_dir or boinccmd.DATA_DIR
    try:
        cpus, memory = told_limits(env)
        config = load_config(config_path)
        ncpus, ram_percent = write_limits(config, data_dir, host_bytes or start.host_memory_bytes(), cpus, memory)
        wait_for_client(run, sleep)
        run("--read_cc_config")
        run("--read_global_prefs_override")
    except (ValueError, KeyError, OSError, boinccmd.ClientDown, boinccmd.CommandError, boinccmd.ShapeError) as err:
        print("nfleet-boinc limits: the client did not take the new limits over: %s" % err, file=sys.stderr)
        return 1
    scope = env.get("NFLEET_CPUS_SCOPE", "app")
    print("nfleet-boinc limits: profile %s: the client may use %d CPUs (limit %s, %s) and %s%% of the computer's memory for tasks"
          % (env.get("NFLEET_PROFILE", ""), ncpus, env["NFLEET_CPUS"], "shared by the pool" if scope == "pool" else "the app's own", ram_percent))
    return 0


if __name__ == "__main__":
    sys.exit(main())
