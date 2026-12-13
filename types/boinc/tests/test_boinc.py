#!/usr/bin/env python3
"""Tests of the boinc type: the boinccmd parser against captured output, the probe's statuses,
the entrypoint's configuration and attach steps, and the package's own consistency.

Run from this folder: python3 -B test_boinc.py (make test does). Standard library plus PyYAML.
fixtures/README.md says which fixtures were captured from a real client and which are not.
"""
import ast
import json
import os
import re
import stat
import sys
import tempfile
import unittest

import yaml

# The client prints task dates in its local time; in the container that is UTC.
os.environ["TZ"] = "UTC"
import time  # noqa: E402
time.tzset()

HERE = os.path.dirname(os.path.abspath(__file__))
PACKAGE = os.path.dirname(HERE)
FIXTURES = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(PACKAGE, "runtime"))

import boinccmd  # noqa: E402
import probe  # noqa: E402
import start  # noqa: E402


def fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
        return handle.read()


def manifest():
    with open(os.path.join(PACKAGE, "manifest.yaml"), encoding="utf-8") as handle:
        return yaml.safe_load(handle)


CONFIGURED = {"project_url": "https://boinc.example.org/example/", "account_key": "1_0123456789abcdef0123456789abcdef",
              "disk_gib": 10, "cpus": 2, "memory_bytes": 2147483648}
UNCONFIGURED = dict(CONFIGURED, project_url="", account_key="")
# Before the report deadlines of unverified-tasks.txt (2026-11-19): 2026-11-13 00:00 UTC.
NOW = 1794528000
# The capture of an attached client whose account key the project refused: 2026-12-03 21:42 UTC.
REFUSED_AT = 1796334159
REFUSED = dict(projects="captured-project_status-account_key_refused.txt", tasks="captured-tasks-ready_to_report.txt",
               messages="captured-messages-account_key_refused.txt", now=REFUSED_AT)


def evaluate(config=CONFIGURED, attach_state=None, cc="captured-cc_status.txt",
             projects="unverified-project_status-attached.txt", tasks="unverified-tasks.txt", host_info="captured-host_info.txt",
             note=None, no_new_work=False, messages=None, now=NOW):
    project_text = fixture(projects)
    if no_new_work:
        project_text = project_text.replace("don't request more work: no", "don't request more work: yes")
    return probe.evaluate(
        config, attach_state or {}, boinccmd.parse_cc_status(fixture(cc)),
        boinccmd.parse_projects(project_text), boinccmd.parse_tasks(fixture(tasks)), "8.0.4",
        boinccmd.parse_host_info(fixture(host_info)) if host_info else None, note,
        boinccmd.parse_messages(fixture(messages)) if messages else [], now,
    )


def fake_run(answers):
    """A stand-in for boinccmd.run: answers maps a command to its output or to an exception."""
    calls = []

    def run(*args, timeout=None):
        calls.append(args)
        answer = answers[args[0]]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    run.calls = calls
    return run


class CapturedOutput(unittest.TestCase):
    """What a real client printed."""

    def test_cc_status(self):
        status = boinccmd.parse_cc_status(fixture("captured-cc_status.txt"))
        self.assertEqual(status["network_status"], "don't need connection")
        for part in ("cpu", "gpu", "network"):
            self.assertEqual(status[part], {"suspend_reason": "", "mode": "according to prefs", "perm_mode": "according to prefs"})

    def test_run_mode_never_is_seen_before_and_after_the_client_names_the_reason(self):
        first = boinccmd.parse_cc_status(fixture("captured-cc_status-run_mode_never-first_seconds.txt"))
        later = boinccmd.parse_cc_status(fixture("captured-cc_status-run_mode_never.txt"))
        self.assertEqual((first["cpu"]["mode"], first["cpu"]["suspend_reason"]), ("never", ""))
        self.assertEqual((later["cpu"]["mode"], later["cpu"]["suspend_reason"]), ("never", "user request"))
        for name in ("captured-cc_status-run_mode_never-first_seconds.txt", "captured-cc_status-run_mode_never.txt"):
            out = evaluate(cc=name)
            self.assertEqual(out["status"], "degraded", name)
            self.assertIs(out["metrics"]["needs_attention"], True)
            self.assertIn("run mode never", out["metrics"]["probe_warning"])

    def test_network_mode_never(self):
        status = boinccmd.parse_cc_status(fixture("captured-cc_status-network_mode_never.txt"))
        self.assertEqual(status["network"]["mode"], "never")
        out = evaluate(cc="captured-cc_status-network_mode_never.txt")
        self.assertEqual(out["status"], "degraded")
        self.assertIn("network mode never", out["metrics"]["probe_warning"])

    def test_a_client_with_no_project_and_no_task(self):
        self.assertEqual(boinccmd.parse_projects(fixture("captured-project_status-none.txt")), [])
        self.assertEqual(boinccmd.parse_tasks(fixture("captured-tasks-none.txt")), [])

    def test_client_version(self):
        self.assertEqual(boinccmd.parse_client_version(fixture("captured-client_version.txt")), "8.0.4")

    def test_the_usage_text_lists_every_command_the_scripts_use(self):
        usage = fixture("captured-usage.txt")
        for command in ("--client_version", "--get_cc_status", "--get_project_status", "--get_tasks", "--project_attach URL auth",
                        "--set_run_mode mode duration", "--set_network_mode mode duration", "--project URL op"):
            self.assertIn(" " + command, usage)
        for op in ("resume", "allowmorework", "nomorework", "update"):
            self.assertRegex(usage, r"op = .*\b%s\b" % op)

    def test_the_client_measures_the_computer_not_the_container(self):
        # The capture container had one CPU and 512 MiB. The client reported the CPU count
        # start.py configured (ncpus) and the memory of the whole computer, which is why
        # start.py turns the app's memory limit into a percentage of /proc/meminfo's MemTotal.
        info = fixture("captured-host_info.txt")
        self.assertIn("  #CPUS: 1\n", info)
        mem = float(re.search(r"mem size: ([0-9.]+)", info).group(1))
        self.assertGreater(mem, 60 * 1024 ** 3)
        self.assertEqual(start.memory_percent(536870912, int(mem)), 0.718)

    def test_the_probe_line_of_the_capture_client(self):
        with open(os.path.join(FIXTURES, "captured-probe.json"), encoding="utf-8") as handle:
            captured = json.load(handle)
        captured.pop("_note")
        # The capture was taken before the probe asked for --get_host_info and the messages,
        # before boinc 0.1.6 added the four metrics below (all zero or empty without a project),
        # before boinc 0.2.0 added the client's own record, and before boinc 0.3.0 added the
        # component's upstream release source.
        out = evaluate(config=UNCONFIGURED, projects="captured-project_status-none.txt", tasks="captured-tasks-none.txt", host_info=None)
        self.assertEqual(out["components"][0].pop("source"), probe.RELEASES_SOURCE)
        record = out["metrics"].pop("client_record")
        self.assertEqual(record["project_status"], [])
        self.assertEqual(record["cc_status"], boinccmd.parse_cc_status(fixture("captured-cc_status.txt")))
        added = {key: out["metrics"].pop(key) for key in ("tasks_to_report", "tasks_report_overdue", "scheduler_rpc_failures", "server_message")}
        self.assertEqual(added, {"tasks_to_report": 0, "tasks_report_overdue": 0, "scheduler_rpc_failures": 0, "server_message": ""})
        self.assertEqual(out, captured)
        # probe-boinc.json is the same line without the reserved probe_warning (see its _note).
        with open(os.path.join(FIXTURES, "probe-boinc.json"), encoding="utf-8") as handle:
            for_pack = json.load(handle)
        for_pack.pop("_note")
        self.assertEqual(captured["metrics"].pop("probe_warning")[:14], "not attached t")
        self.assertEqual(for_pack, captured)
        self.assertEqual(out["status"], "degraded")
        self.assertIs(out["checks"]["configuration"], False)


