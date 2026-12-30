"""Unit tests for human-ai-desk — killswitch, workspace separation, HUD and CLI.

Run from the repository root:

    python3 -m unittest discover -s tests -v

Zero dependencies: Python 3.9+ standard library only. The suite never touches
real keyboard/mouse devices, never executes generated scripts, and never calls
the network. Everything lives in temporary directories.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from human_ai_desk import __version__, killswitch as ks, release_ui, util, workspace_split as ws  # noqa: E402
from human_ai_desk.cli import main  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def make_probe(present=()):
    present = set(present)
    return lambda name: (f"/usr/bin/{name}" if name in present else None)


def linux_env(**overrides):
    env = ws.detect_environment(
        system="Linux",
        release="6.8.0-generic",
        environ={},
        which=make_probe(),
        path_exists=lambda p: False,
        find_spec=lambda n: False,
    )
    for key, value in overrides.items():
        setattr(env, key, value)
    return env


def windows_env(sandbox=True, tools=()):
    return ws.detect_environment(
        system="Windows",
        release="10",
        environ={"SystemRoot": r"C:\Windows"},
        which=make_probe(tools),
        path_exists=lambda p: sandbox and p.endswith("WindowsSandbox.exe"),
        find_spec=lambda n: False,
    )


def wsl_env(sandbox=True, tools=("powershell.exe",)):
    return ws.detect_environment(
        system="Linux",
        release="5.15.153.1-microsoft-standard-WSL2",
        environ={"WSL_DISTRO_NAME": "Ubuntu"},
        which=make_probe(tools),
        path_exists=lambda p: sandbox and p.endswith("WindowsSandbox.exe"),
        find_spec=lambda n: False,
    )


def mac_env():
    return ws.detect_environment(
        system="Darwin",
        release="24.0.0",
        environ={},
        which=make_probe(),
        path_exists=lambda p: False,
        find_spec=lambda n: False,
    )


class FakeTimer:
    def __init__(self, interval, fn):
        self.interval = interval
        self.fn = fn
        self.daemon = False
        self.started = False
        self.cancelled = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True


class FakeLiveAdapter(ks.InputAdapter):
    name = "fake-live"
    is_live = True

    def __init__(self, available=True):
        super().__init__()
        self._blocked = False
        self._available = available
        self.block_count = 0
        self.unblock_count = 0

    def preflight(self):
        return ks.AdapterPreflight(self.name, self._available, True, "fake live adapter reason", ("fake hint",))

    def block(self):
        self.block_count += 1
        self._blocked = True

    def unblock(self):
        self.unblock_count += 1
        self._blocked = False

    @property
    def blocked(self):
        return self._blocked


class FakeXinput:
    """In-memory stand-in for the `xinput` command."""

    def __init__(self, list_output, fail_disable=(), fail_enable=(), fail_list=False):
        self.list_output = list_output
        self.fail_disable = set(fail_disable)
        self.fail_enable = set(fail_enable)
        self.fail_list = fail_list
        self.calls = []
        self.disabled = set()

    def __call__(self, argv):
        argv = list(argv)
        self.calls.append(argv)
        if argv[1:] == ["list"]:
            if self.fail_list:
                return 1, "", "cannot connect to X server"
            return 0, self.list_output, ""
        if len(argv) == 3 and argv[1] == "disable":
            dev = int(argv[2])
            if dev in self.fail_disable:
                return 1, "", "disable failed"
            self.disabled.add(dev)
            return 0, "", ""
        if len(argv) == 3 and argv[1] == "enable":
            dev = int(argv[2])
            if dev in self.fail_enable:
                return 1, "", "enable failed"
            self.disabled.discard(dev)
            return 0, "", ""
        return 1, "", "unexpected args"


SAMPLE_XINPUT = """
⎡ Virtual core pointer                    \tid=2\t[master pointer  (3)]
⎜   ↳ Virtual core XTEST pointer              \tid=4\t[slave  pointer  (2)]
⎜   ↳ Logitech USB Receiver Mouse             \tid=10\t[slave  pointer  (2)]
⎣ Virtual core keyboard                   \tid=3\t[master keyboard (2)]
    ↳ Virtual core XTEST keyboard             \tid=5\t[slave  keyboard (3)]
    ↳ Power Button                            \tid=6\t[slave  keyboard (3)]
    ↳ Logitech USB Receiver Consumer Control  \tid=12\t[slave  keyboard (3)]
    ↳ AT Translated Set 2 keyboard            \tid=14\t[slave  keyboard (3)]
