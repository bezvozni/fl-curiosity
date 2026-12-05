"""Restart/STOP ownership proofs without target traffic or native solver calls."""

import json
from contextlib import redirect_stderr
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fl_curiosity.artifacts import read_json, run_lock, write_json
from fl_curiosity.fiverr.internals import service
from fl_curiosity.tests.paths import REPO_ROOT, STATE_TESTS

CATEGORIES = [
    "https://www.fiverr.com/categories/video-animation/video-art/ai-video-art?page=1",
    "https://www.fiverr.com/categories/video-animation/ugc-videos/ai-ugc?page=1",
]


class ServiceTests(unittest.TestCase):
    def setUp(self):
        STATE_TESTS.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=STATE_TESTS)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        write_json(self.root / "collection.json", {"version": 1, "id": "original-collection"})
        for name in ("queue.sqlite", "observations.sqlite"):
            (self.root / name).touch()

    def completed(self, status="frontier_exhausted", reason="observed_frontier_exhausted", code=0):
        write_json(self.root / "checkpoint.json", {"status": status, "stop_reason": reason})
        return SimpleNamespace(pid=1234, returncode=code, poll=lambda: code)

    def test_public_cli_keeps_broad_default_worker_arguments(self):
        with patch.object(service, "supervise", return_value=0) as supervise:
            self.assertEqual(service.main(["--directory", str(self.root)]), 0)
        directory, command = supervise.call_args.args
        self.assertEqual(directory, self.root)
        self.assertEqual(
            command,
            [
                sys.executable,
                "-X",
                "utf8",
                "-B",
                str(Path(service.__file__).resolve().parents[2] / "run.py"),
                "--module",
                "fl_curiosity.fiverr.internals.catalogue",
                "--directory",
                str(self.root.resolve()),
                "--workers",
                "8",
                "--media-workers",
                "4",
                "--batch-requests",
                "32",
                "--pause",
                "0.5",
            ],
        )

    def test_public_cli_keeps_exact_scope_and_settings_across_worker_crash(self):
        manifest = (self.root / "collection.json").read_bytes()
        marker = self.root / "native-unknown.json"
        marker.write_bytes(b'{"status":"pending","task_id":"original"}')
        original_marker = marker.read_bytes()
        commands = []

        def launch(command, **options):
            commands.append(list(command))
            if len(commands) == 1:
                return SimpleNamespace(pid=1233, returncode=9, poll=lambda: 9)
            return self.completed("blocked", "uncertain_acquisition_or_solver", 2)

        with (
            patch.object(service.subprocess, "Popen", side_effect=launch),
            patch.object(service, "wait", return_value=True),
        ):
            code = service.main(
                [
                    "--directory",
                    str(self.root),
                    "--workers",
                    "1",
                    "--media-workers",
                    "1",
                    "--batch-requests",
                    "4",
                    "--pause",
                    "5",
                    "--solve-challenges",
                    "--category",
                    CATEGORIES[0],
                    "--category",
                    CATEGORIES[1],
                    "--category",
                    CATEGORIES[0],
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(len(commands), 2)
        self.assertEqual(commands[0], commands[1])
        command = commands[0]
        self.assertEqual(
            [command[index + 1] for index, value in enumerate(command) if value == "--category"],
            CATEGORIES,
        )
        for option, value in (
            ("--workers", "1"),
            ("--media-workers", "1"),
            ("--batch-requests", "4"),
            ("--pause", "5.0"),
        ):
            self.assertEqual(command[command.index(option) + 1], value)
        self.assertIn("--solve-challenges", command)
        receipt = read_json(self.root / "worker.json")
        self.assertEqual(receipt["category"], CATEGORIES)
        self.assertEqual(
            (
                receipt["workers"],
                receipt["media_workers"],
                receipt["batch_requests"],
                receipt["pause"],
            ),
            (1, 1, 4, 5.0),
        )
        self.assertTrue(receipt["solve_challenges"])
        self.assertEqual((self.root / "collection.json").read_bytes(), manifest)
        self.assertEqual(marker.read_bytes(), original_marker)
        self.assertFalse((self.root / "stop.requested").exists())
        self.assertEqual(read_json(self.root / "service.json")["status"], "blocked")

    def test_public_cli_rejects_invalid_category_before_supervision(self):
        for source in (
            "http://www.fiverr.com/categories/video-animation",
            "https://example.com/categories/video-animation",
            "https://www.fiverr.com/editor/video",
            "https://user@www.fiverr.com/categories/video-animation",
            "https://www.fiverr.com/categories/video-animation#fragment",
        ):
            errors = io.StringIO()
            with self.subTest(source=source), patch.object(service, "supervise") as supervise:
                with redirect_stderr(errors), self.assertRaises(SystemExit) as failure:
                    service.main(["--directory", str(self.root), "--category", source])
                self.assertEqual(failure.exception.code, 2)
                self.assertNotIn("unrecognized arguments", errors.getvalue())
                supervise.assert_not_called()

    def test_installer_ast_preserves_explicit_settings_and_login_lifecycle(self):
        executable = shutil.which("powershell.exe") or shutil.which("pwsh")
        self.assertIsNotNone(executable, "PowerShell is required for the Windows task installer")
        installer = REPO_ROOT / "runs" / "fiverr_autostart.ps1"
        quoted = str(installer.resolve()).replace("'", "''")
        script = """
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('SCRIPT_PATH', [ref]$tokens, [ref]$errors)
$parameters = @{}
foreach ($parameter in $ast.ParamBlock.Parameters) {
    $name = $parameter.Name.VariablePath.UserPath
    $types = @($parameter.Attributes | Where-Object { $_ -is [System.Management.Automation.Language.TypeConstraintAst] } | ForEach-Object { $_.TypeName.FullName })
    $default = $null
    if ($parameter.DefaultValue -is [System.Management.Automation.Language.ConstantExpressionAst]) { $default = $parameter.DefaultValue.Value }
    $parameters[$name] = @{type = ($types -join ','); default = $default}
}
$commands = @($ast.FindAll({param($node) $node -is [System.Management.Automation.Language.CommandAst]}, $true))
$variables = @($ast.FindAll({param($node) $node -is [System.Management.Automation.Language.VariableExpressionAst]}, $true) | ForEach-Object { $_.VariablePath.UserPath })
$settings = @($commands | Where-Object { $_.GetCommandName() -eq 'New-ScheduledTaskSettingsSet' } | ForEach-Object { $_.Extent.Text })
@{errors = @($errors).Count; parameters = $parameters; variables = $variables; settings = $settings} | ConvertTo-Json -Depth 5 -Compress
""".replace("SCRIPT_PATH", quoted)
        parsed = subprocess.run(
            [executable, "-NoProfile", "-NonInteractive", "-Command", script],
            check=True,
            capture_output=True,
            text=True,
        )
        data = json.loads(parsed.stdout)
        self.assertEqual(data["errors"], 0)
        parameters = data["parameters"]
        for name, expected in (
            ("Workers", 8),
            ("MediaWorkers", 4),
            ("BatchRequests", 32),
            ("Pause", 0.5),
        ):
            self.assertEqual(parameters[name]["default"], expected)
            self.assertGreaterEqual(data["variables"].count(name), 2)
        self.assertEqual(parameters["Category"]["type"], "string[]")
        self.assertGreaterEqual(data["variables"].count("Category"), 2)
        self.assertEqual(len(data["settings"]), 1)
        self.assertIn("-MultipleInstances IgnoreNew", data["settings"][0])
        self.assertIn("-ExecutionTimeLimit ([TimeSpan]::Zero)", data["settings"][0])

    def test_stop_survives_logon_and_prevents_launch(self):
        write_json(self.root / "stop.requested", {"operation": "user_pause"})
        with patch.object(service.subprocess, "Popen") as spawn:
            self.assertEqual(service.supervise(self.root, ["unused"]), 0)
        spawn.assert_not_called()
        self.assertEqual(read_json(self.root / "stop.requested"), {"operation": "user_pause"})
        self.assertEqual(read_json(self.root / "service.json")["status"], "stopped")

    def test_existing_owner_is_waited_for_without_launching_or_using_pid_receipt(self):
        write_json(self.root / "worker.json", {"pid": 999})
        with (
            patch.object(service, "owner_busy", return_value=True),
            patch.object(service, "wait", return_value=False),
            patch.object(service.subprocess, "Popen") as spawn,
        ):
            self.assertEqual(service.supervise(self.root, ["unused"]), 0)
        spawn.assert_not_called()
        self.assertEqual(read_json(self.root / "worker.json"), {"pid": 999})

    def test_stale_saved_pid_does_not_prevent_restart(self):
        write_json(self.root / "worker.json", {"pid": 999})
        with patch.object(
            service.subprocess, "Popen", side_effect=lambda *a, **k: self.completed()
        ):
            self.assertEqual(service.supervise(self.root, ["unused"]), 0)
        self.assertEqual(read_json(self.root / "worker.json")["pid"], 1234)

    def test_blocked_unknown_result_is_not_restarted(self):
        marker = self.root / "native-unknown.json"
        marker.write_bytes(b'{"status":"pending","task_id":"existing"}')
        original = marker.read_bytes()
        with patch.object(
            service.subprocess,
            "Popen",
            side_effect=lambda *a, **k: self.completed(
                "blocked", "uncertain_acquisition_or_solver", 2
            ),
        ) as spawn:
            self.assertEqual(service.supervise(self.root, ["unused"]), 0)
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(marker.read_bytes(), original)
        self.assertEqual(read_json(self.root / "service.json")["status"], "blocked")

    def test_crash_ignores_stale_checkpoint_and_retries(self):
        write_json(self.root / "checkpoint.json", {"status": "blocked", "stop_reason": "old"})
        crashed = SimpleNamespace(pid=1233, returncode=9, poll=lambda: 9)
        calls = []

        def launch(*args, **kwargs):
            calls.append(1)
            return crashed if len(calls) == 1 else self.completed()

        with (
            patch.object(service.subprocess, "Popen", side_effect=launch),
            patch.object(service, "wait", return_value=True) as waiting,
        ):
            self.assertEqual(service.supervise(self.root, ["unused"]), 0)
        self.assertEqual(len(calls), 2)
        waiting.assert_called_once_with(self.root, 1)
        self.assertEqual(read_json(self.root / "service.json")["restart_attempts"], 1)

    def test_explicit_exit_two_keeps_unchanged_blocked_checkpoint_terminal(self):
        write_json(self.root / "checkpoint.json", {"status": "blocked", "stop_reason": "unknown"})
        child = SimpleNamespace(pid=1234, returncode=2, poll=lambda: 2)
        with patch.object(service.subprocess, "Popen", return_value=child) as spawn:
            self.assertEqual(service.supervise(self.root, ["unused"]), 0)
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(read_json(self.root / "service.json")["status"], "blocked")

    def test_interrupt_stop_write_failure_is_raised_only_after_child_exit(self):
        polls = iter((None, None, 0))
        child = SimpleNamespace(returncode=0, poll=lambda: next(polls))
        with (
            patch.object(service.time, "sleep", side_effect=(KeyboardInterrupt(), None)),
            patch.object(service, "write_json", side_effect=OSError("fixture disk failure")),
        ):
            with self.assertRaisesRegex(OSError, "fixture disk failure"):
                service.drain(child, self.root)
        self.assertEqual(list(polls), [])

    def test_receipt_failure_drains_started_child_before_raising(self):
        polls = iter((None, 0))
        child = SimpleNamespace(pid=1234, returncode=0, poll=lambda: next(polls))
        actual_write = service.write_json

        def fail_receipt(path, value):
            if Path(path).name == "worker.json":
                raise PermissionError("fixture receipt failure")
            return actual_write(path, value)

        with (
            patch.object(service.subprocess, "Popen", return_value=child) as spawn,
            patch.object(service, "write_json", side_effect=fail_receipt),
            patch.object(service.time, "sleep") as sleep,
        ):
            with self.assertRaises(PermissionError):
                service.supervise(self.root, ["unused"])
        self.assertEqual(spawn.call_count, 1)
        sleep.assert_called_once_with(0.2)
        self.assertEqual(
            read_json(self.root / "stop.requested")["operation"], "service_publication_error"
        )

    def test_os_lock_prevents_two_supervisors(self):
        with run_lock(self.root / ".service-owner"):
            with patch.object(service.subprocess, "Popen") as spawn:
                with self.assertRaises(OSError):
                    service.supervise(self.root, ["unused"])
        spawn.assert_not_called()

    def test_missing_collection_is_not_recreated(self):
        (self.root / "queue.sqlite").unlink()
        with self.assertRaisesRegex(ValueError, "existing_collection_required"):
            service.supervise(self.root, ["unused"])
        self.assertFalse((self.root / "queue.sqlite").exists())

    def test_real_child_hard_exit_releases_lock_and_preserves_unknown_marker(self):
        worker = self.root / "fixture_worker.py"
        worker.write_text(
            "import os,runpy,sys\n"
            "from pathlib import Path\n"
            "runpy.run_path(sys.argv[2],run_name='fixture_import')\n"
            "from fl_curiosity.artifacts import run_lock,read_json,write_json\n"
            "root=Path(sys.argv[1])\n"
            "with run_lock(root/'.owner'):\n"
            "    path=root/'calls.json'\n"
            "    count=read_json(path)['count']+1 if path.exists() else 1\n"
            "    write_json(path,{'count':count})\n"
            "    assert read_json(root/'collection.json')['id']=='original-collection'\n"
            "    if count==1:\n"
            "        write_json(root/'native-unknown.json',{'status':'pending','task_id':'old'})\n"
            "        os._exit(9)\n"
            "    assert read_json(root/'native-unknown.json')=={'status':'pending','task_id':'old'}\n"
            "    write_json(root/'checkpoint.json',{'status':'blocked',"
            "'stop_reason':'uncertain_acquisition_or_solver'})\n"
            "sys.exit(2)\n",
            encoding="utf-8",
        )
        command = [
            sys.executable,
            "-X",
            "utf8",
            "-B",
            str(worker),
            str(self.root),
            str(REPO_ROOT / "run.py"),
        ]
        self.assertEqual(service.supervise(self.root, command), 0)
        self.assertEqual(read_json(self.root / "calls.json")["count"], 2)
        self.assertEqual(
            read_json(self.root / "native-unknown.json"), {"status": "pending", "task_id": "old"}
        )
        self.assertEqual(read_json(self.root / "service.json")["status"], "blocked")

    def test_restart_backoff_is_bounded_without_a_retry_quota(self):
        self.assertEqual([service.retry_delay(i) for i in range(1, 5)], [1, 2, 4, 8])
        self.assertEqual(service.retry_delay(1000000), 300)


if __name__ == "__main__":
    unittest.main()