class CommandErrors(unittest.TestCase):
    """boinccmd's real stderr lines and exit code, replayed by a stand-in program."""

    def run_with(self, script):
        with tempfile.TemporaryDirectory() as tmp:
            program = os.path.join(tmp, "boinccmd")
            with open(program, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\n" + script)
            os.chmod(program, 0o755)
            old = boinccmd.BOINCCMD, boinccmd.DATA_DIR
            boinccmd.BOINCCMD, boinccmd.DATA_DIR = program, tmp
            try:
                return boinccmd.run("--get_cc_status", timeout=1)
            finally:
                boinccmd.BOINCCMD, boinccmd.DATA_DIR = old

    def test_cannot_connect_is_client_down(self):
        with self.assertRaises(boinccmd.ClientDown) as caught:
            self.run_with("cat %s >&2\nexit 1\n" % os.path.join(FIXTURES, "captured-stderr-cannot_connect.txt"))
        self.assertIn("can't connect to localhost", str(caught.exception))

    def test_authorization_failure_is_a_command_error(self):
        with self.assertRaises(boinccmd.CommandError) as caught:
            self.run_with("cat %s >&2\nexit 1\n" % os.path.join(FIXTURES, "captured-stderr-authorization_failure.txt"))
        self.assertIn("Authorization failure: -155", str(caught.exception))

    def test_no_answer_in_time_is_client_down(self):
        with self.assertRaises(boinccmd.ClientDown) as caught:
            self.run_with("sleep 5\n")
        self.assertIn("no answer within 1 s", str(caught.exception))

    def test_output_is_returned_and_run_in_the_data_folder(self):
        self.assertRegex(self.run_with("pwd\n"), r"^/.+\n$")

    def test_a_missing_program_is_a_command_error(self):
        old = boinccmd.BOINCCMD
        boinccmd.BOINCCMD = "/nonexistent/boinccmd"
        try:
            with self.assertRaises(boinccmd.CommandError):
                boinccmd.run("--get_cc_status")
        finally:
            boinccmd.BOINCCMD = old


class UnverifiedOutput(unittest.TestCase):
    """Output of an attached client, written from BOINC's print functions (not captured)."""

    def test_an_attached_project(self):
        projects = boinccmd.parse_projects(fixture("unverified-project_status-attached.txt"))
        printed = projects[0].pop("printed")
        self.assertEqual(projects, [{
            "name": "Example@Home", "master_url": "https://boinc.example.org/example/", "user_name": "nfleet operator",
            "cross_project_id": "0123456789abcdef0123456789abcdef", "suspended": False, "no_new_work": False, "ended": False,
            "jobs_succeeded": 42, "jobs_failed": 3, "host_total_credit": 1234.56, "host_expavg_credit": 78.9, "rpc_failures": 0,
        }])
        # The record beside them: every field as printed, text for text, without the GUI URLs.
        self.assertEqual(printed["host_total_credit"], "1234.560000")
        self.assertEqual(printed["last RPC"], "Thu Nov 12 05:40:11 2026")
        self.assertEqual(printed["disk usage"], "512.25MB")
        self.assertEqual(printed["elapsed time"], "123456.789000")
        self.assertEqual(len(printed), 25)
        self.assertNotIn("URL", printed)
        self.assertNotIn("description", printed)

    def test_a_project_that_has_not_answered_yet(self):
        project = boinccmd.parse_projects(fixture("unverified-project_status-not_accepted.txt"))[0]
        self.assertEqual((project["name"], project["user_name"], project["cross_project_id"]), ("", "", ""))

    def test_tasks_are_counted_by_what_the_client_says_they_do(self):
        tasks = boinccmd.parse_tasks(fixture("unverified-tasks.txt"))
        self.assertEqual([task["active_task_state"] for task in tasks], ["EXECUTING", "UNINITIALIZED", "UNINITIALIZED", "UNINITIALIZED"])
        self.assertEqual([task["state"] for task in tasks], ["downloaded", "downloaded", "downloading", "uploaded"])
        # One runs, two wait; the uploaded one is finished and counts as neither.
        self.assertEqual(boinccmd.count_tasks(tasks), (1, 2))

    def test_the_probe_line_of_an_attached_client(self):
        with open(os.path.join(FIXTURES, "probe-boinc-attached.json"), encoding="utf-8") as handle:
            expected = json.load(handle)
        self.assertIn("NOT captured", expected.pop("_note"))
        out = evaluate()
        self.assertEqual(out, expected)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["metrics"]["tasks_running"], 1)
        self.assertEqual(out["metrics"]["tasks_queued"], 2)
        self.assertEqual(out["metrics"]["tasks_completed_total"], 42)
        self.assertEqual(out["metrics"]["tasks_failed_total"], 3)
        self.assertEqual(out["metrics"]["credit_total"], 1234.56)
        self.assertEqual(out["metrics"]["credit_average"], 78.9)
        self.assertEqual(out["metrics"]["project"], "Example@Home")
        self.assertNotIn("probe_warning", out["metrics"])


class ProjectReplies(unittest.TestCase):
    """A client attached to a project that no longer takes its account key: captured 2026-12-03."""

    def test_the_captured_project_tasks_and_messages(self):
        project = boinccmd.parse_projects(fixture("captured-project_status-account_key_refused.txt"))[0]
        self.assertEqual((project["name"], project["user_name"], project["rpc_failures"], project["jobs_succeeded"]),
                         ("NumberFields@home", "example_user", 0, 106))
        tasks = boinccmd.parse_tasks(fixture("captured-tasks-ready_to_report.txt"))
        self.assertEqual(len(tasks), 85)
        self.assertTrue(all(task["ready_to_report"] and task["state"] == "uploaded" for task in tasks))
        self.assertEqual(tasks[0]["report_deadline"], 1795178876)  # Fri Nov 20 12:47:56 2026 UTC
        self.assertEqual(boinccmd.parse_message_count(fixture("captured-message_count.txt")), 212)
        messages = boinccmd.parse_messages(fixture("captured-messages-account_key_refused.txt"))
        self.assertEqual([m["seqno"] for m in messages], list(range(151, 213)))
        self.assertEqual(messages[-2]["priority"], "user notification")
        self.assertEqual(messages[0]["project"], "")

    def test_the_latest_reply_is_what_counts(self):
        messages = boinccmd.parse_messages(fixture("captured-messages-account_key_refused.txt"))
        refused = ["Invalid or missing account key. To fix, remove and add this project."]
        self.assertEqual(boinccmd.server_notices(messages, "NumberFields@home"), ("03-Dec-2026 21:12:19", refused))
        # Up to the reply of 14:11 the server said nothing as a notice (a "low" line is not one).
        early = [m for m in messages if m["seqno"] <= 170]
        self.assertEqual(boinccmd.server_notices(early, "NumberFields@home"), ("03-Dec-2026 14:11:53", []))
        # A request sent after the last reply does not clear it.
        self.assertEqual(boinccmd.server_notices([m for m in messages if m["seqno"] <= 209], "NumberFields@home")[1], refused)
        # No reply in the messages (a client restarted since), another project, or no name.
        self.assertEqual(boinccmd.server_notices([m for m in messages if m["seqno"] < 165], "NumberFields@home"), (None, []))
        self.assertEqual(boinccmd.server_notices(messages, "Example@Home"), (None, []))
        self.assertEqual(boinccmd.server_notices(messages, ""), (None, []))

    def test_a_refused_account_key_and_overdue_reports_are_degraded(self):
        out = evaluate(**REFUSED)
        self.assertEqual(out["status"], "degraded")
        self.assertIs(out["ready"], False)
        self.assertEqual(out["checks"], {"configuration": False, "client_rpc": True, "project_attached": True, "project_account": False})
        metrics = out["metrics"]
        self.assertEqual((metrics["tasks_to_report"], metrics["tasks_report_overdue"], metrics["scheduler_rpc_failures"]), (85, 85, 0))
        self.assertEqual(metrics["server_message"], "Invalid or missing account key. To fix, remove and add this project.")
        self.assertIs(metrics["needs_attention"], True)
        warning = metrics["probe_warning"]
        self.assertIn("the project NumberFields@home refused the account key this client is attached with", warning)
        self.assertIn("reattach-project --execute", warning)
        self.assertIn("03-Dec-2026 21:12:19", warning)
        self.assertIn("85 finished tasks not reported before their deadline (the first was due 2026-11-20 12:47 UTC)", warning)
        self.assertNotIn("has not accepted this computer yet", warning)
        self.assertNotIn(CONFIGURED["account_key"], json.dumps(out))

    def test_overdue_reports_alone_are_degraded(self):
        # The same client without the server's words (a restart cleared the messages).
        out = evaluate(**dict(REFUSED, messages=None))
        self.assertEqual(out["status"], "degraded")
        self.assertIs(out["checks"]["configuration"], True)
        self.assertEqual((out["metrics"]["tasks_report_overdue"], out["metrics"]["server_message"]), (85, ""))
        self.assertIs(out["metrics"]["needs_attention"], True)
        # Before the deadlines the same tasks are only waiting to be reported.
        early = evaluate(**dict(REFUSED, messages=None, now=1795178876 - 60))
        self.assertEqual(early["status"], "ok")
        self.assertEqual((early["metrics"]["tasks_to_report"], early["metrics"]["tasks_report_overdue"]), (85, 0))

    def test_another_server_notice_and_failed_requests_are_warnings(self):
        text = fixture("captured-messages-account_key_refused.txt").replace(
            "Message from server: Invalid or missing account key.  To fix, remove and add this project.",
            "Message from server: Your app version is out of date")
        projects = fixture("unverified-project_status-attached.txt").replace("nrpc_failures: 0", "nrpc_failures: 3")
        out = probe.evaluate(CONFIGURED, {}, boinccmd.parse_cc_status(fixture("captured-cc_status.txt")),
                             boinccmd.parse_projects(projects), boinccmd.parse_tasks(fixture("unverified-tasks.txt")), "8.0.4",
                             None, None, boinccmd.parse_messages(text.replace("NumberFields@home", "Example@Home")), NOW)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["metrics"]["server_message"], "Your app version is out of date")
        self.assertEqual(out["metrics"]["scheduler_rpc_failures"], 3)
        self.assertIn("the project Example@Home says: Your app version is out of date", out["metrics"]["probe_warning"])
        self.assertIn("the last 3 requests to the project Example@Home failed", out["metrics"]["probe_warning"])

    def test_unknown_shapes(self):
        for text in ("Greatest message sequence number: x", "", "212\n213"):
            with self.assertRaises(boinccmd.ShapeError):
                boinccmd.parse_message_count(text)
        with self.assertRaises(boinccmd.ShapeError):
            boinccmd.parse_messages("not a message\n1: 03-Dec-2026 00:10:29 (low) [] hello")
        # A body over more lines is one message.
        self.assertEqual(boinccmd.parse_messages("1: 03-Dec-2026 00:10:29 (user notification) [P] Message from server: a\nb\n")[0]["body"],
                         "Message from server: a b")
        tasks = fixture("unverified-tasks.txt").replace("report deadline: Thu Nov 19 03:10:00 2026", "report deadline: soon", 1)
        with self.assertRaises(boinccmd.ShapeError):
            boinccmd.parse_tasks(tasks)