"""


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = main(list(argv))
        except SystemExit as exc:  # argparse errors
            rc = exc.code if isinstance(exc.code, int) else 2
    return rc, out.getvalue(), err.getvalue()


# =========================================================================== #
# 1. Timeout validation
# =========================================================================== #
class TestTimeoutValidation(unittest.TestCase):
    def test_default_timeout_is_60(self):
        self.assertEqual(ks.DEFAULT_TIMEOUT, 60.0)
        self.assertEqual(ks.validate_timeout(60), 60.0)

    def test_max_timeout_constant(self):
        self.assertEqual(ks.MAX_TIMEOUT, 600.0)

    def test_none_rejected_no_infinite_lock(self):
        with self.assertRaises(ks.InvalidTimeoutError):
            ks.validate_timeout(None)

    def test_zero_rejected(self):
        with self.assertRaises(ks.InvalidTimeoutError):
            ks.validate_timeout(0)

    def test_negative_rejected(self):
        with self.assertRaises(ks.InvalidTimeoutError):
            ks.validate_timeout(-5)

    def test_above_max_rejected(self):
        with self.assertRaises(ks.InvalidTimeoutError):
            ks.validate_timeout(600.1)

    def test_bool_rejected(self):
        with self.assertRaises(ks.InvalidTimeoutError):
            ks.validate_timeout(True)

    def test_non_numeric_rejected(self):
        with self.assertRaises(ks.InvalidTimeoutError):
            ks.validate_timeout("abc")

    def test_nan_and_inf_rejected(self):
        for bad in (float("nan"), float("inf")):
            with self.assertRaises(ks.InvalidTimeoutError):
                ks.validate_timeout(bad)

    def test_small_float_allowed(self):
        self.assertEqual(ks.validate_timeout(0.05), 0.05)

    def test_string_number_allowed(self):
        self.assertEqual(ks.validate_timeout("60"), 60.0)

    def test_max_allowed(self):
        self.assertEqual(ks.validate_timeout(600), 600.0)


# =========================================================================== #
# 2. Matchers
# =========================================================================== #
class TestMatchers(unittest.TestCase):
    def test_normalize_key_aliases(self):
        self.assertEqual(ks.normalize_key("Esc"), "escape")
        self.assertEqual(ks.normalize_key(" CONTROL "), "ctrl")
        self.assertEqual(ks.normalize_key("return"), "enter")
        self.assertEqual(ks.normalize_key("win"), "meta")

    def test_normalize_key_rejects_empty(self):
        with self.assertRaises(ValueError):
            ks.normalize_key("  ")

    def test_hotkey_three_escapes_within_window(self):
        t = [0.0]
        m = ks.HotkeyMatcher(clock=lambda: t[0])
        self.assertFalse(m.feed("esc"))
        t[0] = 0.5
        self.assertFalse(m.feed("esc"))
        t[0] = 1.0
        self.assertTrue(m.feed("esc"))

    def test_hotkey_two_presses_do_not_release(self):
        m = ks.HotkeyMatcher()
        self.assertFalse(m.feed("esc"))
        self.assertFalse(m.feed("esc"))

    def test_hotkey_too_slow_does_not_release(self):
        t = [0.0]
        m = ks.HotkeyMatcher(window=2.0, clock=lambda: t[0])
        self.assertFalse(m.feed("esc"))
        t[0] = 1.0
        self.assertFalse(m.feed("esc"))
        t[0] = 2.5  # first press (0.0) is now 2.5s old -> trimmed
        self.assertFalse(m.feed("esc"))
        t[0] = 2.6  # 1.0, 2.5, 2.6 all within 2.0s of 2.6
        self.assertTrue(m.feed("esc"))

    def test_hotkey_custom_sequence(self):
        m = ks.HotkeyMatcher(sequence=("ctrl", "alt", "q"))
        self.assertFalse(m.feed("ctrl"))
        self.assertFalse(m.feed("alt"))
        self.assertTrue(m.feed("q"))

    def test_hotkey_resets_after_match(self):
        m = ks.HotkeyMatcher()
        for _ in range(3):
            m.feed("esc")
        self.assertFalse(m.feed("esc"))

    def test_hotkey_invalid_arguments(self):
        with self.assertRaises(ValueError):
            ks.HotkeyMatcher(sequence=())
        with self.assertRaises(ValueError):
            ks.HotkeyMatcher(window=0)

    def test_click_three_left_clicks_within_window(self):
        t = [0.0]
        m = ks.ClickMatcher(clock=lambda: t[0])
        self.assertFalse(m.feed("left"))
        t[0] = 0.4
        self.assertFalse(m.feed("left"))
        t[0] = 0.8
        self.assertTrue(m.feed("left"))

    def test_single_click_does_not_release(self):
        m = ks.ClickMatcher()
        self.assertFalse(m.feed("left"))

    def test_click_too_slow_does_not_release(self):
        t = [0.0]
        m = ks.ClickMatcher(window=2.0, clock=lambda: t[0])
        self.assertFalse(m.feed("left"))
        t[0] = 1.0
        self.assertFalse(m.feed("left"))
        t[0] = 2.5  # 0.0 trimmed
        self.assertFalse(m.feed("left"))
        t[0] = 2.7  # 1.0, 2.5, 2.7 -> match
        self.assertTrue(m.feed("left"))

    def test_wrong_button_ignored(self):
        m = ks.ClickMatcher(count=3)
        for _ in range(3):
            self.assertFalse(m.feed("right"))

    def test_click_invalid_count(self):
        with self.assertRaises(ValueError):
            ks.ClickMatcher(count=0)


# =========================================================================== #
# 3. Adapters
# =========================================================================== #
class TestAdapters(unittest.TestCase):
    def test_mock_adapter_block_unblock(self):
        a = ks.MockInputAdapter()
        self.assertFalse(a.blocked)
        a.block()
        self.assertTrue(a.blocked)
        a.block()
        self.assertEqual(a.block_count, 2)
        a.unblock()
        self.assertFalse(a.blocked)
        self.assertEqual(a.unblock_count, 1)
        pf = a.preflight()
        self.assertTrue(pf.available)
        self.assertFalse(pf.live)

    def test_mock_adapter_block_failure(self):
        a = ks.MockInputAdapter(fail_on_block=True)
        with self.assertRaises(ks.AdapterError):
            a.block()
        self.assertFalse(a.blocked)

    def test_dry_run_adapter_preflight(self):
        a = ks.DryRunAdapter()
        self.assertEqual(a.name, "dry-run")
        self.assertFalse(a.is_live)
        self.assertFalse(a.blocked)
        pf = a.preflight()
        self.assertTrue(pf.available)
        self.assertIn("Dry-run", pf.reason)

    @unittest.skipIf(sys.platform == "win32", "non-Windows refusal test")
    def test_windows_adapter_preflight_unavailable_off_windows(self):
        pf = ks.WindowsKeyboardAdapter().preflight()
        self.assertFalse(pf.available)
        self.assertTrue(pf.live)
        self.assertIn("Windows", pf.reason)

    @unittest.skipIf(sys.platform == "win32", "non-Windows refusal test")
    def test_windows_adapter_block_refuses_off_windows(self):
        with self.assertRaises(ks.PlatformUnsupportedError):
            ks.WindowsKeyboardAdapter().block()

    def test_windows_adapter_only_escape_sequence(self):
        with self.assertRaises(ValueError):
            ks.WindowsKeyboardAdapter(hotkey=("ctrl", "q"))

    def test_default_live_adapter_by_platform(self):
        with mock.patch.object(ks.sys, "platform", "win32"):
            self.assertIsInstance(ks.default_live_adapter(), ks.WindowsKeyboardAdapter)
        with mock.patch.object(ks.sys, "platform", "linux"):
            self.assertIsInstance(ks.default_live_adapter(), ks.LinuxXinputAdapter)
        with mock.patch.object(ks.sys, "platform", "darwin"):
            with self.assertRaises(ks.PlatformUnsupportedError):
                ks.default_live_adapter()

    def test_build_adapter_names(self):
        self.assertIsInstance(ks.build_adapter("dry-run"), ks.DryRunAdapter)
        self.assertIsInstance(ks.build_adapter("mock"), ks.MockInputAdapter)
        self.assertIsInstance(ks.build_adapter("windows"), ks.WindowsKeyboardAdapter)
        self.assertIsInstance(ks.build_adapter("linux-xinput"), ks.LinuxXinputAdapter)
        with self.assertRaises(ValueError):
            ks.build_adapter("nope")

    def test_adapter_preflights_list(self):
        pfs = ks.adapter_preflights()
        self.assertEqual(len(pfs), 3)
        self.assertEqual(pfs[0].adapter, "dry-run")
        self.assertTrue(pfs[0].available)

    def test_parse_xinput_keyboards(self):
        boards = ks.parse_xinput_keyboards(SAMPLE_XINPUT)
        self.assertEqual(boards, [(6, "Power Button"), (12, "Logitech USB Receiver Consumer Control"), (14, "AT Translated Set 2 keyboard")])
        # XTEST virtual keyboard is excluded
        self.assertNotIn(5, [b[0] for b in boards])
        # master keyboard (id=3) and pointers are excluded
        self.assertNotIn(3, [b[0] for b in boards])
        self.assertNotIn(10, [b[0] for b in boards])

    def test_parse_xinput_empty(self):
        self.assertEqual(ks.parse_xinput_keyboards("no devices here"), [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux-only adapter")
    def test_linux_adapter_preflight_without_xinput(self):
        a = ks.LinuxXinputAdapter(runner=FakeXinput(""), which=lambda n: None, environ={})
        pf = a.preflight()
        self.assertFalse(pf.available)
        self.assertIn("xinput", pf.reason)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux-only adapter")
    def test_linux_adapter_preflight_with_xinput(self):
        a = ks.LinuxXinputAdapter(runner=FakeXinput(""), which=make_probe(("xinput",)), environ={})
        pf = a.preflight()
        self.assertTrue(pf.available)
        self.assertTrue(pf.live)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux-only adapter")
    def test_linux_adapter_block_and_unblock(self):
        fake = FakeXinput(SAMPLE_XINPUT)
        a = ks.LinuxXinputAdapter(runner=fake, which=make_probe(("xinput",)), environ={})
        a.block()
        self.assertTrue(a.blocked)
        self.assertEqual(fake.disabled, {6, 12, 14})
        self.assertEqual(fake.calls[0], ["xinput", "list"])
        a.unblock()
        self.assertFalse(a.blocked)
        self.assertEqual(fake.disabled, set())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux-only adapter")
    def test_linux_adapter_rolls_back_partial_failure(self):
        fake = FakeXinput(SAMPLE_XINPUT, fail_disable={12})
        a = ks.LinuxXinputAdapter(runner=fake, which=make_probe(("xinput",)), environ={})
        with self.assertRaises(ks.AdapterError):
            a.block()
        self.assertFalse(a.blocked)
        self.assertEqual(fake.disabled, set())  # device 6 re-enabled after 12 failed
        enables = [c for c in fake.calls if c[1] == "enable"]
        self.assertEqual(enables, [["xinput", "enable", "6"]])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux-only adapter")
    def test_linux_adapter_no_keyboards(self):
        fake = FakeXinput("nothing\n")
        a = ks.LinuxXinputAdapter(runner=fake, which=make_probe(("xinput",)), environ={})
        with self.assertRaises(ks.AdapterError):
            a.block()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux-only adapter")
    def test_linux_adapter_list_failure(self):
        fake = FakeXinput("", fail_list=True)
        a = ks.LinuxXinputAdapter(runner=fake, which=make_probe(("xinput",)), environ={})
        with self.assertRaises(ks.AdapterError):
            a.block()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux-only adapter")
    def test_linux_adapter_enable_failure_reported(self):
        fake = FakeXinput(SAMPLE_XINPUT, fail_enable={14})
        a = ks.LinuxXinputAdapter(runner=fake, which=make_probe(("xinput",)), environ={})
        a.block()
        with self.assertRaises(ks.AdapterError):
            a.unblock()
        # failed device stays tracked so a retry can enable it
        self.assertTrue(a.blocked)
        fake.fail_enable.clear()
        a.unblock()
        self.assertFalse(a.blocked)
        self.assertEqual(fake.disabled, set())

    @unittest.skipIf(sys.platform.startswith("linux"), "non-Linux refusal test")
    def test_linux_adapter_refuses_off_linux(self):
        a = ks.LinuxXinputAdapter(runner=FakeXinput(""), which=make_probe(("xinput",)), environ={})
        self.assertFalse(a.preflight().available)


# =========================================================================== #
# 4. KillSwitch core
# =========================================================================== #
class TestKillSwitch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_default_is_dry_run(self):
        k = ks.KillSwitch(home=self.home)
        self.assertTrue(k.dry_run)
        self.assertIsInstance(k.adapter, ks.DryRunAdapter)
        self.assertEqual(k.timeout, 60.0)
        self.assertEqual(k.state, ks.SwitchState.DISARMED)

    def test_arm_release(self):
        k = ks.KillSwitch(timeout=60, home=self.home)
        st = k.arm()
        self.assertEqual(st["state"], "armed")
        self.assertTrue(st["dry_run"])
        self.assertTrue(st["adapter_blocked"])
        self.assertEqual(k.adapter.block_count, 1)
        self.assertGreater(k.remaining(), 0)
        self.assertLessEqual(k.remaining(), 60.0)
        self.assertTrue(k.release("manual"))
        self.assertEqual(k.state, ks.SwitchState.RELEASED)
        self.assertEqual(k.release_reason, "manual")
        self.assertFalse(k.adapter.blocked)
        self.assertEqual(k.adapter.unblock_count, 1)

    def test_release_is_idempotent(self):
        k = ks.KillSwitch(timeout=60)
        self.assertFalse(k.release())
        k.arm()
        self.assertTrue(k.release("manual"))
        self.assertFalse(k.release("hotkey"))
        self.assertEqual(k.release_reason, "manual")

    def test_arm_twice_raises(self):
        k = ks.KillSwitch(timeout=60)
        k.arm()
        with self.assertRaises(ks.AlreadyArmedError):
            k.arm()
        k.release()

    def test_rearm_after_release(self):
        k = ks.KillSwitch(timeout=60)
        k.arm()
        k.release("manual")
        k.arm()
        self.assertEqual(k.state, ks.SwitchState.ARMED)
        k.release("manual")

    def test_timer_started_with_timeout_and_daemon(self):
        timers = []

        def factory(interval, fn):
            t = FakeTimer(interval, fn)
            timers.append(t)
            return t

        k = ks.KillSwitch(timeout=45, timer_factory=factory)
        k.arm()
        self.assertEqual(len(timers), 1)
        self.assertEqual(timers[0].interval, 45.0)
        self.assertTrue(timers[0].started)
        self.assertTrue(timers[0].daemon)
        k.release()
        self.assertTrue(timers[0].cancelled)

    def test_auto_release_on_timeout(self):
        k = ks.KillSwitch(timeout=0.15, home=self.home)
        k.arm()
        self.assertTrue(k.wait(2.0))
        self.assertEqual(k.state, ks.SwitchState.RELEASED)
        self.assertEqual(k.release_reason, "timeout")
        self.assertFalse(k.adapter.blocked)

    def test_arm_failure_leaves_disarmed_and_audited(self):
        adapter = ks.MockInputAdapter(fail_on_block=True)
        k = ks.KillSwitch(timeout=30, adapter=adapter, home=self.home)
        with self.assertRaises(ks.AdapterError):
            k.arm()
        self.assertEqual(k.state, ks.SwitchState.DISARMED)
        events = [e for e in util.read_audit(self.home, 50) if e.get("event") == "arm_failed"]
        self.assertEqual(len(events), 1)
        self.assertIn("mock", events[0]["error"])

    def test_unblock_failure_marks_release_failed_not_released(self):
        adapter = ks.MockInputAdapter(fail_on_unblock=True)
        k = ks.KillSwitch(timeout=30, adapter=adapter, home=self.home)
        k.arm()
        self.assertFalse(k.release("manual"))
        self.assertEqual(k.state, ks.SwitchState.RELEASE_FAILED)
        self.assertTrue(adapter.blocked)
        self.assertIsNone(k.released_at)
        self.assertIn("mock", k.last_adapter_error)
        st = k.status()
        self.assertEqual(st["state"], "release_failed")
        self.assertTrue(st["adapter_blocked"])
        self.assertIn("잠금 해제 실패", ks.render_status(st))
        events = util.read_audit(self.home, 50)
        self.assertEqual(
            len([e for e in events if e.get("event") == "adapter_unblock_failed"]), 1
        )
        self.assertEqual(len([e for e in events if e.get("event") == "release_failed"]), 1)
        # A failed release is not terminal: calling release() again retries.
        adapter.fail_on_unblock = False
        self.assertTrue(k.release("manual"))
        self.assertEqual(k.state, ks.SwitchState.RELEASED)
        self.assertFalse(adapter.blocked)
        self.assertEqual(adapter.unblock_count, 2)

    def test_release_failed_blocks_rearm_and_wakes_waiters(self):
        adapter = ks.MockInputAdapter(fail_on_unblock=True)
        k = ks.KillSwitch(timeout=30, adapter=adapter, home=self.home)
        k.arm()
        self.assertFalse(k.release("manual"))
        self.assertTrue(k.wait(0))  # waiters are woken so callers can report failure
        with self.assertRaises(ks.AlreadyArmedError):
            k.arm()
        self.assertEqual(k.state, ks.SwitchState.RELEASE_FAILED)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux-only adapter")
    def test_linux_unblock_failure_stays_failed_then_retry_succeeds(self):
        fake = FakeXinput(SAMPLE_XINPUT, fail_enable={14})
        adapter = ks.LinuxXinputAdapter(runner=fake, which=make_probe(("xinput",)), environ={})
        k = ks.KillSwitch(
            timeout=30, dry_run=False, adapter=adapter, confirm_live=True, home=self.home
        )
        k.arm()
        self.assertTrue(adapter.blocked)
        self.assertFalse(k.release("timeout"))
        self.assertEqual(k.state, ks.SwitchState.RELEASE_FAILED)
        self.assertTrue(adapter.blocked)
        self.assertIn("14", str(k.last_adapter_error))
        self.assertEqual(fake.disabled, {14})  # only the failing device stays disabled
        fake.fail_enable.clear()
        self.assertTrue(k.release("manual"))
        self.assertEqual(k.state, ks.SwitchState.RELEASED)
        self.assertFalse(adapter.blocked)
        self.assertEqual(fake.disabled, set())

    def test_hotkey_release(self):
        k = ks.KillSwitch(timeout=60, home=self.home)
        k.arm()
        self.assertFalse(k.feed_key("esc"))
        self.assertFalse(k.feed_key("esc"))
        self.assertTrue(k.feed_key("esc"))
        self.assertEqual(k.release_reason, "hotkey")
        self.assertEqual(k.state, ks.SwitchState.RELEASED)

    def test_click_release(self):
        k = ks.KillSwitch(timeout=60, home=self.home)
        k.arm()
        self.assertFalse(k.feed_click("left"))
        self.assertFalse(k.feed_click("left"))
        self.assertTrue(k.feed_click("left"))
        self.assertEqual(k.release_reason, "mouse_click")

    def test_ui_release(self):
        k = ks.KillSwitch(timeout=60, home=self.home)
        k.arm()
        self.assertTrue(k.ui_release())
        self.assertEqual(k.release_reason, "ui_click")

    def test_feed_ignored_when_not_armed(self):
        k = ks.KillSwitch(timeout=60)
        self.assertFalse(k.feed_key("esc"))
        self.assertFalse(k.feed_click("left"))

    def test_sigint_handler_releases(self):
        k = ks.KillSwitch(timeout=60, home=self.home)
        k.arm()
        k.handle_sigint(signal.SIGINT, None)
        self.assertEqual(k.state, ks.SwitchState.RELEASED)
        self.assertEqual(k.release_reason, "sigint")

    def test_install_and_restore_sigint_handler(self):
        original = signal.getsignal(signal.SIGINT)
        k = ks.KillSwitch(timeout=60)
        try:
            self.assertTrue(k.install_sigint_handler())
            self.assertEqual(signal.getsignal(signal.SIGINT), k.handle_sigint)
            k.install_sigint_handler()
            self.assertEqual(signal.getsignal(signal.SIGINT), k.handle_sigint)
        finally:
            k.restore_sigint_handler()
        self.assertIs(signal.getsignal(signal.SIGINT), original)

    def test_context_manager_arms_and_releases(self):
        with ks.KillSwitch(timeout=60, home=self.home) as k:
            self.assertEqual(k.state, ks.SwitchState.ARMED)
            self.assertTrue(k.adapter.blocked)
        self.assertEqual(k.state, ks.SwitchState.RELEASED)
        self.assertEqual(k.release_reason, "context_exit")
        self.assertFalse(k.adapter.blocked)

    def test_audit_log_arm_and_release(self):
        k = ks.KillSwitch(timeout=60, home=self.home)
        k.arm()
        k.release("hotkey")
        events = util.read_audit(self.home, 50)
        names = [e["event"] for e in events]
        self.assertEqual(names, ["armed", "released"])
        self.assertEqual(events[0]["timeout"], 60.0)
        self.assertEqual(events[0]["adapter"], "dry-run")
        self.assertEqual(events[0]["component"], "killswitch")
        self.assertEqual(events[1]["reason"], "hotkey")
        self.assertTrue(events[1]["dry_run"])

    def test_no_home_means_no_audit_file(self):
        k = ks.KillSwitch(timeout=60)
        self.assertFalse(k._audit)
        k.arm()
        k.release()

    def test_stats_after_release(self):
        k = ks.KillSwitch(timeout=60, home=self.home)
        k.arm()
        k.release("manual")
        st = k.status()
        self.assertEqual(st["state"], "released")
        self.assertEqual(st["remaining"], 0.0)
        self.assertIsNone(st["deadline"])
        self.assertIsNotNone(st["released_at"])

    def test_live_requires_confirm(self):
        with self.assertRaises(ks.SafetyError):
            ks.KillSwitch(timeout=60, dry_run=False, adapter=FakeLiveAdapter(), confirm_live=False)

    def test_live_rejects_non_live_adapter(self):
        with self.assertRaises(ks.SafetyError):
            ks.KillSwitch(timeout=60, dry_run=False, adapter=ks.MockInputAdapter(), confirm_live=True)

    def test_live_refuses_unavailable_adapter(self):
        with self.assertRaises(ks.PlatformUnsupportedError) as ctx:
            ks.KillSwitch(timeout=60, dry_run=False, adapter=FakeLiveAdapter(available=False), confirm_live=True)
        self.assertIn("fake hint", str(ctx.exception))

    def test_live_adapter_runs_when_confirmed(self):
        adapter = FakeLiveAdapter(available=True)
        k = ks.KillSwitch(timeout=60, dry_run=False, adapter=adapter, confirm_live=True, home=self.home)
        self.assertFalse(k.dry_run)
        k.arm()
        self.assertTrue(adapter.blocked)
        self.assertEqual(adapter.block_count, 1)
        k.release("manual")
        self.assertFalse(adapter.blocked)
        events = util.read_audit(self.home, 50)
        self.assertFalse(events[0]["dry_run"])

    def test_dry_run_rejects_live_adapter(self):
        with self.assertRaises(ks.SafetyError):
            ks.KillSwitch(timeout=60, dry_run=True, adapter=FakeLiveAdapter(), confirm_live=True)

    def test_on_release_callback(self):
        seen = []
        k = ks.KillSwitch(timeout=60, on_release=seen.append)
        k.arm()
        k.release("manual")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["release_reason"], "manual")

    def test_on_release_callback_exception_is_swallowed(self):
        def boom(_status):
            raise RuntimeError("boom")

        k = ks.KillSwitch(timeout=60, on_release=boom)
        k.arm()
        self.assertTrue(k.release("manual"))

    def test_adapter_recovery_callback_releases(self):
        k = ks.KillSwitch(timeout=60)
        k.arm()
        k._on_adapter_recovery("hotkey")
        self.assertEqual(k.state, ks.SwitchState.RELEASED)
        self.assertEqual(k.release_reason, "hotkey")

    def test_invalid_timeout_in_constructor(self):
        for bad in (0, -1, None, 601):
            with self.assertRaises(ks.InvalidTimeoutError):
                ks.KillSwitch(timeout=bad)

    def test_render_status_variants(self):
        k = ks.KillSwitch(timeout=60, home=self.home)
        self.assertIn("대기(disarmed)", ks.render_status(k.status()))
        k.arm()
        armed = ks.render_status(k.status())
        self.assertIn("DRY-RUN", armed)
        self.assertIn("자동 해제까지", armed)
        self.assertIn("Esc×3", armed)
        k.release("manual")
        released = ks.render_status(k.status())
        self.assertIn("해제됨", released)
        self.assertIn("reason=manual", released)
        live_like = dict(k.status(), dry_run=False)
        self.assertIn("LIVE", ks.render_status(live_like))

    def test_ui_text_format(self):
        text = release_ui.ui_text(12.34, 60, dry_run=True)
        self.assertIn("DRY-RUN", text)
        self.assertIn("12.3초", text)
        self.assertIn("60초", text)
        live_text = release_ui.ui_text(0, 60, dry_run=False)
        self.assertIn("LIVE", live_text)


# =========================================================================== #
# 5. Environment + mode availability
# =========================================================================== #
class TestEnvironment(unittest.TestCase):
    def test_detect_windows_with_sandbox(self):
        env = windows_env(sandbox=True, tools=("mstsc.exe", "powershell.exe"))
        self.assertEqual(env.system, "Windows")
        self.assertEqual(env.session_type, "windows")
        self.assertFalse(env.is_wsl)
        self.assertTrue(env.tools["windows_sandbox"])
        self.assertTrue(env.tools["powershell"])
        self.assertTrue(env.tools["rdp_client"])
        self.assertEqual(ws.recommend_mode(env), "win-sandbox")

    def test_detect_windows_without_sandbox(self):
        env = windows_env(sandbox=False)
        self.assertFalse(env.tools["windows_sandbox"])
        self.assertEqual(ws.recommend_mode(env), "win-virtual-desktop")
        av = ws.mode_availability("win-sandbox", env)
        self.assertTrue(av.available)
        self.assertTrue(any("WindowsSandbox.exe" in h for h in av.hints))

    def test_detect_wsl(self):
        env = wsl_env(sandbox=True)
        self.assertTrue(env.is_wsl)
        self.assertEqual(env.session_type, "wsl")
        self.assertTrue(env.tools["windows_sandbox"])
        self.assertEqual(ws.recommend_mode(env), "win-sandbox")
        self.assertTrue(any("WSL" in n for n in env.notes))

    def test_detect_wsl_without_sandbox(self):
        env = wsl_env(sandbox=False)
        self.assertEqual(ws.recommend_mode(env), "win-virtual-desktop")

    def test_detect_linux_wayland(self):
        env = ws.detect_environment(
            system="Linux",
            release="6.8.0",
            environ={"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0"},
            which=make_probe(("Xvfb", "xinput")),
            path_exists=lambda p: False,
            find_spec=lambda n: False,
        )
        self.assertEqual(env.session_type, "wayland")
        self.assertTrue(env.tools["xvfb"])
        self.assertTrue(env.tools["xinput"])
        self.assertEqual(ws.recommend_mode(env), "linux-xvfb")
        self.assertTrue(any("Wayland" in n for n in env.notes))

    def test_detect_linux_x11(self):
        env = ws.detect_environment(
            system="Linux", release="6.8.0", environ={"DISPLAY": ":0"},
            which=make_probe(("xfreerdp",)), path_exists=lambda p: False, find_spec=lambda n: False,
        )
        self.assertEqual(env.session_type, "x11")
        self.assertTrue(env.tools["rdp_client"])

    def test_detect_linux_tty(self):
        env = linux_env()
        self.assertEqual(env.session_type, "tty")
        self.assertFalse(any(env.tools.values()))

    def test_detect_macos(self):
        env = mac_env()
        self.assertEqual(env.session_type, "macos")
        self.assertTrue(any("macOS" in n for n in env.notes))
        self.assertEqual(ws.recommend_mode(env), "rdp")
        self.assertFalse(ws.mode_availability("win-sandbox", env).available)
        self.assertFalse(ws.mode_availability("linux-xvfb", env).available)
        self.assertTrue(ws.mode_availability("rdp", env).available)

    def test_detect_environment_to_dict(self):
        d = linux_env().to_dict()
        self.assertEqual(set(d), {"system", "is_wsl", "session_type", "tools", "notes"})
        self.assertEqual(set(d["tools"]), set(ws.TOOL_KEYS))

    def test_availability_linux_modes(self):
        env = linux_env()
        self.assertFalse(ws.mode_availability("win-sandbox", env).available)
        self.assertFalse(ws.mode_availability("win-virtual-desktop", env).available)
        self.assertTrue(ws.mode_availability("rdp", env).available)
        xvfb = ws.mode_availability("linux-xvfb", env)
        self.assertTrue(xvfb.available)
        self.assertTrue(any("sudo apt install xvfb" in h for h in xvfb.hints))

    def test_availability_wsl_windows_modes(self):
        env = wsl_env(sandbox=True)
        sb = ws.mode_availability("win-sandbox", env)
        self.assertTrue(sb.available)
        self.assertTrue(any("explorer.exe" in h for h in sb.hints))
        vd = ws.mode_availability("win-virtual-desktop", env)
        self.assertTrue(vd.available)
        self.assertTrue(any("PowerShell" in r or "PowerShell" in h for r in vd.reasons + vd.hints))

    def test_availability_rdp_honest_loopback_hint(self):
        av = ws.mode_availability("rdp", linux_env())
        self.assertTrue(av.available)
        self.assertTrue(any("루프백" in h for h in av.hints))

    def test_availability_unknown_mode(self):
        with self.assertRaises(ValueError):
            ws.mode_availability("bogus", linux_env())

    def test_mode_registry_has_four_modes(self):
        self.assertEqual(list(ws.MODES), ["win-sandbox", "win-virtual-desktop", "rdp", "linux-xvfb"])

    def test_build_mode_rows_and_table(self):
        state = {"mode": "rdp", "generated": {"rdp": {"dir": "/tmp/x", "files": ["ai-desk.rdp"], "created_at": ""}}}
        rows = ws.build_mode_rows(linux_env(), state)
        self.assertEqual(len(rows), 4)
        by_id = {r["id"]: r for r in rows}
        self.assertTrue(by_id["linux-xvfb"]["recommended"])
        self.assertTrue(by_id["rdp"]["initialized"])
        self.assertTrue(by_id["rdp"]["active"])
        self.assertFalse(by_id["win-sandbox"]["available"])
        table = ws.format_mode_table(rows)
        self.assertIn("[사용가능]", table)
        self.assertIn("[사용불가]", table)
        self.assertIn("생성 위치: /tmp/x", table)
        self.assertIn("win-sandbox", table)


# =========================================================================== #
# 6. Generators
# =========================================================================== #
class TestGenerators(unittest.TestCase):
    def test_unknown_mode(self):
        with self.assertRaises(ValueError):
            ws.generate_artifacts("bogus")

    # -- Windows Sandbox ---------------------------------------------------- #
    def test_win_sandbox_defaults_locked_down(self):
        files, warnings = ws.generate_artifacts("win-sandbox")
        self.assertEqual(warnings, [])
        by_name = {f.name: f for f in files}
        self.assertEqual(list(by_name), ["ai-sandbox.wsb", "open-sandbox.cmd"])
        wsb = by_name["ai-sandbox.wsb"].content
        root = ET.fromstring(wsb)
        self.assertEqual(root.findtext("Networking"), "Disable")
        self.assertEqual(root.findtext("ClipboardRedirection"), "Disable")
        self.assertIsNone(root.find("MappedFolders"))
        self.assertIsNone(root.find("LogonCommand"))
        self.assertIn('start "" "%~dp0ai-sandbox.wsb"', by_name["open-sandbox.cmd"].content)

    def test_win_sandbox_options(self):
        opts = ws.WorkspaceOptions(
            shared_folder=r"C:\shared\ai exchange",
            shared_write=False,
            allow_network=True,
            allow_clipboard=True,
            command='echo "hi" & <calc> > out.txt',
        )
        files, _ = ws.generate_artifacts("win-sandbox", opts)
        root = ET.fromstring(files[0].content)
        self.assertEqual(root.findtext("Networking"), "Enable")
        self.assertEqual(root.findtext("ClipboardRedirection"), "Enable")
        folder = root.find("MappedFolders/MappedFolder")
        self.assertEqual(folder.findtext("HostFolder"), r"C:\shared\ai exchange")
        self.assertEqual(folder.findtext("ReadOnly"), "true")
        self.assertEqual(folder.findtext("SandboxFolder"), r"C:\Users\WDAGUtilityAccount\Desktop\shared")
        # XML escaping round-trips the exact command text
        self.assertEqual(root.findtext("LogonCommand/Command"), 'echo "hi" & <calc> > out.txt')

    def test_win_sandbox_shared_write(self):
        opts = ws.WorkspaceOptions(shared_folder=r"D:\ai-share", shared_write=True)
        files, _ = ws.generate_artifacts("win-sandbox", opts)
        root = ET.fromstring(files[0].content)
        self.assertEqual(root.findtext("MappedFolders/MappedFolder/ReadOnly"), "false")

    def test_win_sandbox_rejects_non_windows_path(self):
        for bad in ("/mnt/c/shared", "shared", r"C:relative"):
            with self.assertRaises(ValueError):
                ws.generate_artifacts("win-sandbox", ws.WorkspaceOptions(shared_folder=bad))

    def test_win_sandbox_strips_illegal_xml_control_chars(self):
        opts = ws.WorkspaceOptions(command="echo\x00 hi\x07")
        files, _ = ws.generate_artifacts("win-sandbox", opts)
        root = ET.fromstring(files[0].content)
        self.assertEqual(root.findtext("LogonCommand/Command"), "echo hi")

    # -- Windows virtual desktop ------------------------------------------- #
    def test_win_virtual_desktop_scripts(self):
        files, warnings = ws.generate_artifacts("win-virtual-desktop")
        self.assertEqual(warnings, [])
        by_name = {f.name: f.content for f in files}
        self.assertEqual(
            set(by_name), {"goto-ai.ps1", "goto-human.ps1", "new-desktop.ps1", "close-desktop.ps1"}
        )
        self.assertIn("0x5B, 0x11, 0x27", by_name["goto-ai.ps1"])
        self.assertIn("0x5B, 0x11, 0x25", by_name["goto-human.ps1"])
        self.assertIn("0x5B, 0x11, 0x44", by_name["new-desktop.ps1"])
        self.assertIn("0x5B, 0x11, 0x73", by_name["close-desktop.ps1"])
        for content in by_name.values():
            self.assertIn("keybd_event", content)
            self.assertIn("review before running", content)

    def test_win_virtual_desktop_ai_command_quoted(self):
        opts = ws.WorkspaceOptions(ai_command="code --folder it's here")
        files, _ = ws.generate_artifacts("win-virtual-desktop", opts)
        by_name = {f.name: f.content for f in files}
        self.assertIn("launch-ai-app.ps1", by_name)
        self.assertIn("$hadCommand = 'code --folder it''s here'", by_name["launch-ai-app.ps1"])

    def test_ps_quote(self):
        self.assertEqual(ws.ps_quote("plain"), "'plain'")
        self.assertEqual(ws.ps_quote("it's"), "'it''s'")
        self.assertEqual(ws.ps_quote("a\nb"), "'a\nb'")

    # -- RDP ---------------------------------------------------------------- #
    def test_rdp_requires_address(self):
        with self.assertRaises(ValueError) as ctx:
            ws.generate_artifacts("rdp")
        self.assertIn("--address", str(ctx.exception))

    def test_rdp_defaults_safe(self):
        files, _ = ws.generate_artifacts("rdp", ws.WorkspaceOptions(address="192.168.0.10"))
        by_name = {f.name: f for f in files}
        self.assertEqual(list(by_name), ["ai-desk.rdp", "launch-rdp.cmd"])
        rdp = by_name["ai-desk.rdp"].content
        self.assertIn("full address:s:192.168.0.10", rdp)
        self.assertIn("redirectclipboard:i:0", rdp)
        self.assertIn("redirectprinters:i:0", rdp)
        self.assertIn("redirectdrives:i:0", rdp)
        self.assertIn("prompt for credentials:i:1", rdp)
        self.assertIn("screen mode id:i:2", rdp)
        self.assertNotIn("server port", rdp)
        self.assertNotIn("password", rdp.lower())
        self.assertIn("mstsc.exe", by_name["launch-rdp.cmd"].content)

    def test_rdp_with_port_clipboard_multimon(self):
        opts = ws.WorkspaceOptions(address="ai-vm.local:3390", allow_clipboard=True, multimon=True)
        files, _ = ws.generate_artifacts("rdp", opts)
        rdp = files[0].content
        self.assertIn("full address:s:ai-vm.local", rdp)
        self.assertIn("server port:i:3390", rdp)
        self.assertIn("redirectclipboard:i:1", rdp)
        self.assertIn("use multimon:i:1", rdp)

    def test_parse_rdp_address(self):
        self.assertEqual(ws.parse_rdp_address("host.name"), ("host.name", None))
        self.assertEqual(ws.parse_rdp_address("10.0.0.5:3389"), ("10.0.0.5", 3389))

    def test_parse_rdp_address_invalid(self):
        for bad in ("", "   ", "http://x", "host:abc", "host:70000", "::1", "-bad", "bad host", "a..b?"):
            with self.assertRaises(ValueError):
                ws.parse_rdp_address(bad)

    # -- Linux Xvfb --------------------------------------------------------- #
    def test_linux_xvfb_defaults(self):
        files, warnings = ws.generate_artifacts("linux-xvfb")
        self.assertEqual(warnings, [])
        self.assertEqual([f.name for f in files], ["run-ai-display.sh"])
        script = files[0]
        self.assertTrue(script.executable)
        c = script.content
        self.assertTrue(c.startswith("#!/usr/bin/env bash"))
        self.assertIn("set -euo pipefail", c)
        self.assertIn("Xvfb \":$DISPLAY_NUM\" -screen 0 \"$GEOMETRY\" -nolisten tcp", c)
        self.assertIn("HAD_DISPLAY_NUM:-99", c)
        self.assertIn("HAD_GEOMETRY:-1920x1080x24", c)
        self.assertIn("trap cleanup EXIT INT TERM", c)
        self.assertIn("sudo apt install xvfb", c)
        self.assertNotIn("AI_CMD='", c)

    def test_linux_xvfb_custom_display_geometry_ai_command(self):
        opts = ws.WorkspaceOptions(display=42, width=1280, height=720, ai_command="code --new-window 'a b'")
        files, _ = ws.generate_artifacts("linux-xvfb", opts)
        c = files[0].content
        self.assertIn("HAD_DISPLAY_NUM:-42", c)
        self.assertIn("HAD_GEOMETRY:-1280x720x24", c)
        self.assertIn("AI_CMD='code --new-window '\"'\"'a b'\"'\"''", c)

    def test_linux_xvfb_vnc_script_localhost_only(self):
        files, _ = ws.generate_artifacts("linux-xvfb", ws.WorkspaceOptions(vnc=True))
        by_name = {f.name: f for f in files}
        self.assertEqual(set(by_name), {"run-ai-display.sh", "view-vnc.sh"})
        vnc = by_name["view-vnc.sh"]
        self.assertTrue(vnc.executable)
        c = vnc.content
        self.assertIn("x11vnc", c)
        self.assertIn("-localhost", c)
        self.assertIn("127.0.0.1:6080 127.0.0.1:5900", c)
        self.assertIn("127.0.0.1:6080/vnc.html", c)
        self.assertNotIn("0.0.0.0", c)

    def test_sh_quote(self):
        self.assertEqual(ws.sh_quote("plain"), "'plain'")
        self.assertEqual(ws.sh_quote("a b"), "'a b'")
        self.assertEqual(ws.sh_quote("it's"), "'it'\"'\"'s'")

    def test_option_range_validation(self):
        with self.assertRaises(ValueError):
            ws.generate_artifacts("linux-xvfb", ws.WorkspaceOptions(display=0))
        with self.assertRaises(ValueError):
            ws.generate_artifacts("linux-xvfb", ws.WorkspaceOptions(width=100))
        with self.assertRaises(ValueError):
            ws.generate_artifacts("rdp", ws.WorkspaceOptions(address="10.0.0.1", height=99999))

    def test_ignored_option_warnings(self):
        _, warnings = ws.generate_artifacts("linux-xvfb", ws.WorkspaceOptions(shared_folder=r"C:\x", command="calc"))
        self.assertEqual(len(warnings), 1)
        self.assertIn("--shared-folder", warnings[0])
        self.assertIn("--command", warnings[0])

        _, warnings = ws.generate_artifacts("win-sandbox", ws.WorkspaceOptions(address="10.0.0.1"))
        self.assertIn("--address", warnings[0])

        _, warnings = ws.generate_artifacts("rdp", ws.WorkspaceOptions(address="10.0.0.1", vnc=True))
        self.assertIn("--vnc", warnings[0])

        _, warnings = ws.generate_artifacts("win-sandbox", ws.WorkspaceOptions(allow_clipboard=True))
        self.assertEqual(warnings, [])


# =========================================================================== #
# 7. State + operations + HUD
# =========================================================================== #
class TestWorkspaceOperations(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.linux = linux_env()

    def tearDown(self):
        self._tmp.cleanup()

    def test_default_state(self):
        st = ws.load_state(self.home)
        self.assertEqual(st["side"], "human")
        self.assertIsNone(st["mode"])
        self.assertEqual(st["generated"], {})
        self.assertEqual(st["version"], ws.STATE_VERSION)

    def test_state_roundtrip(self):
        st = ws.default_state()
        st["mode"] = "rdp"
        st["side"] = "ai"
        st["generated"]["rdp"] = {"dir": "/x", "files": ["ai-desk.rdp"], "created_at": "t"}
        ws.save_state(self.home, st)
        loaded = ws.load_state(self.home)
        self.assertEqual(loaded["mode"], "rdp")
        self.assertEqual(loaded["side"], "ai")
        self.assertEqual(loaded["generated"]["rdp"]["files"], ["ai-desk.rdp"])

    def test_state_corrupt_raises(self):
        (self.home / "state.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(ws.StateError):
            ws.load_state(self.home)

    def test_state_invalid_schema(self):
        (self.home / "state.json").write_text(json.dumps({"side": "bob"}), encoding="utf-8")
        with self.assertRaises(ws.StateError):
            ws.load_state(self.home)
        (self.home / "state.json").write_text(json.dumps({"mode": "nope"}), encoding="utf-8")
        with self.assertRaises(ws.StateError):
            ws.load_state(self.home)
        (self.home / "state.json").write_text(json.dumps(["list"]), encoding="utf-8")
        with self.assertRaises(ws.StateError):
            ws.load_state(self.home)

    def test_state_keeps_history_bounded(self):
        st = ws.default_state()
        st["history"] = [{"i": i} for i in range(ws.HISTORY_LIMIT + 20)]
        ws.save_state(self.home, st)
        loaded = ws.load_state(self.home)
        self.assertEqual(len(loaded["history"]), ws.HISTORY_LIMIT)

    def test_init_linux_xvfb(self):
        res = ws.init_workspace(self.home, "linux-xvfb", ws.WorkspaceOptions(vnc=True), env=self.linux)
        self.assertEqual(res.mode, "linux-xvfb")
        self.assertTrue(res.recommended)
        self.assertEqual(res.relative_files, ["run-ai-display.sh", "view-vnc.sh"])
        self.assertEqual(res.warnings, [])
        out_dir = self.home / "generated" / "linux-xvfb"
        self.assertTrue((out_dir / "run-ai-display.sh").exists())
        self.assertTrue((out_dir / "view-vnc.sh").exists())
        mode_bits = os.stat(out_dir / "run-ai-display.sh").st_mode
        self.assertTrue(mode_bits & stat.S_IXUSR)
        state = ws.load_state(self.home)
        self.assertEqual(state["mode"], "linux-xvfb")
        self.assertEqual(state["side"], "human")
        self.assertEqual(state["generated"]["linux-xvfb"]["files"], ["run-ai-display.sh", "view-vnc.sh"])
        self.assertEqual(state["history"][-1]["event"], "init")
        self.assertTrue((self.home / "generated" / "hud.html").exists())
        events = util.read_audit(self.home, 20)
        self.assertEqual(events[-1]["component"], "workspace")
        self.assertEqual(events[-1]["event"], "init")

    def test_init_default_mode_picks_recommended(self):
        res = ws.init_workspace(self.home, None, None, env=self.linux)
        self.assertEqual(res.mode, "linux-xvfb")

    def test_init_darwin_default_requires_rdp_address(self):
        with self.assertRaises(ValueError):
            ws.init_workspace(self.home, None, None, env=mac_env())
        res = ws.init_workspace(self.home, None, ws.WorkspaceOptions(address="10.0.0.7"), env=mac_env())
        self.assertEqual(res.mode, "rdp")
        self.assertTrue(res.recommended)

    def test_init_refuses_unavailable_platform_mode(self):
        with self.assertRaises(ws.WorkspaceError) as ctx:
            ws.init_workspace(self.home, "win-sandbox", None, env=self.linux)
        self.assertIn("Windows 전용", str(ctx.exception))
        self.assertFalse((self.home / "generated" / "win-sandbox").exists())

    def test_init_win_sandbox_on_windows_env(self):
        res = ws.init_workspace(
            self.home, "win-sandbox",
            ws.WorkspaceOptions(shared_folder=r"C:\shared\ai"), env=windows_env(),
        )
        self.assertTrue((self.home / "generated" / "win-sandbox" / "ai-sandbox.wsb").exists())
        self.assertTrue((self.home / "generated" / "win-sandbox" / "open-sandbox.cmd").exists())
        self.assertEqual(res.relative_files, ["ai-sandbox.wsb", "open-sandbox.cmd"])

    def test_init_wsl_can_generate_windows_modes(self):
        res = ws.init_workspace(self.home, "win-virtual-desktop", None, env=wsl_env())
        self.assertIn("goto-ai.ps1", res.relative_files)

    def test_init_invalid_mode(self):
        with self.assertRaises(ws.WorkspaceError):
            ws.init_workspace(self.home, "bogus", None, env=self.linux)

    def test_init_rdp_requires_address(self):
        with self.assertRaises(ValueError):
            ws.init_workspace(self.home, "rdp", ws.WorkspaceOptions(), env=self.linux)
        self.assertFalse((self.home / "generated" / "rdp").exists())

    def test_init_collects_ignored_option_warnings(self):
        res = ws.init_workspace(
            self.home, "linux-xvfb", ws.WorkspaceOptions(shared_folder=r"C:\x"), env=self.linux
        )
        self.assertEqual(len(res.warnings), 1)
        self.assertIn("--shared-folder", res.warnings[0])

    def test_init_never_executes_anything(self):
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("must not run")), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("must not run")), \
                mock.patch.object(os, "system", side_effect=AssertionError("must not run")):
            ws.init_workspace(self.home, "linux-xvfb", ws.WorkspaceOptions(vnc=True), env=self.linux)
            ws.init_workspace(self.home, "rdp", ws.WorkspaceOptions(address="10.0.0.1"), env=self.linux)
            ws.switch_workspace(self.home, "ai", env=self.linux)

    def test_switch_before_init_errors(self):
        with self.assertRaises(ws.WorkspaceError) as ctx:
            ws.switch_workspace(self.home, "ai", env=self.linux)
        self.assertIn("init-sandbox", str(ctx.exception))

    def test_switch_flow(self):
        ws.init_workspace(self.home, "linux-xvfb", None, env=self.linux)
        res = ws.switch_workspace(self.home, "ai", env=self.linux)
        self.assertEqual(res.side, "ai")
        self.assertEqual(res.mode, "linux-xvfb")
        self.assertEqual(res.missing_files, [])
        self.assertTrue(any("run-ai-display.sh" in line for line in res.instructions))
        state = ws.load_state(self.home)
        self.assertEqual(state["side"], "ai")
        self.assertEqual(state["history"][-1], {
            **state["history"][-1], "event": "switch", "mode": "linux-xvfb", "side": "ai"
        })
        hud = Path(res.hud_path).read_text(encoding="utf-8")
        self.assertIn("AI 전용 작업공간", hud)
        self.assertIn("side-ai", hud)
        events = util.read_audit(self.home, 20)
        self.assertEqual(events[-1]["event"], "switch")
        self.assertEqual(events[-1]["side"], "ai")

        res2 = ws.switch_workspace(self.home, "human", env=self.linux)
        self.assertEqual(res2.side, "human")
        hud2 = Path(res2.hud_path).read_text(encoding="utf-8")
        self.assertIn("사람 작업창", hud2)
        self.assertIn("side-human", hud2)

    def test_switch_invalid_side(self):
        ws.init_workspace(self.home, "linux-xvfb", None, env=self.linux)
        with self.assertRaises(ws.WorkspaceError):
            ws.switch_workspace(self.home, "bob", env=self.linux)

    def test_switch_uninitialized_mode(self):
        ws.init_workspace(self.home, "linux-xvfb", None, env=self.linux)
        with self.assertRaises(ws.WorkspaceError) as ctx:
            ws.switch_workspace(self.home, "ai", mode="rdp", env=self.linux)
        self.assertIn("초기화되지 않", str(ctx.exception))

    def test_switch_to_other_initialized_mode(self):
        ws.init_workspace(self.home, "linux-xvfb", None, env=self.linux)
        ws.init_workspace(self.home, "rdp", ws.WorkspaceOptions(address="192.168.0.20"), env=self.linux)
        res = ws.switch_workspace(self.home, "ai", mode="rdp", env=self.linux)
        self.assertEqual(res.mode, "rdp")
        state = ws.load_state(self.home)
        self.assertEqual(state["mode"], "rdp")
        self.assertTrue(any("launch-rdp.cmd" in line for line in res.instructions))

    def test_switch_reports_missing_files(self):
        ws.init_workspace(self.home, "linux-xvfb", None, env=self.linux)
        (self.home / "generated" / "linux-xvfb" / "run-ai-display.sh").unlink()
        res = ws.switch_workspace(self.home, "ai", env=self.linux)
        self.assertEqual(res.missing_files, ["run-ai-display.sh"])

    def test_instructions_cover_all_modes_and_sides(self):
        for mode_id, opts, env in [
            ("win-sandbox", None, windows_env()),
            ("win-virtual-desktop", ws.WorkspaceOptions(ai_command="code"), windows_env()),
            ("rdp", ws.WorkspaceOptions(address="10.0.0.2"), self.linux),
            ("linux-xvfb", ws.WorkspaceOptions(vnc=True), self.linux),
        ]:
            ws.init_workspace(self.home, mode_id, opts, env=env)
            for side in ("ai", "human"):
                res = ws.switch_workspace(self.home, side, env=env)
                self.assertTrue(res.instructions, f"{mode_id}/{side} has no instructions")
                self.assertEqual(res.mode, mode_id)
                self.assertEqual(res.missing_files, [])

    # -- HUD ---------------------------------------------------------------- #
    def test_format_hud_color_and_plain(self):
        st = {"side": "ai", "mode": "linux-xvfb", "generated": {}}
        colored = ws.format_hud(st, self.linux, color=True)
        plain = ws.format_hud(st, self.linux, color=False)
        self.assertIn("AI WORKSPACE", plain)
        self.assertIn("AI 전용 작업공간", plain)
        self.assertIn("switch human", plain)
        self.assertNotIn("\x1b[", plain)
        self.assertIn("\x1b[", colored)
        self.assertEqual(ANSI_RE.sub("", colored), plain)

    def test_format_hud_human_and_uninitialized(self):
        st = {"side": "human", "mode": None, "generated": {}}
        text = ws.format_hud(st, color=False)
        self.assertIn("HUMAN DESK", text)
        self.assertIn("미초기화", text)
        self.assertIn("switch ai", text)

    def test_format_hud_invalid_side_defaults_human(self):
        text = ws.format_hud({"side": "bob", "mode": "rdp"}, color=False)
        self.assertIn("HUMAN DESK", text)

    def test_render_hud_html_ai(self):
        st = {
            "side": "ai",
            "mode": "linux-xvfb",
            "generated": {"linux-xvfb": {"dir": "/x", "files": ["run-ai-display.sh"], "created_at": ""}},
        }
        doc = ws.render_hud_html(st, self.linux)
        self.assertIn("AI 전용 작업공간", doc)
        self.assertIn('class="side-ai"', doc)
        self.assertIn("run-ai-display.sh", doc)
        self.assertIn("switch human", doc)
        self.assertNotIn("http://", doc.replace("http://127.0.0.1", ""))  # no external assets
        self.assertNotIn("<script", doc.lower())

    def test_render_hud_html_human(self):
        st = {"side": "human", "mode": "rdp", "generated": {}}
        doc = ws.render_hud_html(st, None)
        self.assertIn("사람 작업창", doc)
        self.assertIn('class="side-human"', doc)
        self.assertIn("아직 생성된 파일이 없습니다", doc)

    def test_render_hud_html_escapes_untrusted_values(self):
        st = {
            "side": "ai",
            "mode": "<script>alert(1)</script>",
            "generated": {},
        }
        doc = ws.render_hud_html(st, None)
        self.assertNotIn("<script>alert(1)</script>", doc)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", doc)

        st2 = {
            "side": "human",
            "mode": "linux-xvfb",
            "generated": {"linux-xvfb": {"files": ['<img src=x onerror=alert(1)>'], "dir": "", "created_at": ""}},
        }
        doc2 = ws.render_hud_html(st2, None)
        self.assertNotIn("<img src=x", doc2)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", doc2)

    def test_write_hud_html(self):
        path = ws.write_hud_html(self.home, ws.default_state(), self.linux)
        self.assertTrue(path.exists())
        self.assertEqual(path.name, "hud.html")
        self.assertIn("<!doctype html>", path.read_text(encoding="utf-8").lower())


# =========================================================================== #
# 8. CLI
# =========================================================================== #
class TestCLI(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_version_commands(self):
        rc, out, _ = run_cli(["version"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), f"human-ai-desk {__version__}")
        rc, out, _ = run_cli(["--version"])
        self.assertEqual(rc, 0)
        self.assertIn(__version__, out)

    def test_no_command_prints_help(self):
        rc, out, _ = run_cli([])
        self.assertEqual(rc, 0)
        self.assertIn("usage:", out)

    def test_list_text_and_json(self):
        rc, out, _ = run_cli(["list", "--home", str(self.home)])
        self.assertEqual(rc, 0)
        self.assertIn("추천 모드:", out)
        self.assertIn("win-sandbox", out)
        self.assertIn("linux-xvfb", out)
        rc, out, _ = run_cli(["list", "--json", "--home", str(self.home)])
        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["id"] for r in rows}, set(ws.MODES))

    def test_status_text_and_json(self):
        rc, out, _ = run_cli(["status", "--home", str(self.home)])
        self.assertEqual(rc, 0)
        self.assertIn("킬스위치 어댑터", out)
        self.assertIn("HUMAN DESK", out)
        self.assertIn("dry-run", out)
        rc, out, _ = run_cli(["status", "--json", "--home", str(self.home)])
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        for key in ("version", "home", "environment", "recommended_mode", "state", "modes", "killswitch_adapters"):
            self.assertIn(key, payload)
        self.assertEqual(len(payload["killswitch_adapters"]), 3)

    def test_init_sandbox_linux_xvfb(self):
        rc, out, err = run_cli(["init-sandbox", "--mode", "linux-xvfb", "--home", str(self.home)])
        self.assertEqual(rc, 0, err)
        self.assertIn("작업공간 초기화 완료", out)
        self.assertIn("run-ai-display.sh", out)
        self.assertTrue((self.home / "generated" / "linux-xvfb" / "run-ai-display.sh").exists())
        self.assertTrue((self.home / "generated" / "hud.html").exists())

    def test_init_sandbox_json_with_vnc_and_command(self):
        rc, out, err = run_cli([
            "init-sandbox", "--mode", "linux-xvfb", "--vnc",
            "--ai-command", "echo hi", "--home", str(self.home), "--json",
        ])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["mode"], "linux-xvfb")
        self.assertEqual(payload["relative_files"], ["run-ai-display.sh", "view-vnc.sh"])
        self.assertEqual(payload["warnings"], [])

    def test_init_sandbox_rdp_requires_address(self):
        rc, out, err = run_cli(["init-sandbox", "--mode", "rdp", "--home", str(self.home)])
        self.assertEqual(rc, 2)
        self.assertIn("--address", err)
        self.assertEqual(out, "")

    def test_init_sandbox_rdp_ok(self):
        rc, out, err = run_cli([
            "init-sandbox", "--mode", "rdp", "--address", "192.168.0.10", "--home", str(self.home),
        ])
        self.assertEqual(rc, 0, err)
        self.assertTrue((self.home / "generated" / "rdp" / "ai-desk.rdp").exists())

    def test_init_sandbox_invalid_mode(self):
        rc, out, err = run_cli(["init-sandbox", "--mode", "bogus", "--home", str(self.home)])
        self.assertEqual(rc, 2)
        self.assertIn("오류:", err)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux host refusal test")
    def test_init_sandbox_refuses_windows_mode_on_linux(self):
        rc, out, err = run_cli(["init-sandbox", "--mode", "win-sandbox", "--home", str(self.home)])
        self.assertEqual(rc, 2)
        self.assertIn("Windows 전용", err)

    def test_switch_requires_init(self):
        rc, out, err = run_cli(["switch", "ai", "--home", str(self.home)])
        self.assertEqual(rc, 2)
        self.assertIn("init-sandbox", err)

    def test_switch_and_hud_flow(self):
        rc, _, err = run_cli(["init-sandbox", "--mode", "linux-xvfb", "--home", str(self.home)])
        self.assertEqual(rc, 0, err)
        rc, out, err = run_cli(["switch", "ai", "--home", str(self.home)])
        self.assertEqual(rc, 0, err)
        self.assertIn("AI WORKSPACE", out)
        self.assertIn("전환 완료: AI", out)
        self.assertIn("자동 실행하지 않음", out)
        rc, out, _ = run_cli(["switch", "human", "--home", str(self.home), "--json"])
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertEqual(payload["side"], "human")
        rc, out, _ = run_cli(["hud", "--no-color", "--html", "--home", str(self.home)])
        self.assertEqual(rc, 0)
        self.assertIn("HUMAN DESK", out)
        self.assertNotIn("\x1b[", out)
        self.assertIn("HTML HUD:", out)

    def test_switch_bad_side_argparse(self):
        rc, out, err = run_cli(["switch", "bob", "--home", str(self.home)])
        self.assertEqual(rc, 2)

    def test_killswitch_demo(self):
        rc, out, err = run_cli(["killswitch", "--demo", "--home", str(self.home)])
        self.assertEqual(rc, 0, err)
        self.assertIn("DRY-RUN", out)
        self.assertIn("released: True", out)
        self.assertIn("reason=hotkey", out)
        self.assertIn("reason=mouse_click", out)
        self.assertIn("reason=timeout", out)
        events = util.read_audit(self.home, 100)
        reasons = [e.get("reason") for e in events if e.get("event") == "released"]
        self.assertEqual(reasons, ["hotkey", "mouse_click", "timeout"])
        self.assertEqual(len([e for e in events if e.get("event") == "armed"]), 3)

    def test_killswitch_demo_with_mock_adapter(self):
        rc, out, err = run_cli(["killswitch", "--demo", "--adapter", "mock", "--home", str(self.home)])
        self.assertEqual(rc, 0, err)
        self.assertIn("reason=hotkey", out)

    def test_killswitch_timeout_validation(self):
        for bad in ("0", "-3", "601"):
            rc, out, err = run_cli(["killswitch", "--timeout", bad, "--home", str(self.home)])
            self.assertEqual(rc, 2, bad)
            self.assertIn("timeout", err)

    def test_killswitch_live_requires_risk_ack(self):
        rc, out, err = run_cli(["killswitch", "--live", "--home", str(self.home)])
        self.assertEqual(rc, 2)
        self.assertIn("--i-understand-risk", err)

    def test_killswitch_live_rejects_dry_adapter(self):
        rc, out, err = run_cli(["killswitch", "--live", "--adapter", "dry-run", "--i-understand-risk"])
        self.assertEqual(rc, 2)
        self.assertIn("오류:", err)

    @unittest.skipIf(sys.platform == "win32", "non-Windows refusal test")
    def test_killswitch_live_windows_adapter_refused_on_linux(self):
        rc, out, err = run_cli(["killswitch", "--live", "--adapter", "windows", "--i-understand-risk"])
        self.assertEqual(rc, 2)
        self.assertIn("Windows", err)

    def test_killswitch_demo_rejects_live(self):
        rc, out, err = run_cli(["killswitch", "--demo", "--live", "--home", str(self.home)])
        self.assertEqual(rc, 2)
        self.assertIn("--demo", err)

    def test_killswitch_unknown_adapter(self):
        rc, out, err = run_cli(["killswitch", "--adapter", "nope", "--home", str(self.home)])
        self.assertEqual(rc, 2)
        self.assertIn("알 수 없는 어댑터", err)

    def test_killswitch_dry_run_timer_releases(self):
        start = time.monotonic()
        rc, out, err = run_cli(["killswitch", "--timeout", "0.1", "--home", str(self.home)])
        elapsed = time.monotonic() - start
        self.assertEqual(rc, 0, err)
        self.assertIn("DRY-RUN 모드", out)
        self.assertIn("reason=timeout", out)
        self.assertLess(elapsed, 5.0)
        events = util.read_audit(self.home, 20)
        self.assertEqual(events[-1]["event"], "released")
        self.assertEqual(events[-1]["reason"], "timeout")
        self.assertTrue(events[-1]["dry_run"])

    def test_home_env_override(self):
        with mock.patch.dict(os.environ, {util.ENV_HOME: str(self.home)}):
            rc, out, err = run_cli(["init-sandbox", "--mode", "linux-xvfb"])
            self.assertEqual(rc, 0, err)
            self.assertTrue((self.home / "generated" / "linux-xvfb" / "run-ai-display.sh").exists())

    def test_home_arg_overrides_env(self):
        other = self.home / "other"
        with mock.patch.dict(os.environ, {util.ENV_HOME: str(self.home)}):
            rc, _, err = run_cli(["init-sandbox", "--mode", "linux-xvfb", "--home", str(other)])
            self.assertEqual(rc, 0, err)
            self.assertTrue((other / "generated" / "linux-xvfb" / "run-ai-display.sh").exists())
            self.assertFalse((self.home / "generated").exists())

    def test_state_error_reported_with_exit_code(self):
        (self.home / "state.json").write_text("{broken", encoding="utf-8")
        rc, out, err = run_cli(["status", "--home", str(self.home)])
        self.assertEqual(rc, 2)
        self.assertIn("state.json", err)

    def test_state_json_non_string_mode_is_state_error(self):
        bad = {"version": 1, "mode": [], "side": "human", "generated": {}, "history": []}
        (self.home / "state.json").write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaises(ws.StateError):
            ws.load_state(self.home)
        rc, out, err = run_cli(["status", "--home", str(self.home)])
        self.assertEqual(rc, 2)
        self.assertIn("mode", err)
        self.assertNotIn("TypeError", err)
        self.assertNotIn("Traceback", err)

    def test_state_json_non_string_side_is_state_error(self):
        bad = {"version": 1, "mode": None, "side": ["human"], "generated": {}, "history": []}
        (self.home / "state.json").write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaises(ws.StateError):
            ws.load_state(self.home)
        rc, out, err = run_cli(["status", "--home", str(self.home)])
        self.assertEqual(rc, 2)
        self.assertIn("side", err)

    def test_killswitch_cli_exit_code_when_unblock_fails(self):
        bad = ks.MockInputAdapter(fail_on_unblock=True)
        with mock.patch.object(ks, "build_adapter", return_value=bad):
            rc, out, err = run_cli(
                ["killswitch", "--timeout", "0.1", "--adapter", "mock", "--home", str(self.home)]
            )
        self.assertEqual(rc, 2)
        self.assertIn("잠금 해제 실패", out)
        self.assertIn("오류:", err)
        self.assertTrue(bad.blocked)  # never silently reported as released
        self.assertEqual(bad.unblock_count, 1)  # no hidden retry behind the exit code
        events = util.read_audit(self.home, 50)
        self.assertEqual(events[-1]["event"], "release_failed")
        self.assertNotIn("released", [e.get("event") for e in events])


if __name__ == "__main__":
    unittest.main()
