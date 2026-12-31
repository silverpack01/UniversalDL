from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
import types
import unittest
from unittest import mock

import UniversalDL
from tests.support import ROOT, SilentLog, isolated_paths, make_config


def _run_python(code: str, timeout: float = 10.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _pid_alive(pid: int) -> bool:
    """True while *pid* exists (Windows)."""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.GetExitCodeProcess.restype = ctypes.c_int
    kernel32.GetExitCodeProcess.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

    handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_uint32()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


class HardExitTests(unittest.TestCase):
    def test_hard_exit_does_not_wait_for_thread_pool_workers(self):
        # Without os._exit(), CPython waits for ThreadPoolExecutor threads at
        # interpreter shutdown (the bug that kept UniversalDL.exe alive).
        started = time.monotonic()
        proc = _run_python(
            """
            import concurrent.futures, time
            from app.shutdown import hard_exit
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            pool.submit(time.sleep, 30)
            time.sleep(0.2)
            hard_exit(0)
            """,
            timeout=12.0,
        )
        elapsed = time.monotonic() - started
        self.assertEqual(proc.returncode, 0, proc.stderr[-400:])
        self.assertLess(elapsed, 8.0, "hard_exit waited for the sleeping worker")

    @unittest.skipUnless(os.name == "nt", "Windows job objects only")
    def test_child_processes_are_terminated_with_the_app(self):
        proc = _run_python(
            """
            import subprocess, sys, time
            from app.shutdown import contain_child_processes, hard_exit
            contained = contain_child_processes()
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            print("READY", int(contained), child.pid, flush=True)
            time.sleep(0.3)
            hard_exit(0)
            """,
            timeout=12.0,
        )
        ready = [line for line in proc.stdout.splitlines() if line.startswith("READY ")]
        self.assertTrue(ready, f"helper produced no READY line: {proc.stdout!r} {proc.stderr!r}")
        _tag, contained, child_pid = ready[-1].split()
        child_pid = int(child_pid)
        try:
            if contained != "1":
                self.skipTest("Job objects are unavailable in this environment")
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and _pid_alive(child_pid):
                time.sleep(0.05)
            self.assertFalse(
                _pid_alive(child_pid),
                "helper process survived the app exit",
            )
        finally:
            if _pid_alive(child_pid):
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(child_pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )


class MainShutdownTests(unittest.TestCase):
    def _run_main(self, run_app):
        events: list = []

        class FakeManager:
            def __init__(self, cfg, log):
                self.cfg = cfg
                self.log = log
                self.started = False
                self.stops = 0

            def start(self):
                self.started = True
                events.append("manager.start")

            def stop(self):
                self.stops += 1
                self.log.info("Download manager stopped")
                events.append("manager.stop")

            def engine_info(self):
                return {"yt_dlp": "test", "ffmpeg": "", "js_runtimes": ""}

        log = SilentLog()
        fake_shell = types.ModuleType("app.shell")
        fake_shell.run_app = lambda manager, cfg, log: (events.append("ui"), run_app())[1]
        with isolated_paths() as tmp:
            cfg = make_config(tmp)
            with mock.patch.object(UniversalDL, "_acquire_single_instance", return_value=True), \
                    mock.patch.object(UniversalDL, "load_config", return_value=cfg), \
                    mock.patch.object(UniversalDL, "LogBus", return_value=log), \
                    mock.patch.object(UniversalDL, "DownloadManager", FakeManager), \
                    mock.patch.object(
                        UniversalDL,
                        "contain_child_processes",
                        side_effect=lambda: (events.append("contain"), True)[1],
                    ), \
                    mock.patch.object(
                        UniversalDL,
                        "hard_exit",
                        side_effect=lambda code: events.append(("hard_exit", code)),
                    ), \
                    mock.patch.dict(sys.modules, {"app.shell": fake_shell}):
                code = UniversalDL.main([])
        return code, events, log

    def test_main_contains_helpers_and_hard_exits_after_saving(self):
        code, events, log = self._run_main(lambda: 0)
        self.assertEqual(code, 0)
        self.assertLess(events.index("contain"), events.index("manager.start"))
        self.assertIn("ui", events)
        self.assertGreaterEqual(events.count("manager.stop"), 1)
        self.assertEqual(events[-1], ("hard_exit", 0))
        self.assertEqual(log.messages().count("UniversalDL closed"), 1)

    def test_main_hard_exits_even_when_the_ui_raises(self):
        code, events, log = self._run_main(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        self.assertEqual(code, 1)
        self.assertEqual(events[-1], ("hard_exit", 1))
        self.assertTrue(any("boom" in message for message in log.messages("ERROR")))
        self.assertIn("UniversalDL closed", log.messages())


if __name__ == "__main__":
    unittest.main()