class UnknownShapes(unittest.TestCase):
    """A shape the parser does not know is an error, never a zero."""

    def assert_shape_error(self, parse, text, needle):
        with self.assertRaises(boinccmd.ShapeError) as caught:
            parse(text)
        self.assertIn(needle, str(caught.exception))

    def test_cc_status(self):
        good = fixture("captured-cc_status.txt")
        self.assert_shape_error(boinccmd.parse_cc_status, "", "first line")
        self.assert_shape_error(boinccmd.parse_cc_status, good.replace("network connection status", "network"), "first line")
        self.assert_shape_error(boinccmd.parse_cc_status, good.replace("don't need connection", "half connected"), "unknown network connection status")
        self.assert_shape_error(boinccmd.parse_cc_status, good.replace("GPU status", "Coprocessor status"), "'GPU status'")
        self.assert_shape_error(boinccmd.parse_cc_status, good.replace("    not suspended", "    paused", 1), "expected 'not suspended'")
        self.assert_shape_error(boinccmd.parse_cc_status, good.replace("current mode: according to prefs", "current mode: sometimes", 1), "current mode")
        self.assert_shape_error(boinccmd.parse_cc_status, good + "Disk status\n    not suspended\n", "more lines")
        self.assert_shape_error(boinccmd.parse_cc_status, "\n".join(good.splitlines()[:-1]) + "\n", "five lines of 'Network status'")

    def test_projects(self):
        good = fixture("unverified-project_status-attached.txt")
        self.assert_shape_error(boinccmd.parse_projects, "", "first line")
        self.assert_shape_error(boinccmd.parse_projects, good.replace("======== Projects ========", "== Projects =="), "first line")
        self.assert_shape_error(boinccmd.parse_projects, good.replace("1) -----------\n", ""), "before the first numbered entry")
        self.assert_shape_error(boinccmd.parse_projects, good.replace("   jobs succeeded: 42\n", ""), "no field 'jobs succeeded'")
        self.assert_shape_error(boinccmd.parse_projects, good.replace("jobs succeeded: 42", "jobs succeeded: many"), "expected a number")
        self.assert_shape_error(boinccmd.parse_projects, good.replace("jobs failed: 3", "jobs failed: -3"), "not negative")
        self.assert_shape_error(boinccmd.parse_projects, good.replace("host_total_credit: 1234.560000", "host_total_credit: nan"), "not negative")
        self.assert_shape_error(boinccmd.parse_projects, good.replace("suspended via GUI: no", "suspended via GUI: maybe"), "expected yes or no")
        self.assert_shape_error(boinccmd.parse_projects, good.replace("   ended: no\n", "   ended: no\n   ended: no\n"), "printed twice")
        self.assert_shape_error(boinccmd.parse_projects, good.replace("   ended: no\n", "ended no\n"), "not '   key: value'")
        self.assert_shape_error(boinccmd.parse_projects, good.replace("master URL: https://boinc.example.org/example/", "master URL: "), "master URL is empty")

    def test_tasks(self):
        good = fixture("unverified-tasks.txt")
        self.assert_shape_error(boinccmd.parse_tasks, good.replace("======== Tasks ========", "Tasks"), "first line")
        self.assert_shape_error(boinccmd.parse_tasks, good.replace("active_task_state: EXECUTING", "active_task_state: RUNNING"), "unknown active_task_state")
        self.assert_shape_error(boinccmd.parse_tasks, good.replace("   state: downloading", "   state: fetching"), "unknown state")
        self.assert_shape_error(boinccmd.parse_tasks, good.replace("   active_task_state: EXECUTING\n", ""), "no field 'active_task_state'")
        self.assert_shape_error(boinccmd.parse_tasks, good.replace("ready to report: yes", "ready to report: 1"), "expected yes or no")

    def test_client_version(self):
        self.assert_shape_error(boinccmd.parse_client_version, "", "expected one line")
        self.assert_shape_error(boinccmd.parse_client_version, "Client version: eight\n", "expected one line")

    def test_the_probe_reports_an_unknown_shape_as_its_own_error_without_numbers(self):
        answers = {
            "--get_cc_status": fixture("captured-cc_status.txt"),
            "--get_project_status": fixture("unverified-project_status-attached.txt").replace("   jobs succeeded: 42\n", ""),
            "--get_tasks": fixture("unverified-tasks.txt"),
            "--client_version": fixture("captured-client_version.txt"),
        }
        with config_file(CONFIGURED):
            out = probe.collect(run=fake_run(answers), age_seconds=lambda: 5000)
        self.assertEqual(out["status"], "error")
        self.assertIs(out["ready"], False)
        self.assertEqual(list(out["metrics"]), ["error"])
        self.assertIn("a shape this probe does not know", out["metrics"]["error"])
        self.assertIn("no field 'jobs succeeded'", out["metrics"]["error"])
        self.assertEqual(out["checks"], {"client_rpc": True})


class HostInfo(unittest.TestCase):
    def test_the_cpu_count_of_the_capture_client(self):
        self.assertEqual(boinccmd.parse_host_info(fixture("captured-host_info.txt")), {"cpus": 1})

    def test_unknown_shapes(self):
        info = fixture("captured-host_info.txt")
        for text, said in ((info.replace("  #CPUS: 1\n", ""), "no line '#CPUS: N'"),
                           (info.replace("#CPUS: 1", "#CPUS: one"), "expected a whole number"),
                           (info.replace("#CPUS: 1", "#CPUS: 0"), "expected 1 or more")):
            with self.assertRaises(boinccmd.ShapeError) as caught:
                boinccmd.parse_host_info(text)
            self.assertIn(said, str(caught.exception))


class Limits(unittest.TestCase):
    """limits.py, the command nfleet-node runs when the container's limits change."""

    def run_limits(self, env, answers, config=CONFIGURED):
        import limits
        with tempfile.TemporaryDirectory() as tmp, config_file(config) as path:
            run = fake_run(answers)
            out_err = []
            old_stderr, old_stdout = sys.stderr, sys.stdout
            import io
            sys.stderr, sys.stdout = io.StringIO(), io.StringIO()
            try:
                code = limits.main(env=env, run=run, sleep=lambda s: None, data_dir=tmp, host_bytes=8 * 1024 ** 3, config_path=path)
                out_err = [sys.stdout.getvalue(), sys.stderr.getvalue()]
            finally:
                sys.stderr, sys.stdout = old_stderr, old_stdout
            files = {}
            for name in ("cc_config.xml", "global_prefs_override.xml"):
                if os.path.exists(os.path.join(tmp, name)):
                    with open(os.path.join(tmp, name), encoding="utf-8") as handle:
                        files[name] = handle.read()
            return code, run.calls, files, out_err

    ANSWERS = {"--get_cc_status": fixture("captured-cc_status.txt"), "--read_cc_config": "", "--read_global_prefs_override": ""}
    IN_USE = {"NFLEET_PROFILE": "in_use", "NFLEET_CPUS": "1", "NFLEET_CPUS_SCOPE": "app", "NFLEET_MEMORY_BYTES": "2147483648", "NFLEET_MEMORY_SCOPE": "app"}

    def test_the_client_is_told_the_new_count_without_a_restart(self):
        code, calls, files, (out, err) = self.run_limits(self.IN_USE, dict(self.ANSWERS))
        self.assertEqual(code, 0, err)
        self.assertIn("<ncpus>1</ncpus>", files["cc_config.xml"])
        self.assertIn("<ram_max_used_busy_pct>22.5</ram_max_used_busy_pct>", files["global_prefs_override.xml"])
        self.assertIn("<disk_max_used_gb>10</disk_max_used_gb>", files["global_prefs_override.xml"])
        self.assertEqual([call[0] for call in calls], ["--get_cc_status", "--read_cc_config", "--read_global_prefs_override"])
        self.assertIn("profile in_use: the client may use 1 CPUs (limit 1, the app's own)", out)

    def test_a_pool_limit_is_used_and_said_to_be_shared(self):
        env = dict(self.IN_USE, NFLEET_CPUS="3.5", NFLEET_CPUS_SCOPE="pool", NFLEET_MEMORY_BYTES="0", NFLEET_MEMORY_SCOPE="none")
        code, _, files, (out, _) = self.run_limits(env, dict(self.ANSWERS))
        self.assertEqual(code, 0)
        self.assertIn("<ncpus>4</ncpus>", files["cc_config.xml"])
        # No memory limit: the memory of the app's settings (2 GiB of 8).
        self.assertIn("<ram_max_used_busy_pct>22.5</ram_max_used_busy_pct>", files["global_prefs_override.xml"])
        self.assertIn("shared by the pool", out)

    def test_a_client_that_does_not_answer_is_a_failed_run(self):
        answers = dict(self.ANSWERS, **{"--get_cc_status": boinccmd.ClientDown("can't connect to local host")})
        import limits
        old = limits.RPC_WAIT_SECONDS
        limits.RPC_WAIT_SECONDS = 0
        try:
            code, calls, _, (_, err) = self.run_limits(self.IN_USE, answers)
        finally:
            limits.RPC_WAIT_SECONDS = old
        self.assertEqual(code, 1)
        self.assertIn("the client did not take the new limits over", err)
        self.assertNotIn(("--read_cc_config",), calls)

    def test_missing_or_wrong_variables_change_nothing(self):
        for env in ({}, dict(self.IN_USE, NFLEET_CPUS="two"), dict(self.IN_USE, NFLEET_CPUS="0")):
            code, calls, files, _ = self.run_limits(env, dict(self.ANSWERS))
            self.assertEqual((code, calls, files), (1, [], {}), env)

    def test_a_refused_read_is_a_failed_run(self):
        answers = dict(self.ANSWERS, **{"--read_cc_config": boinccmd.CommandError("boinccmd --read_cc_config: Operation failed")})
        code, _, _, (_, err) = self.run_limits(self.IN_USE, answers)
        self.assertEqual(code, 1)
        self.assertIn("Operation failed", err)

    def test_the_manifest_names_it(self):
        m = manifest()
        self.assertEqual(m["deployment"]["limits_cmd"], ["python3", "/managed/limits.py"])
        self.assertIn("limits.py", m["deployment"]["runtime_files"])
        self.assertNotIn("limits.py", m["deployment"]["start_files"])
        usage = fixture("captured-usage.txt")
        for command in ("--read_cc_config", "--read_global_prefs_override", "--get_host_info"):
            self.assertIn(" " + command, usage)


class OperatorCommands(unittest.TestCase):
    """commands.py, the operator commands, and what the probe shows after each."""

    URL = "https://boinc.example.org/example/"
    NOW = __import__("datetime").datetime(2026, 11, 13, 10, 5, 0, tzinfo=__import__("datetime").timezone.utc)

    def run_command(self, argv, answers, data_dir, env=None, config_path=None):
        import commands
        import io
        run = fake_run(answers)
        old_stderr, old_stdout = sys.stderr, sys.stdout
        sys.stderr, sys.stdout = io.StringIO(), io.StringIO()
        try:
            code = commands.main(argv=["commands.py"] + argv, env={"NFLEET_APP_ID": "boinc-0001"} if env is None else env,
                                 run=run, sleep=lambda s: None, data_dir=data_dir, now=self.NOW,
                                 config_path=config_path)
            out, err = sys.stdout.getvalue(), sys.stderr.getvalue()
        finally:
            sys.stderr, sys.stdout = old_stderr, old_stdout
        return code, run.calls, out, err

    def answers(self, no_new_work=False, tasks="unverified-tasks.txt"):
        projects = fixture("unverified-project_status-attached.txt")
        if no_new_work:
            projects = projects.replace("don't request more work: no", "don't request more work: yes")
        return {"--get_cc_status": fixture("captured-cc_status.txt"), "--get_project_status": projects,
                "--project": "", "--get_tasks": fixture(tasks)}

    def test_the_manifest_declares_the_three(self):
        import commands
        m = manifest()
        self.assertEqual(sorted(m["operator_commands"]), sorted(commands.COMMANDS))
        for name, entry in m["operator_commands"].items():
            self.assertEqual(entry["cmd"], ["python3", "/managed/commands.py", name])
            self.assertRegex(name, r"^[a-z](-?[a-z0-9])*$")
            self.assertTrue(entry["description"].strip() and "\n" not in entry["description"])
        self.assertIn("commands.py", m["deployment"]["runtime_files"])
        self.assertNotIn("commands.py", m["deployment"]["start_files"])

    def test_update_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, calls, out, err = self.run_command(["update-project"], self.answers(), tmp)
            self.assertEqual(code, 0, err)
            self.assertEqual(calls, [("--get_cc_status",), ("--get_project_status",), ("--project", self.URL, "update"), ("--get_tasks",)])
            self.assertIn("Example@Home: the client reports its finished tasks and asks for new work now; 4 tasks left (1 running, 1 ready to report).", out)
            self.assertEqual(os.listdir(tmp), [])
        # The probe after it: as before, ok.
        after = evaluate()
        self.assertEqual(after["status"], "ok")
        self.assertNotIn("probe_warning", after["metrics"])

    def test_no_new_tasks_leaves_the_note_and_the_probe_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, calls, out, err = self.run_command(["no-new-tasks"], self.answers(), tmp)
            self.assertEqual(code, 0, err)
            self.assertIn(("--project", self.URL, "nomorework"), calls)
            self.assertIn("Example@Home: the client takes no new tasks; it finishes and reports what it has: 4 tasks left (1 running, 1 ready to report).", out)
            self.assertIn("nfleet app command boinc-0001 allow-new-tasks --execute", out)
            note = probe.read_no_new_tasks_note(tmp)
            self.assertEqual(note, {"set_at": "2026-11-13T10:05:00Z", "app_id": "boinc-0001", "projects": [self.URL]})
        after = evaluate(note=note, no_new_work=True)
        self.assertEqual(after["status"], "ok")
        self.assertIs(after["metrics"]["needs_attention"], False)
        self.assertEqual(after["metrics"]["probe_warning"],
                         "new tasks from Example@Home were stopped on 2026-11-13 10:05 UTC with 'nfleet app command boinc-0001 no-new-tasks': "
                         "4 tasks left (1 running, 1 ready to report); take new tasks again with: nfleet app command boinc-0001 allow-new-tasks --execute")
        # When the last task is reported, the warning says the app can go.
        empty = evaluate(note=note, no_new_work=True, tasks="captured-tasks-none.txt")
        self.assertEqual(empty["status"], "ok")
        self.assertIn("no task is left: the app can be moved or archived", empty["metrics"]["probe_warning"])

    def test_no_new_tasks_with_none_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, out, _ = self.run_command(["no-new-tasks"], self.answers(tasks="captured-tasks-none.txt"), tmp)
            self.assertEqual(code, 0)
            self.assertIn("the client takes no new tasks, and no task is left: the app can be moved or archived", out)

    def test_allow_new_tasks_removes_the_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_command(["no-new-tasks"], self.answers(), tmp)
            code, calls, out, err = self.run_command(["allow-new-tasks"], self.answers(no_new_work=True), tmp)
            self.assertEqual(code, 0, err)
            self.assertIn(("--project", self.URL, "allowmorework"), calls)
            self.assertIn("Example@Home: the client takes new tasks again; 4 tasks left (1 running, 1 ready to report).", out)
            self.assertIsNone(probe.read_no_new_tasks_note(tmp))
            self.assertEqual(os.listdir(tmp), [])
        after = evaluate()
        self.assertEqual(after["status"], "ok")
        self.assertNotIn("probe_warning", after["metrics"])

    def test_without_the_note_no_new_tasks_stays_on_the_attention_list(self):
        for note in (None, {"set_at": "2026-11-13T10:05:00Z", "app_id": "boinc-0001", "projects": ["https://other.example.org/"]}):
            out = evaluate(note=note, no_new_work=True)
            self.assertEqual(out["status"], "degraded")
            self.assertIs(out["metrics"]["needs_attention"], True)
            self.assertIn("is set to no new tasks, and not with nfleet's no-new-tasks; take new tasks again with: nfleet app command", out["metrics"]["probe_warning"])
            self.assertNotIn("boinccmd --project", out["metrics"]["probe_warning"])

    def test_a_note_left_behind_is_said(self):
        note = {"set_at": "2026-11-13T10:05:00Z", "app_id": "boinc-0001", "projects": [self.URL]}
        out = evaluate(note=note)
        self.assertEqual(out["status"], "ok")
        self.assertIn("takes new tasks, but the note of no-new-tasks from 2026-11-13 10:05 UTC is still in the data folder", out["metrics"]["probe_warning"])

    def test_an_unreadable_note_is_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            for text in ("{", "[]", '{"app_id": "x"}'):
                with open(os.path.join(tmp, probe.NO_NEW_TASKS_FILE), "w", encoding="utf-8") as handle:
                    handle.write(text)
                self.assertIsNone(probe.read_no_new_tasks_note(tmp), text)

    def test_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            import commands
            old = commands.RPC_WAIT_SECONDS
            commands.RPC_WAIT_SECONDS = 0
            try:
                down = dict(self.answers(), **{"--get_cc_status": boinccmd.ClientDown("can't connect to local host")})
                code, _, _, err = self.run_command(["no-new-tasks"], down, tmp)
            finally:
                commands.RPC_WAIT_SECONDS = old
            self.assertEqual(code, 1)
            self.assertIn("the client did not do it", err)
            refused = dict(self.answers(), **{"--project": boinccmd.CommandError("boinccmd --project: Operation failed")})
            code, _, _, err = self.run_command(["no-new-tasks"], refused, tmp)
            self.assertEqual(code, 1)
            self.assertEqual(os.listdir(tmp), [], "no note when the client refused")
            none = dict(self.answers(), **{"--get_project_status": fixture("captured-project_status-none.txt")})
            code, calls, _, err = self.run_command(["update-project"], none, tmp)
            self.assertEqual(code, 2)
            self.assertIn("attached to no project", err)
            self.assertNotIn("--project", [c[0] for c in calls])
            for argv in ([], ["nope"], ["update-project", "extra"]):
                code, calls, _, _ = self.run_command(argv, self.answers(), tmp)
                self.assertEqual((code, calls), (2, []), argv)

    def test_reattach_project_detaches_clears_note_and_attaches_new_key(self):
        with tempfile.TemporaryDirectory() as tmp, config_file(CONFIGURED) as cfg:
            # Leave a no-new-tasks note behind to confirm reattach removes it.
            self.run_command(["no-new-tasks"], self.answers(), tmp)
            self.assertIsNotNone(probe.read_no_new_tasks_note(tmp))
            answers = dict(self.answers(), **{"--project_attach": ""})
            code, calls, out, err = self.run_command(["reattach-project"], answers, tmp, config_path=cfg)
            self.assertEqual(code, 0, err)
            self.assertEqual(calls, [
                ("--get_cc_status",),
                ("--get_project_status",),
                ("--project", self.URL, "detach"),
                ("--project_attach", CONFIGURED["project_url"], CONFIGURED["account_key"]),
                ("--get_project_status",),
            ])
            self.assertIn("Detached Example@Home and re-attached " + CONFIGURED["project_url"], out)
            self.assertNotIn(CONFIGURED["account_key"], out + err)
            self.assertIsNone(probe.read_no_new_tasks_note(tmp))
            state = probe.read_attach_state(tmp)
            self.assertIs(state.get("attached"), True)
            self.assertEqual(state.get("error"), "")
            self.assertNotIn(CONFIGURED["account_key"], json.dumps(state))

    def test_reattach_project_when_unattached_attaches_directly(self):
        with tempfile.TemporaryDirectory() as tmp, config_file(CONFIGURED) as cfg:
            answers = {
                "--get_cc_status": fixture("captured-cc_status.txt"),
                "--get_project_status": [fixture("captured-project_status-none.txt"), fixture("unverified-project_status-attached.txt")],
                "--project_attach": "",
            }
            code, calls, out, err = self.run_command(["reattach-project"], answers, tmp, config_path=cfg)
            self.assertEqual(code, 0, err)
            self.assertNotIn("--project", [c[0] for c in calls])
            self.assertIn(("--project_attach", CONFIGURED["project_url"], CONFIGURED["account_key"]), calls)
            self.assertIn("Attached " + CONFIGURED["project_url"], out)
            self.assertNotIn(CONFIGURED["account_key"], out + err)

    def test_reattach_project_refuses_missing_settings_without_detaching(self):
        with tempfile.TemporaryDirectory() as tmp, config_file(dict(CONFIGURED, account_key="")) as cfg:
            code, calls, out, err = self.run_command(["reattach-project"], self.answers(), tmp, config_path=cfg)
            self.assertEqual(code, 2)
            self.assertEqual(calls, [])
            self.assertEqual(out, "")
            self.assertIn("application.account_key must be set", err)
            self.assertIn("nfleet app secret set boinc-0001 application.account_key", err)

    def test_reattach_project_scrubs_account_key_from_attach_error(self):
        key = CONFIGURED["account_key"]
        with tempfile.TemporaryDirectory() as tmp, config_file(CONFIGURED) as cfg:
            answers = dict(self.answers(), **{
                "--project_attach": boinccmd.CommandError("boinccmd --project_attach: refused %s" % key),
            })
            code, _, out, err = self.run_command(["reattach-project"], answers, tmp, config_path=cfg)
            self.assertEqual(code, 1)
            self.assertIn("<account key>", err)
            self.assertNotIn(key, out + err)
            state = probe.read_attach_state(tmp)
            self.assertIs(state.get("attached"), False)
            self.assertNotIn(key, json.dumps(state))


class config_file:
    """Points the probe at a node.json as nfleet writes it."""

    def __init__(self, application):
        self.application = application

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self.tmp.name, "node.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"node_id": "boinc-0001", "settings_sha256": "0" * 64, "application": self.application}, handle)
        self.old = probe.CONFIG_PATH
        probe.CONFIG_PATH = path
        return path

    def __exit__(self, *exc):
        probe.CONFIG_PATH = self.old
        self.tmp.cleanup()


class Statuses(unittest.TestCase):
    def test_no_project_and_no_settings_is_degraded_by_the_configuration_check(self):
        for config, named in ((UNCONFIGURED, "application.project_url and application.account_key"),
                              (dict(CONFIGURED, account_key=""), "set application.account_key for"),
                              (dict(CONFIGURED, project_url=""), "set application.project_url for")):
            out = evaluate(config=config, projects="captured-project_status-none.txt", tasks="captured-tasks-none.txt")
            self.assertEqual(out["status"], "degraded")
            self.assertIs(out["checks"]["configuration"], False)
            self.assertIn(named, out["metrics"]["probe_warning"])

    def test_waiting_for_the_attach_is_connecting(self):
        out = evaluate(projects="captured-project_status-none.txt", tasks="captured-tasks-none.txt")
        self.assertEqual(out["status"], "connecting")
        self.assertEqual(out["checks"], {"configuration": True, "client_rpc": True, "project_attached": False, "project_account": False})
        self.assertIs(out["metrics"]["needs_attention"], False)
        self.assertIn("waiting for the client to attach https://boinc.example.org/example/", out["metrics"]["probe_warning"])

    def test_a_refused_attach_is_degraded(self):
        out = evaluate(attach_state={"attached": False, "error": "the client did not add the project"},
                       projects="captured-project_status-none.txt", tasks="captured-tasks-none.txt")
        self.assertEqual(out["status"], "degraded")
        self.assertIs(out["checks"]["configuration"], False)
        self.assertIs(out["metrics"]["needs_attention"], True)
        self.assertIn("attaching the project failed: the client did not add the project", out["metrics"]["probe_warning"])

    def test_the_status_follows_the_order_of_the_readiness_rules(self):
        # A project that has not accepted the computer is connecting, also while something
        # needs attention: nfleet reads needs_attention only for an app whose checks all pass.
        out = evaluate(cc="captured-cc_status-run_mode_never.txt", projects="unverified-project_status-not_accepted.txt", tasks="captured-tasks-none.txt")
        self.assertEqual(out["status"], "connecting")
        self.assertIs(out["metrics"]["needs_attention"], True)
        self.assertIn("run mode never", out["metrics"]["probe_warning"])

    def test_a_project_that_has_not_accepted_the_computer_is_connecting(self):
        out = evaluate(projects="unverified-project_status-not_accepted.txt", tasks="captured-tasks-none.txt")
        self.assertEqual(out["status"], "connecting")
        self.assertIs(out["checks"]["project_attached"], True)
        self.assertIs(out["checks"]["project_account"], False)
        self.assertEqual(out["metrics"]["project"], "https://boinc.example.org/example/")
        self.assertIn("account key is wrong", out["metrics"]["probe_warning"])

    def test_an_attached_data_folder_needs_no_settings(self):
        out = evaluate(config=UNCONFIGURED)
        self.assertEqual(out["status"], "ok")
        self.assertIs(out["checks"]["configuration"], True)

    def test_states_someone_has_to_act_on_are_degraded(self):
        good = fixture("unverified-project_status-attached.txt")
        cc = boinccmd.parse_cc_status(fixture("captured-cc_status.txt"))
        tasks = boinccmd.parse_tasks(fixture("unverified-tasks.txt"))
        for change, said in ((("suspended via GUI: no", "suspended via GUI: yes"), "is suspended"),
                             (("don't request more work: no", "don't request more work: yes"), "no new tasks"),
                             (("ended: no", "ended: yes"), "has ended")):
            out = probe.evaluate(CONFIGURED, {}, cc, boinccmd.parse_projects(good.replace(*change)), tasks, "8.0.4", now=NOW)
            self.assertEqual(out["status"], "degraded", said)
            self.assertIs(out["metrics"]["needs_attention"], True)
            self.assertIn(said, out["metrics"]["probe_warning"])
            self.assertEqual(out["metrics"]["tasks_running"], 1)

    def test_out_of_disk_space_is_degraded_and_other_reasons_are_not(self):
        text = fixture("captured-cc_status.txt")
        for reason, status in (("need disk space - check preferences", "degraded"), ("CPU benchmarks in progress", "ok"), ("CPU is busy", "ok")):
            cc = boinccmd.parse_cc_status(text.replace("    not suspended", "    suspended: " + reason, 1))
            out = probe.evaluate(CONFIGURED, {}, cc, boinccmd.parse_projects(fixture("unverified-project_status-attached.txt")),
                                 boinccmd.parse_tasks(fixture("unverified-tasks.txt")), "8.0.4", now=NOW)
            self.assertEqual(out["status"], status, reason)
            self.assertEqual(out["metrics"]["suspend_reason"], reason)

    def test_keys_that_can_clear_are_sent_on_every_run(self):
        for out in (evaluate(), evaluate(config=UNCONFIGURED, projects="captured-project_status-none.txt", tasks="captured-tasks-none.txt")):
            for key in ("needs_attention", "suspend_reason", "project", "server_message", "tasks_report_overdue"):
                self.assertIn(key, out["metrics"])

    def test_a_client_that_does_not_answer(self):
        down = boinccmd.ClientDown("can't connect to local host")
        with config_file(CONFIGURED):
            young = probe.collect(run=fake_run({"--get_cc_status": down}), age_seconds=lambda: 30)
            old = probe.collect(run=fake_run({"--get_cc_status": down}), age_seconds=lambda: 121)
            unknown_age = probe.collect(run=fake_run({"--get_cc_status": down}), age_seconds=lambda: None)
            later = probe.collect(run=fake_run({"--get_cc_status": fixture("captured-cc_status.txt"), "--get_project_status": down}), age_seconds=lambda: 30)
        self.assertEqual(young["status"], "starting")
        self.assertEqual(young["checks"], {"client_rpc": False})
        self.assertEqual(list(young["metrics"]), ["probe_warning"])
        self.assertEqual(old["status"], "degraded")
        self.assertEqual(unknown_age["status"], "degraded")
        self.assertEqual(later["status"], "starting")
        self.assertEqual(later["checks"], {"client_rpc": False})

    def test_a_refused_request_and_unreadable_settings_are_probe_errors(self):
        refused = boinccmd.CommandError("boinccmd --get_cc_status: Authorization failure: -155")
        with config_file(CONFIGURED):
            out = probe.collect(run=fake_run({"--get_cc_status": refused}), age_seconds=lambda: 30)
        self.assertEqual((out["status"], out["metrics"]), ("error", {"error": "boinccmd --get_cc_status: Authorization failure: -155"}))
        old = probe.CONFIG_PATH
        probe.CONFIG_PATH = "/nonexistent/node.json"
        try:
            out = probe.collect(run=fake_run({}), age_seconds=lambda: 30)
        finally:
            probe.CONFIG_PATH = old
        self.assertEqual(out["status"], "error")
        self.assertIn("cannot read the app's settings", out["metrics"]["error"])

    def test_a_whole_run_through_collect(self):
        answers = {
            "--get_cc_status": fixture("captured-cc_status.txt"), "--get_project_status": fixture("unverified-project_status-attached.txt"),
            "--get_tasks": fixture("unverified-tasks.txt"), "--client_version": fixture("captured-client_version.txt"),
            "--get_host_info": fixture("captured-host_info.txt"),
            "--get_message_count": fixture("captured-message_count.txt"),
            "--get_messages": fixture("captured-messages-account_key_refused.txt").replace("NumberFields@home", "Example@Home"),
        }
        run = fake_run(answers)
        with tempfile.TemporaryDirectory() as tmp, config_file(CONFIGURED):
            out = probe.collect(run=run, age_seconds=lambda: 5000, release_fetch=None, release_cache=os.path.join(tmp, "release.json"))
        # The project's last reply refused the key (the capture, set to this project's name).
        self.assertEqual(out["status"], "degraded")
        self.assertIs(out["checks"]["configuration"], False)
        self.assertEqual(out["metrics"]["server_message"], "Invalid or missing account key. To fix, remove and add this project.")
        self.assertEqual(out["components"], [{"name": "boinc_client", "label": "BOINC client", "version": "8.0.4", "source": probe.RELEASES_SOURCE}])
        self.assertEqual([call[0] for call in run.calls], ["--get_cc_status", "--get_project_status", "--get_tasks", "--client_version", "--get_host_info",
                                                           "--get_message_count", "--get_messages"])
        # Only the last MESSAGE_WINDOW messages are asked for: 212 - 400 is below 0.
        self.assertEqual(run.calls[-1], ("--get_messages", "0"))
        self.assertEqual(out["metrics"]["usable_cpus"], 1)
        self.assertNotIn(CONFIGURED["account_key"], json.dumps(out))

    def test_container_age_is_read_from_proc(self):
        with tempfile.TemporaryDirectory() as tmp:
            stat_path, uptime_path = os.path.join(tmp, "stat"), os.path.join(tmp, "uptime")
            ticks = os.sysconf("SC_CLK_TCK")
            with open(stat_path, "w", encoding="ascii") as handle:
                # The line of the capture container's first process, with the start time set.
                handle.write("1 (docker-init) S 0 1 1 0 -1 4194560 1070 833 0 0 1 1 0 0 20 0 1 0 %d 1081344 92 18446744073709551615\n" % (1000 * ticks))
            with open(uptime_path, "w", encoding="ascii") as handle:
                handle.write("1102.50 7411649.69\n")
            self.assertAlmostEqual(probe.container_age_seconds(stat_path, uptime_path), 102.5)
            self.assertIsNone(probe.container_age_seconds(os.path.join(tmp, "missing"), uptime_path))
            with open(stat_path, "w", encoding="ascii") as handle:
                handle.write("garbage\n")
            self.assertIsNone(probe.container_age_seconds(stat_path, uptime_path))


class Identity(unittest.TestCase):
    """The app's identity: written once into the data folder by the first probe run, the same on
    every later run and wherever the data folder goes, and different for two apps made apart."""

    def test_written_once_and_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, warning = probe.app_identity(tmp)
            self.assertEqual(warning, "")
            self.assertRegex(first, r"^[0-9a-f]{32}$")
            self.assertEqual(probe.app_identity(tmp), (first, ""))
            self.assertEqual(sorted(os.listdir(tmp)), [probe.IDENTITY_FILE])

    def test_travels_with_the_data_folder_and_differs_between_apps(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b, tempfile.TemporaryDirectory() as restored:
            ident_a, _ = probe.app_identity(a)
            ident_b, _ = probe.app_identity(b)
            self.assertNotEqual(ident_a, ident_b)
            # A backup and its restore (or a move) carry the data folder, and the identity with it.
            with open(os.path.join(a, probe.IDENTITY_FILE), "rb") as src, open(os.path.join(restored, probe.IDENTITY_FILE), "wb") as dst:
                dst.write(src.read())
            self.assertEqual(probe.app_identity(restored), (ident_a, ""))

    def test_a_file_that_holds_something_else_is_reported_not_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, probe.IDENTITY_FILE)
            with open(path, "w", encoding="ascii") as handle:
                handle.write("not-an-identity\n")
            identity, warning = probe.app_identity(tmp)
            self.assertEqual(identity, "")
            self.assertIn("does not hold an identity of 32 hex digits", warning)
            with open(path, encoding="ascii") as handle:
                self.assertEqual(handle.read(), "not-an-identity\n")
            result = probe.with_identity(probe.envelope("ok", {}, {"probe_warning": "first"}), tmp)
            self.assertNotIn("identity", result)
            self.assertTrue(result["metrics"]["probe_warning"].startswith("first; "))

    def test_every_line_carries_it_also_when_the_client_is_down(self):
        with tempfile.TemporaryDirectory() as tmp:
            down = probe.with_identity(probe.probe_error("the client does not answer", {"client_rpc": False}), tmp)
            ok = probe.with_identity(probe.envelope("ok", {}, {}), tmp)
            self.assertRegex(down["identity"], r"^[0-9a-f]{32}$")
            self.assertEqual(down["identity"], ok["identity"])
            self.assertNotIn("probe_warning", ok["metrics"])

    def test_no_key_rule(self):
        # The identity guards the app; the key stays the app's name, as before.
        self.assertNotIn("identity_key", manifest())


class Entrypoint(unittest.TestCase):
    def test_cpus_and_memory(self):
        self.assertEqual([start.usable_cpus(value) for value in (0.25, 0.5, 1, 1.0, 1.5, 2, 2.5, 16)], [1, 1, 1, 1, 2, 2, 3, 16])
        self.assertEqual(start.memory_percent(2147483648, 8 * 1024 ** 3), 22.5)
        self.assertEqual(start.memory_percent(8 * 1024 ** 3, 4 * 1024 ** 3), 100.0)
        with self.assertRaises(ValueError):
            start.memory_percent(0, 1024)

    def test_meminfo(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "meminfo")
            with open(path, "w", encoding="ascii") as handle:
                handle.write("MemTotal:       65721412 kB\nMemFree:         1000000 kB\n")
            self.assertEqual(start.host_memory_bytes(path), 65721412 * 1024)
            with open(path, "w", encoding="ascii") as handle:
                handle.write("MemFree: 1 kB\n")
            with self.assertRaises(ValueError):
                start.host_memory_bytes(path)

    def test_the_client_configuration_is_what_the_capture_client_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = start.write_client_config({"cpus": 1, "memory_bytes": 536870912, "disk_gib": 10}, tmp, 67296800768)
            self.assertEqual(result, (1, 0.718, 10))
            with open(os.path.join(tmp, "cc_config.xml"), encoding="utf-8") as handle:
                cc_config = handle.read()
            with open(os.path.join(tmp, "global_prefs_override.xml"), encoding="utf-8") as handle:
                prefs = handle.read()
            # The capture client logged "Config: simulate 1 CPUs", "Config: don't use coprocessors",
            # "max memory usage: 0.45 GB" and "max disk usage: 10.00 GB" for exactly these files.
            self.assertIn("<ncpus>1</ncpus>", cc_config)
            self.assertIn("<no_gpus>1</no_gpus>", cc_config)
            self.assertIn("<disk_max_used_gb>10</disk_max_used_gb>", prefs)
            self.assertIn("<ram_max_used_busy_pct>0.718</ram_max_used_busy_pct>", prefs)
            self.assertIn("<ram_max_used_idle_pct>0.718</ram_max_used_idle_pct>", prefs)
            self.assertIn("<suspend_cpu_usage>0</suspend_cpu_usage>", prefs)
            password_path = os.path.join(tmp, "gui_rpc_auth.cfg")
            self.assertEqual(stat.S_IMODE(os.stat(password_path).st_mode), 0o600)
            with open(password_path, encoding="utf-8") as handle:
                password = handle.read()
            self.assertRegex(password, r"^[0-9a-f]{32}\n$")
            start.write_client_config({"cpus": 3.5, "memory_bytes": 536870912, "disk_gib": 20}, tmp, 67296800768)
            with open(password_path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), password, "the RPC password is written once")
            with open(os.path.join(tmp, "cc_config.xml"), encoding="utf-8") as handle:
                self.assertIn("<ncpus>4</ncpus>", handle.read())
            self.assertEqual([name for name in os.listdir(tmp) if name.endswith(".nfleet-tmp")], [])
            with self.assertRaises(ValueError):
                start.write_client_config({"cpus": 1, "memory_bytes": 536870912, "disk_gib": 0}, tmp, 67296800768)

    def attach(self, config, answers):
        logged, slept = [], []
        old_log = start.log
        start.log = logged.append
        run = fake_run(answers)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                code = start.attach_helper(config, tmp, sleep=slept.append, run=run)
                with open(os.path.join(tmp, probe.ATTACH_STATE_FILE), encoding="utf-8") as handle:
                    raw = handle.read()
                self.assertEqual(probe.read_attach_state(tmp), json.loads(raw))
        finally:
            start.log = old_log
        for text in [raw] + logged:
            self.assertNotIn(config["account_key"] or "no key", text)
        return code, json.loads(raw), run.calls, slept, logged

    def test_a_data_folder_with_a_project_is_left_as_it_is(self):
        code, state, calls, slept, _ = self.attach(CONFIGURED, {"--get_project_status": fixture("unverified-project_status-attached.txt")})
        self.assertEqual((code, state["attached"], state["error"]), (0, True, ""))
        self.assertEqual(calls, [("--get_project_status",)])

    def test_without_settings_nothing_is_attached(self):
        code, state, calls, _, logged = self.attach(UNCONFIGURED, {"--get_project_status": fixture("captured-project_status-none.txt")})
        self.assertEqual((code, state["attached"], state["error"]), (0, False, ""))
        self.assertEqual(calls, [("--get_project_status",)])
        self.assertIn("stays unattached", logged[-1])

    def test_a_new_data_folder_is_attached_once(self):
        none, attached = fixture("captured-project_status-none.txt"), fixture("unverified-project_status-not_accepted.txt")
        code, state, calls, slept, _ = self.attach(CONFIGURED, {"--get_project_status": [none, none, attached], "--project_attach": ""})
        self.assertEqual((code, state["attached"], state["error"]), (0, True, ""))
        self.assertEqual(calls.count(("--project_attach", CONFIGURED["project_url"], CONFIGURED["account_key"])), 1)
        self.assertEqual(slept, [])

    def test_a_refused_attach_is_recorded_and_tried_again(self):
        # The capture client answered --project_attach for an invalid URL with exit code 0 and
        # added no project; the only sign is the project list.
        none, attached = fixture("captured-project_status-none.txt"), fixture("unverified-project_status-not_accepted.txt")
        answers = {"--get_project_status": [none, none, none, none, attached], "--project_attach": ""}
        logged, slept, states = [], [], []

        def sleep(seconds):
            slept.append(seconds)
            states.append(probe.read_attach_state(tmp))

        old_log = start.log
        start.log = logged.append
        try:
            with tempfile.TemporaryDirectory() as tmp:
                code = start.attach_helper(CONFIGURED, tmp, sleep=sleep, run=fake_run(answers))
                final = probe.read_attach_state(tmp)
        finally:
            start.log = old_log
        self.assertEqual(code, 0)
        self.assertEqual(slept, [60])
        self.assertIs(states[0]["attached"], False)
        self.assertIn("the client did not add the project https://boinc.example.org/example/", states[0]["error"])
        self.assertEqual((final["attached"], final["error"]), (True, ""))
        self.assertNotIn(CONFIGURED["account_key"], json.dumps(states) + "".join(logged))

    def test_attach_once_keeps_the_key_out_of_its_message(self):
        key = CONFIGURED["account_key"]
        run = fake_run({"--get_project_status": fixture("captured-project_status-none.txt"),
                        "--project_attach": boinccmd.CommandError("boinccmd --project_attach: refused %s" % key)})
        message = start.attach_once(CONFIGURED["project_url"], key, run=run)
        self.assertEqual(message, "boinccmd --project_attach: refused <account key>")
        down = fake_run({"--get_project_status": boinccmd.ClientDown("can't connect to local host")})
        self.assertIn("the client does not answer", start.attach_once(CONFIGURED["project_url"], key, run=down))

    def test_the_helper_gives_up_when_the_client_never_answers(self):
        old_wait, old_log = start.RPC_WAIT_SECONDS, start.log
        start.RPC_WAIT_SECONDS, start.log = -1, lambda message: None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                code = start.attach_helper(CONFIGURED, tmp, sleep=lambda seconds: None,
                                           run=fake_run({"--get_project_status": boinccmd.ClientDown("can't connect to local host")}))
                state = probe.read_attach_state(tmp)
        finally:
            start.RPC_WAIT_SECONDS, start.log = old_wait, old_log
        self.assertEqual(code, 1)
        self.assertIn("did not answer", state["error"])

    def test_an_unreadable_attach_record_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(probe.read_attach_state(tmp), {})
            with open(os.path.join(tmp, probe.ATTACH_STATE_FILE), "w", encoding="utf-8") as handle:
                handle.write("{not json")
            self.assertIn("cannot read", probe.read_attach_state(tmp)["error"])


class Package(unittest.TestCase):
    """The files of the package agree with each other."""

    def test_every_metric_the_probe_sends_is_declared(self):
        declared = {metric["name"] for metric in manifest()["telemetry"]["metrics"]}
        reserved = {"probe_warning", "error"}
        for name in ("captured-probe.json", "probe-boinc.json", "probe-boinc-attached.json"):
            with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
                sample = json.load(handle)
            self.assertEqual(set(sample["metrics"]) - reserved - declared, set(), name)
        self.assertEqual(declared - set(evaluate()["metrics"]), set(), "a declared metric the probe never sends")

    def test_readiness_names_what_the_probe_sends(self):
        readiness = manifest()["telemetry"]["readiness"]
        out = evaluate()
        for check in readiness["starting_checks"] + readiness["connecting_checks"]:
            self.assertIn(check, out["checks"])
        self.assertEqual(readiness["starting_checks"], ["client_rpc"])
        for metric, rule in readiness["degraded_when"].items():
            self.assertIs(out["metrics"][metric], False)
            self.assertEqual(rule, {"equals": "true"})
        self.assertEqual(readiness["startup_grace_seconds"], probe.STARTING_SECONDS)

    def test_slots(self):
        slots = {metric["standard"]: metric for metric in manifest()["telemetry"]["metrics"] if "standard" in metric}
        self.assertEqual(sorted(slots), ["work.active", "work.completed_total", "work.failed_total"])
        self.assertEqual(slots["work.active"]["name"], "tasks_running")
        self.assertEqual(slots["work.active"]["nature"], "reading")
        for slot in ("work.completed_total", "work.failed_total"):
            self.assertEqual(slots[slot]["nature"], "total")
        self.assertNotIn("identity_key", manifest())

    def test_the_manifest_is_written_for_standard_v2(self):
        m = manifest()
        self.assertEqual(m["schema_version"], 2)
        telemetry = m["telemetry"]
        self.assertEqual(sorted(telemetry), ["income", "metrics", "probe_cmd", "readiness", "view"])
        self.assertEqual(sorted(telemetry["view"]), ["columns", "headline", "icon"])
        metrics = {metric["name"]: metric for metric in telemetry["metrics"]}
        v1_keys = {"kind", "format", "group", "aggregate", "snapshot", "default_visible", "unit"}
        for name, metric in metrics.items():
            self.assertEqual(set(metric) & v1_keys, set(), name)
            # BOINC has no smallest unit: the probe sends every number as the client prints it.
            self.assertNotIn("scale", metric, name)
            if metric.get("form") == "payload":
                self.assertEqual(sorted(metric), ["description", "form", "label", "name"], name)
            else:
                self.assertIn(metric["nature"], ("reading", "total", "state", "fact"), name)
        # Each value in the form its declaration says: a number, a text, yes or no, a payload.
        sent = evaluate()["metrics"]
        for name, metric in metrics.items():
            form = metric.get("form") or {"reading": "number", "total": "number", "state": "yes_no", "fact": "text"}[metric["nature"]]
            want = {"number": (int, float), "text": str, "yes_no": bool, "payload": (dict, list)}[form]
            self.assertIsInstance(sent[name], want, name)
            if form == "number":
                self.assertNotIsInstance(sent[name], bool, name)
        # A reading in text is rolled up by no rule.
        for name in ("suspend_reason", "server_message"):
            self.assertNotIn("across", metrics[name])
        for name in telemetry["view"]["headline"] + telemetry["view"]["columns"]:
            self.assertIn(name, metrics)
            self.assertNotEqual(metrics[name].get("form"), "payload")
        self.assertLessEqual(len(telemetry["view"]["headline"]), 6)
        self.assertLessEqual(len(telemetry["view"]["columns"]), 8)

    def test_credit_is_the_one_income(self):
        telemetry = manifest()["telemetry"]
        self.assertEqual([(income["id"], income["total"]) for income in telemetry["income"]], [("credit", "credit_total")])
        self.assertEqual(sorted(telemetry["income"][0]), ["id", "label", "note", "total"])
        credit = next(metric for metric in telemetry["metrics"] if metric["name"] == "credit_total")
        self.assertEqual((credit["nature"], credit["word"], credit["decimals"]), ("total", "credits", 2))

    def test_numbers_are_sent_as_the_client_prints_them(self):
        # The captured project: 25480.000000 credit, 2176.419074 a day. Nothing is rounded,
        # scaled or converted on the way, and the printed texts are in the record beside them.
        out = evaluate(**REFUSED)
        metrics = out["metrics"]
        printed = metrics["client_record"]["project_status"][0]
        self.assertEqual(metrics["credit_total"], float(printed["host_total_credit"]))
        self.assertEqual(metrics["credit_average"], float(printed["host_expavg_credit"]))
        self.assertEqual(printed["host_expavg_credit"], "2176.419074")
        self.assertEqual(metrics["tasks_completed_total"], int(printed["jobs succeeded"]))
        self.assertEqual(metrics["tasks_failed_total"], int(printed["jobs failed"]))
        self.assertEqual(metrics["scheduler_rpc_failures"], int(printed["nrpc_failures"]))
        self.assertEqual(metrics["project"], printed["name"])

    def test_the_clients_record_is_as_printed_and_holds_no_key(self):
        text = fixture("captured-project_status-account_key_refused.txt")
        out = evaluate(**REFUSED)
        record = out["metrics"]["client_record"]
        self.assertEqual(sorted(record), ["cc_status", "project_status"])
        self.assertEqual(len(record["project_status"]), 1)
        for name, value in record["project_status"][0].items():
            self.assertIn("   %s: %s" % (name, value), text)
        self.assertEqual(record["project_status"][0]["last RPC"], "Thu Dec  3 21:12:19 2026")
        self.assertEqual(record["cc_status"]["cpu"]["mode"], "according to prefs")
        # The client prints no account key. A field that held the app's key would be left out.
        line = json.dumps(out)
        self.assertNotIn(CONFIGURED["account_key"], line)
        leaked = boinccmd.parse_projects(text.replace("team_name: ", "team_name: " + CONFIGURED["account_key"]))
        kept = probe.client_record(record["cc_status"], leaked, CONFIGURED["account_key"])["project_status"][0]
        self.assertNotIn("team_name", kept)
        self.assertIn("user_name", kept)
        # One sample stays far below nfleet's limit of 64 KiB for a sample.
        self.assertLess(len(json.dumps(out["metrics"])), 4096)

    def test_the_image_is_the_pinned_official_client_and_no_host_request_is_made(self):
        m = manifest()
        self.assertEqual(m["defaults"]["runtime"]["image"], "nfleet-build/boinc")
        self.assertEqual(m["deployment"]["image"], {"mode": "build", "dockerfile": "Dockerfile", "files": ["Dockerfile"]})
        with open(os.path.join(PACKAGE, "Dockerfile"), encoding="utf-8") as handle:
            dockerfile = handle.read()
        self.assertRegex(dockerfile, r"(?m)^FROM ubuntu@sha256:[0-9a-f]{64}$")
        self.assertRegex(dockerfile, r"(?m)^ARG BOINC_DEB_SHA256=[0-9a-f]{64}$")
        self.assertIn("sha256sum -c -", dockerfile)
        self.assertIn("https://github.com/BOINC/boinc/releases/download/", dockerfile)
        with open(os.path.join(PACKAGE, "compose.yaml.j2"), encoding="utf-8") as handle:
            compose = handle.read()
        self.assertIn("pull_policy: never", compose)
        self.assertNotIn("host_requests", m)
        self.assertIs(m["defaults"]["resources"]["gpu"]["enabled"], False)
        self.assertEqual(m["defaults"]["resources"]["ports"], [])

    def test_runtime_scripts_import_only_what_the_image_holds(self):
        # The scripts run in the pinned image: Python 3.12 and its standard library, no PyYAML.
        # This test runner has more installed, so an import the image lacks would pass here and
        # fail in the container.
        runtime = os.path.join(PACKAGE, "runtime")
        own = {name[:-3] for name in os.listdir(runtime) if name.endswith(".py")}
        for name in sorted(os.listdir(runtime)):
            with open(os.path.join(runtime, name), encoding="utf-8") as handle:
                tree = ast.parse(handle.read(), name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    self.assertEqual(node.level, 0, "%s: a relative import" % name)
                    modules = [node.module]
                else:
                    continue
                for module in modules:
                    top = module.split(".")[0]
                    self.assertTrue(top in own or top in sys.stdlib_module_names,
                                    "%s imports %s, which the image does not hold" % (name, module))

    def test_runtime_files_and_mounts(self):
        m = manifest()
        self.assertEqual(sorted(m["deployment"]["runtime_files"]), sorted(os.listdir(os.path.join(PACKAGE, "runtime"))))
        with open(os.path.join(PACKAGE, "compose.yaml.j2"), encoding="utf-8") as handle:
            compose = handle.read()
        self.assertIn("target: %s\n" % boinccmd.DATA_DIR, compose)
        self.assertIn("target: %s\n" % probe.CONFIG_PATH, compose)
        self.assertIn("command: [python3, /managed/start.py]", compose)
        self.assertEqual(m["telemetry"]["probe_cmd"], ["python3", "/managed/probe.py"])
        self.assertIn("test: [CMD, python3, /managed/probe.py, --health]", compose)
        # The account key reaches the container through node.json only, never the compose file.
        self.assertNotIn("account_key", compose)
        self.assertEqual(m["backup"]["include_paths"], ["data"])
        self.assertEqual(m["deployment"]["data_directories"], [])

    def test_the_runtime_config_has_what_the_scripts_read(self):
        with open(os.path.join(PACKAGE, "node.json.j2"), encoding="utf-8") as handle:
            template = handle.read()
        keys = set(re.findall(r'^\s*"([a-z_]+)":', template, flags=re.M))
        self.assertEqual(keys, set(CONFIGURED))

    def test_settings(self):
        with open(os.path.join(PACKAGE, "settings.schema.yaml"), encoding="utf-8") as handle:
            schema = yaml.safe_load(handle)
        application = schema["properties"]["application"]
        m = manifest()
        self.assertEqual(sorted(application["properties"]), sorted(m["defaults"]["application"]))
        self.assertEqual(sorted(m["supported_overrides"]), sorted("application." + name for name in application["properties"]))
        self.assertEqual(m["always_written_settings"], ["application.disk_gib"])
        key = application["properties"]["account_key"]
        self.assertTrue(key["sensitive"] and key["writeOnly"] and key["format"] == "password")
        url = re.compile(application["properties"]["project_url"]["pattern"])
        for good in ("", "https://boinc.bakerlab.org/rosetta/", "http://www.worldcommunitygrid.org/", "https://einsteinathome.org"):
            self.assertRegex(good, url)
        for bad in ("einsteinathome.org", "https://x.org/ --passwd", "https://x.org/$HOME", "ftp://x.org/", "https://x.org/<a>"):
            self.assertNotRegex(bad, url)
        account = re.compile(key["pattern"])
        for good in ("", "0123456789abcdef0123456789abcdef", "12345_0123456789abcdef0123456789abcdef"):
            self.assertRegex(good, account)
        for bad in ("abc def", "abc;id", "$(id)", "a-b"):
            self.assertNotRegex(bad, account)


class ReleaseCheck(unittest.TestCase):
    """Upstream BOINC client release checks: parsed from GitHub Releases, cached with ETag, and
    never fatal to the probe."""

    def test_parse_client_releases_filters_and_orders_numerically(self):
        payload = [
            {"tag_name": "dockerwrapper/25", "draft": False, "prerelease": False},
            {"tag_name": "server_release/1.6/1.6.3", "draft": False, "prerelease": False},
            {"tag_name": "client_release/8.2/8.2.15", "draft": False, "prerelease": True},
            {"tag_name": "client_release/8.2/8.2.14", "draft": True, "prerelease": False},
            {"tag_name": "client_release/8.2/8.2.9", "draft": False, "prerelease": False},
            {"tag_name": "client_release/8.2/8.2.13", "draft": False, "prerelease": False},
        ]
        self.assertEqual(probe.parse_client_releases(payload), "8.2.13")
        with self.assertRaises(ValueError):
            probe.parse_client_releases({"not": "a list"})
        with self.assertRaises(ValueError):
            probe.parse_client_releases([{"tag_name": "client_release/8.2/8.2.15", "prerelease": True}])

    def test_fetch_latest_release_handles_gzip_and_304(self):
        import gzip as gzip_mod
        import io as io_mod
        import urllib.error as urlerr

        body = gzip_mod.compress(json.dumps([
            {"tag_name": "client_release/8.2/8.2.13", "draft": False, "prerelease": False},
        ]).encode("utf-8"))
        seen_headers = []

        class FakeResp:
            def __init__(self, data, headers):
                self._buf = io_mod.BytesIO(data)
                self.headers = headers

            def read(self, n=-1):
                return self._buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def open_gzip(req, timeout=None):
            seen_headers.append(dict(req.header_items()))
            return FakeResp(body, {"Content-Encoding": "gzip", "ETag": 'W/"abc"'})

        res = probe.fetch_latest_release(open_url=open_gzip)
        self.assertEqual(res, {"latest": "8.2.13", "etag": 'W/"abc"'})
        self.assertEqual(seen_headers[0].get("Accept-encoding"), "gzip")

        def open_304(req, timeout=None):
            seen_headers.append(dict(req.header_items()))
            raise urlerr.HTTPError(req.full_url, 304, "Not Modified", {"ETag": 'W/"abc"'}, None)

        res304 = probe.fetch_latest_release(etag='W/"abc"', open_url=open_304)
        self.assertEqual(res304, {"not_modified": True, "etag": 'W/"abc"'})
        self.assertEqual(seen_headers[1].get("If-none-match"), 'W/"abc"')

    def test_latest_client_release_caches_refreshes_and_survives_errors(self):
        calls = []

        def fake_fetch(etag=""):
            calls.append(etag)
            if len(calls) == 1:
                return {"latest": "8.2.13", "etag": 'W/"v1"'}
            if len(calls) == 2:
                return {"not_modified": True, "etag": 'W/"v1"'}
            raise OSError("network unreachable")

        with tempfile.TemporaryDirectory() as tmp:
            cache = os.path.join(tmp, "release.json")
            t0 = 1_797_000_000
            r1 = probe.latest_client_release(t0, cache_path=cache, fetch=fake_fetch)
            self.assertEqual(r1["latest"], "8.2.13")
            self.assertEqual(r1["error"], "")
            self.assertEqual(calls, [""])

            # Within TTL: served from cache without calling fetch.
            r2 = probe.latest_client_release(t0 + 60, cache_path=cache, fetch=fake_fetch)
            self.assertEqual(r2["latest"], "8.2.13")
            self.assertEqual(len(calls), 1)

            # After TTL: sends cached ETag, handles 304 without dropping latest.
            r3 = probe.latest_client_release(t0 + probe.RELEASE_TTL_SECONDS + 1, cache_path=cache, fetch=fake_fetch)
            self.assertEqual(r3["latest"], "8.2.13")
            self.assertEqual(r3["error"], "")
            self.assertEqual(calls, ["", 'W/"v1"'])

            # Subsequent error keeps previous latest and records check_error.
            r4 = probe.latest_client_release(t0 + 2 * probe.RELEASE_TTL_SECONDS + 2, cache_path=cache, fetch=fake_fetch)
            self.assertEqual(r4["latest"], "8.2.13")
            self.assertIn("network unreachable", r4["error"])
            self.assertEqual(len(calls), 3)

            # Retries are backed off for RELEASE_RETRY_SECONDS after an error.
            r5 = probe.latest_client_release(t0 + 2 * probe.RELEASE_TTL_SECONDS + 60, cache_path=cache, fetch=fake_fetch)
            self.assertEqual(r5["latest"], "8.2.13")
            self.assertEqual(len(calls), 3)

    def test_client_component_update_available_flags(self):
        same = probe.client_component("8.2.13", {"latest": "8.2.13", "checked_at": "2026-12-12T06:00:00Z"})
        self.assertEqual(same["latest"], "8.2.13")
        self.assertIs(same["update_available"], False)
        self.assertEqual(same["checked_at"], "2026-12-12T06:00:00Z")

        newer = probe.client_component("8.2.13", {"latest": "8.2.14", "checked_at": "2026-12-12T06:00:00Z"})
        self.assertEqual(newer["latest"], "8.2.14")
        self.assertIs(newer["update_available"], True)

        major = probe.client_component("8.2.13", {"latest": "8.10.0"})
        self.assertIs(major["update_available"], True)

        failed = probe.client_component("8.2.13", {"error": "timed out"})
        self.assertNotIn("latest", failed)
        self.assertNotIn("update_available", failed)
        self.assertEqual(failed["check_error"], "timed out")

    def test_collect_populates_latest_component_release(self):
        answers = {
            "--get_cc_status": fixture("captured-cc_status.txt"),
            "--get_project_status": fixture("unverified-project_status-attached.txt"),
            "--get_tasks": fixture("unverified-tasks.txt"),
            "--client_version": "Client version: 8.2.13\n",
            "--get_host_info": fixture("captured-host_info.txt"),
            "--get_message_count": fixture("captured-message_count.txt"),
            "--get_messages": fixture("captured-messages-account_key_refused.txt").replace("NumberFields@home", "Example@Home"),
        }
        with tempfile.TemporaryDirectory() as tmp, config_file(CONFIGURED):
            cache = os.path.join(tmp, "release.json")
            out = probe.collect(
                run=fake_run(answers),
                age_seconds=lambda: 5000,
                release_fetch=lambda etag="": {"latest": "8.2.13", "etag": 'W/"1"'},
                release_cache=cache,
                now_ts=1_797_000_000,
            )
        self.assertEqual(len(out["components"]), 1)
        comp = out["components"][0]
        self.assertEqual(comp["version"], "8.2.13")
        self.assertEqual(comp["latest"], "8.2.13")
        self.assertIs(comp["update_available"], False)
        self.assertEqual(comp["source"], probe.RELEASES_SOURCE)
        self.assertIn("checked_at", comp)


if __name__ == "__main__":
    unittest.main()
