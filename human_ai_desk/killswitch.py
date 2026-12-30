"""Emergency keyboard/input lock killswitch for human-ai-desk.

Safety contract
---------------
- The lock is **always time-boxed**: default 60 seconds, hard ceiling 600 seconds.
  There is no "infinite lock" setting (``None``, ``0`` or negative values are rejected).
- The **default mode is dry-run simulation** (``DryRunAdapter``): no OS input is
  touched. A live adapter requires an explicit double opt-in
  (``dry_run=False`` + ``confirm_live=True`` / CLI ``--live --i-understand-risk``).
- Four independent release paths:
    1. auto-release timer (always armed with the lock),
    2. recovery hotkey — Esc x3 within 2 seconds by default,
    3. mouse release — release-UI button click (``ui_click``) or left-click x3 within 2 s
       (``mouse_click``; simulated via ``feed_click`` / dry-run),
    4. SIGINT (Ctrl+C) via ``handle_sigint`` / ``install_sigint_handler``.
- Every arm / release / adapter failure is appended to ``<home>/audit.jsonl``.

Adapters
--------
- ``DryRunAdapter`` / ``MockInputAdapter`` : simulation only (default, unit-tested).
- ``WindowsKeyboardAdapter`` : live Windows WH_KEYBOARD_LL hook (opt-in, Windows only).
- ``LinuxXinputAdapter`` : live Linux ``xinput disable`` (opt-in, X11/XWayland only).
"""

from __future__ import annotations

import abc
import math
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, Tuple

from . import util

DEFAULT_TIMEOUT = 60.0
MAX_TIMEOUT = 600.0
DEFAULT_HOTKEY: Tuple[str, ...] = ("escape", "escape", "escape")
DEFAULT_HOTKEY_WINDOW = 2.0
DEFAULT_CLICK_COUNT = 3
DEFAULT_CLICK_WINDOW = 2.0

RELEASE_REASONS = (
    "timeout",
    "hotkey",
    "mouse_click",
    "ui_click",
    "sigint",
    "manual",
    "context_exit",
)


# --------------------------------------------------------------------------- #
# Exceptions
# --------------------------------------------------------------------------- #
class SafetyError(Exception):
    """Base class for every refusal/safety violation in the killswitch."""


class InvalidTimeoutError(SafetyError):
    """Timeout is missing, non-numeric, <= 0 or above MAX_TIMEOUT."""


class AlreadyArmedError(SafetyError):
    """``arm()`` was called while the switch is already locked."""


class PlatformUnsupportedError(SafetyError):
    """A live adapter is not available on this operating system."""


class AdapterError(SafetyError):
    """An input adapter failed to block or unblock."""


# --------------------------------------------------------------------------- #
# Timeout validation
# --------------------------------------------------------------------------- #
def validate_timeout(timeout: Any) -> float:
    """Validate a timeout in seconds. Infinite locks are impossible by design."""
    if timeout is None:
        raise InvalidTimeoutError(
            "timeout은 None일 수 없습니다 — 무한 잠금은 허용되지 않습니다 (기본 60초, 최대 600초)."
        )
    if isinstance(timeout, bool):
        raise InvalidTimeoutError("timeout은 숫자여야 합니다.")
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        raise InvalidTimeoutError(f"timeout을 숫자로 해석할 수 없습니다: {timeout!r}")
    if not math.isfinite(value) or value <= 0:
        raise InvalidTimeoutError(
            f"timeout은 0보다 커야 합니다 (받은 값: {timeout!r}). 무한 잠금은 허용되지 않습니다."
        )
    if value > MAX_TIMEOUT:
        raise InvalidTimeoutError(f"timeout은 최대 {MAX_TIMEOUT:g}초입니다 (받은 값: {value:g}초).")
    return value


# --------------------------------------------------------------------------- #
# Key / click gesture matchers
# --------------------------------------------------------------------------- #
_KEY_ALIASES = {
    "esc": "escape",
    "control": "ctrl",
    "return": "enter",
    "win": "meta",
    "windows": "meta",
    "super": "meta",
    "cmd": "meta",
}


def normalize_key(key: str) -> str:
    """Normalize a key name (lowercase, strip, apply common aliases)."""
    if not isinstance(key, str) or not key.strip():
        raise ValueError("key는 비어 있지 않은 문자열이어야 합니다.")
    k = key.strip().lower()
    return _KEY_ALIASES.get(k, k)


class HotkeyMatcher:
    """Matches a recovery key sequence entered within ``window`` seconds.

    The default sequence is Esc, Esc, Esc — three presses inside 2 seconds.
    """

    def __init__(
        self,
        sequence: Sequence[str] = DEFAULT_HOTKEY,
        window: float = DEFAULT_HOTKEY_WINDOW,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        seq = tuple(normalize_key(k) for k in sequence)
        if not seq:
            raise ValueError("sequence는 비어 있을 수 없습니다.")
        window_f = float(window)
        if not math.isfinite(window_f) or window_f <= 0:
            raise ValueError("window는 0보다 커야 합니다.")
        self.sequence = seq
        self.window = window_f
        self._clock = clock or time.monotonic
        self._events: list = []

    def reset(self) -> None:
        self._events.clear()

    def feed(self, key: str) -> bool:
        k = normalize_key(key)
        now = self._clock()
        self._events.append((k, now))
        cutoff = now - self.window
        self._events = [(kk, t) for kk, t in self._events if t >= cutoff]
        n = len(self.sequence)
        if len(self._events) >= n:
            tail = tuple(kk for kk, _ in self._events[-n:])
            if tail == self.sequence:
                self._events = []
                return True
        if len(self._events) > 64:
            self._events = self._events[-64:]
        return False


class ClickMatcher:
    """Matches N clicks of the same mouse button within ``window`` seconds."""

    def __init__(
        self,
        count: int = DEFAULT_CLICK_COUNT,
        window: float = DEFAULT_CLICK_WINDOW,
        button: str = "left",
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        if int(count) < 1:
            raise ValueError("count는 1 이상이어야 합니다.")
        window_f = float(window)
        if not math.isfinite(window_f) or window_f <= 0:
            raise ValueError("window는 0보다 커야 합니다.")
        self.count = int(count)
        self.window = window_f
        self.button = str(button).strip().lower()
        self._clock = clock or time.monotonic
        self._clicks: list = []

    def reset(self) -> None:
        self._clicks.clear()

    def feed(self, button: str = "left") -> bool:
        now = self._clock()
        if str(button).strip().lower() == self.button:
            self._clicks.append(now)
        cutoff = now - self.window
        self._clicks = [t for t in self._clicks if t >= cutoff]
        if len(self._clicks) >= self.count:
            self._clicks = []
            return True
        return False


# --------------------------------------------------------------------------- #
# Input adapters
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class AdapterPreflight:
    adapter: str
    available: bool
    live: bool
    reason: str
    hints: Tuple[str, ...] = ()


class InputAdapter(abc.ABC):
    """Interface for anything that can block and restore keyboard input."""

    name = "abstract"
    is_live = False

    def __init__(self) -> None:
        self._release_callback: Optional[Callable[[str], None]] = None

    def set_release_callback(self, callback: Optional[Callable[[str], None]]) -> None:
        """Live adapters call ``callback(reason)`` when a hardware recovery gesture is detected."""
        self._release_callback = callback

    @abc.abstractmethod
    def preflight(self) -> AdapterPreflight:
        """Report whether this adapter can run on the current machine."""

    @abc.abstractmethod
    def block(self) -> None:
        """Start blocking input."""

    @abc.abstractmethod
    def unblock(self) -> None:
        """Restore input."""

    @property
    @abc.abstractmethod
    def blocked(self) -> bool:
        """True while input is currently being blocked by this adapter."""


class MockInputAdapter(InputAdapter):
    """In-memory adapter for tests. Never touches the operating system."""

    name = "mock"
    is_live = False

    def __init__(self, fail_on_block: bool = False, fail_on_unblock: bool = False) -> None:
        super().__init__()
        self._blocked = False
        self.block_count = 0
        self.unblock_count = 0
        self.fail_on_block = fail_on_block
        self.fail_on_unblock = fail_on_unblock

    def preflight(self) -> AdapterPreflight:
        return AdapterPreflight(
            adapter=self.name,
            available=True,
            live=False,
            reason="테스트용 Mock 어댑터 — 실제 입력 장치를 건드리지 않습니다.",
        )

    def block(self) -> None:
        self.block_count += 1
        if self.fail_on_block:
            raise AdapterError("mock: block failure")
        self._blocked = True

    def unblock(self) -> None:
        self.unblock_count += 1
        if self.fail_on_unblock:
            raise AdapterError("mock: unblock failure")
        self._blocked = False

    @property
    def blocked(self) -> bool:
        return self._blocked


class DryRunAdapter(MockInputAdapter):
    """Default simulation adapter: state transitions only, no OS input is touched."""

    name = "dry-run"

    def preflight(self) -> AdapterPreflight:
        return AdapterPreflight(
            adapter=self.name,
            available=True,
            live=False,
            reason="Dry-run 시뮬레이션 — 실제 OS 입력을 차단하지 않고 상태 전이·타이머·해제 경로만 검증합니다.",
        )


class WindowsKeyboardAdapter(InputAdapter):
    """Live Windows keyboard blocker using a low-level keyboard hook (WH_KEYBOARD_LL).

    Opt-in only (``--live --adapter windows --i-understand-risk``).

    While armed, the hook swallows every keyboard event; the hook itself watches for
    the recovery sequence (Esc x3 inside 2 s by default) and then asks the owner to
    release via ``release_callback("hotkey")`` from a helper thread.

    Safety note: when the process exits or is killed, Windows automatically removes
    the hook as the process handle closes, so the lock cannot outlive the process.
    The adapter is Windows-only and is not executed by the unit tests (they run on
    Linux); its preflight and refusal paths are tested.
    """

    name = "windows-lowlevel-hook"
    is_live = True

    def __init__(self, hotkey: Sequence[str] = DEFAULT_HOTKEY, hotkey_window: float = DEFAULT_HOTKEY_WINDOW) -> None:
        super().__init__()
        seq = tuple(normalize_key(k) for k in hotkey)
        if not seq or any(k != "escape" for k in seq):
            raise ValueError("Windows 후크 어댑터의 내장 복구 단축키는 Esc 연타만 지원합니다.")
        self._escape_count = len(seq)
        self._hotkey_window = float(hotkey_window)
        self._blocked = False
        self._thread: Optional[threading.Thread] = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._error: Optional[str] = None
        self._hook_proc = None
        self._user32 = None
        self._hook = None

    def preflight(self) -> AdapterPreflight:
        if sys.platform != "win32":
            return AdapterPreflight(
                adapter=self.name,
                available=False,
                live=True,
                reason=f"Windows 전용 어댑터입니다 (현재 OS: {platform.system() or sys.platform}).",
                hints=("Windows 10/11에서 `--live --adapter windows --i-understand-risk`로 사용합니다.",),
            )
        return AdapterPreflight(
            adapter=self.name,
            available=True,
            live=True,
            reason="Windows LowLevelKeyboardProc(WH_KEYBOARD_LL) 전역 키보드 후크 — 옵트인 시에만 동작합니다.",
            hints=(
                "관리자 권한은 보통 필요 없습니다. 보안 소프트웨어가 후크를 막으면 차단되지 않을 수 있습니다.",
                "프로세스가 종료되면 OS가 후크를 자동 제거합니다 (무한 잠금 불가).",
                "복구 단축키: Esc 3회 (2초 이내).",
            ),
        )

    def block(self) -> None:
        if sys.platform != "win32":
            raise PlatformUnsupportedError(self.preflight().reason)
        if self._blocked:
            return
        self._ready.clear()
        self._error = None
        self._thread = threading.Thread(target=self._hook_loop, name="had-win-hook", daemon=True)
        self._thread.start()
        if not self._ready.wait(5.0):
            self._error = "hook thread did not start within 5s"
        if self._error:
            err = self._error
            self._error = None
            raise AdapterError(f"Windows 키보드 후크를 설치하지 못했습니다: {err}")
        self._blocked = True

    def unblock(self) -> None:
        if self._hook is not None and self._thread_id:
            try:
                self._user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                pass
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=3.0)
            if t.is_alive():
                self._blocked = False
                raise AdapterError("Windows 후크 스레드가 3초 안에 종료되지 않았습니다 — 입력이 계속 차단될 수 있습니다.")
        self._blocked = False

    @property
    def blocked(self) -> bool:
        return self._blocked

    def _fire_release(self, reason: str) -> None:
        cb = self._release_callback
        if cb is not None:
            threading.Thread(target=cb, args=(reason,), daemon=True, name="had-win-release").start()
        else:
            threading.Thread(target=self.unblock, daemon=True, name="had-win-unblock").start()

    def _hook_loop(self) -> None:
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._user32 = user32

            WH_KEYBOARD_LL = 13
            WM_KEYDOWN = 0x0100
            WM_SYSKEYDOWN = 0x0104
            WM_QUIT = 0x0012
            VK_ESCAPE = 0x1B
            LRESULT = ctypes.c_ssize_t

            class KBDLLHOOKSTRUCT(ctypes.Structure):
                _fields_ = [
                    ("vkCode", wintypes.DWORD),
                    ("scanCode", wintypes.DWORD),
                    ("flags", wintypes.DWORD),
                    ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t),
                ]

            LowLevelKeyboardProc = ctypes.WINFUNCTYPE(
                LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
            )
            state = {"events": []}
            escape_count = self._escape_count
            window = self._hotkey_window

            def _proc(nCode, wParam, lParam):  # noqa: N802 (Win32 callback signature)
                if nCode < 0:
                    return user32.CallNextHookEx(None, nCode, wParam, lParam)
                if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                    try:
                        kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                        vk = int(kb.vkCode)
                    except Exception:
                        vk = -1
                    if vk == VK_ESCAPE:
                        now = time.monotonic()
                        events = [t for t in state["events"] if now - t <= window]
                        events.append(now)
                        if len(events) >= escape_count:
                            state["events"] = []
                            self._fire_release("hotkey")
                        else:
                            state["events"] = events
                # Swallow the key while armed.
                return 1

            proc = LowLevelKeyboardProc(_proc)
            self._hook_proc = proc  # keep a strong reference (prevents GC of the callback)
            hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, proc, None, 0)
            if not hook:
                err = ctypes.get_last_error()
                self._error = f"SetWindowsHookExW failed (WinError {err})"
                self._ready.set()
                return
            self._hook = hook
            self._thread_id = int(kernel32.GetCurrentThreadId())
            self._ready.set()

            msg = wintypes.MSG()
            try:
                while True:
                    ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if ret <= 0:
                        break
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
            finally:
                user32.UnhookWindowsHookEx(hook)
                self._hook = None
                self._thread_id = 0
                self._blocked = False
        except Exception as exc:  # pragma: no cover — Windows-only path
            self._error = str(exc)
            if not self._ready.is_set():
                self._ready.set()


# --------------------------------------------------------------------------- #
# Linux xinput adapter
# --------------------------------------------------------------------------- #
_XINPUT_STRIP_CHARS = "⎡⎢⎣⎜↳┃│├└─┌┐┘┬┴┼ \t"


def parse_xinput_keyboards(text: str) -> list:
    """Parse ``xinput list`` output and return ``[(id, name), ...]`` slave keyboards.

    The virtual ``XTEST`` keyboard is skipped because disabling it breaks
    synthetic input tools and is never needed to lock a physical keyboard.
    """
    found = []
    seen = set()
    for line in text.splitlines():
        norm = " ".join(line.split())
        if "[slave keyboard" not in norm:
            continue
        m = re.search(r"id=(\d+)", norm)
        if not m:
            continue
        head = norm.split("id=", 1)[0]
        name = head.lstrip(_XINPUT_STRIP_CHARS).strip()
        if not name or "xtest" in name.lower():
            continue
        dev_id = int(m.group(1))
        if dev_id in seen:
            continue
        seen.add(dev_id)
        found.append((dev_id, name))
    return found


def _default_runner(argv: Sequence[str]) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(list(argv), capture_output=True, text=True, timeout=10)
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError as exc:
        raise AdapterError(f"명령을 찾지 못했습니다: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise AdapterError(f"명령 시간 초과: {' '.join(argv)}") from exc


class LinuxXinputAdapter(InputAdapter):
    """Live Linux keyboard blocker that disables slave keyboards via ``xinput``.

    Opt-in only (``--live --adapter linux-xinput --i-understand-risk``).
    Uses the system ``xinput`` tool (no Python packages required); X11/XWayland only.

    RECOVERY: if this process is killed hard while keyboards are disabled, they
    stay disabled until re-enabled manually::

        xinput list --short
        xinput enable <id>

    (or log out / reboot). The normal paths (auto timer, Ctrl+C) always re-enable
    every device this adapter disabled, including partial-failure rollback.
    """

    name = "linux-xinput"
    is_live = True

    def __init__(
        self,
        runner: Optional[Callable[[Sequence[str]], Tuple[int, str, str]]] = None,
        which: Optional[Callable[[str], Optional[str]]] = None,
        environ: Optional[Mapping[str, str]] = None,
    ) -> None:
        super().__init__()
        self._runner = runner or _default_runner
        self._which = which or shutil.which
        self._environ = dict(os.environ) if environ is None else dict(environ)
        self._disabled: list = []

    def preflight(self) -> AdapterPreflight:
        if not sys.platform.startswith("linux"):
            return AdapterPreflight(
                adapter=self.name,
                available=False,
                live=True,
                reason=f"Linux 전용 어댑터입니다 (현재 OS: {platform.system() or sys.platform}).",
            )
        if not self._which("xinput"):
            return AdapterPreflight(
                adapter=self.name,
                available=False,
                live=True,
                reason="`xinput` 명령을 찾지 못했습니다.",
                hints=("설치: sudo apt install xinput (X11/XWayland 전용)",),
            )
        hints = [
            "X11/XWayland 세션에서만 동작합니다. Wayland 네이티브 세션에서는 차단되지 않을 수 있습니다.",
            "프로세스가 강제 종료되면 `xinput enable <id>`로 직접 되돌려야 합니다.",
        ]
        if self._environ.get("XDG_SESSION_TYPE", "").lower() == "wayland" and not self._environ.get("DISPLAY"):
            hints.insert(0, "현재 세션이 Wayland로 보입니다 — xinput이 무시될 수 있습니다.")
        return AdapterPreflight(
            adapter=self.name,
            available=True,
            live=True,
            reason="X11 `xinput disable`로 슬레이브 키보드 장치를 비활성화합니다.",
            hints=tuple(hints),
        )

    def discover_keyboards(self) -> list:
        rc, out, err = self._runner(["xinput", "list"])
        if rc != 0:
            raise AdapterError(f"`xinput list` 실패 (exit {rc}): {err.strip() or out.strip()}")
        return parse_xinput_keyboards(out)

    def block(self) -> None:
        if self._disabled:
            return
        boards = self.discover_keyboards()
        if not boards:
            raise AdapterError("xinput에서 비활성화할 키보드 장치를 찾지 못했습니다.")
        disabled: list = []
        try:
            for dev_id, name in boards:
                rc, out, err = self._runner(["xinput", "disable", str(dev_id)])
                if rc != 0:
                    raise AdapterError(
                        f"키보드 '{name}' (id={dev_id}) 비활성화 실패 (exit {rc}): {err.strip() or out.strip()}"
                    )
                disabled.append((dev_id, name))
        except Exception:
            for dev_id, _name in disabled:
                try:
                    self._runner(["xinput", "enable", str(dev_id)])
                except Exception:
                    pass
            raise
        self._disabled = disabled

    def unblock(self) -> None:
        if not self._disabled:
            return
        pending = list(self._disabled)
        remaining: list = []
        failures: list = []
        for dev_id, name in pending:
            rc, out, err = self._runner(["xinput", "enable", str(dev_id)])
            if rc != 0:
                remaining.append((dev_id, name))
                failures.append(f"{name}(id={dev_id}): exit {rc} {err.strip() or out.strip()}")
        self._disabled = remaining
        if failures:
            raise AdapterError(
                "일부 키보드를 다시 활성화하지 못했습니다 — `xinput enable <id>`를 직접 실행하세요: "
                + "; ".join(failures)
            )

    @property
    def blocked(self) -> bool:
        return bool(self._disabled)


# --------------------------------------------------------------------------- #
# Adapter resolution helpers
# --------------------------------------------------------------------------- #
def default_live_adapter() -> InputAdapter:
    """Pick the live adapter for the current OS."""
    if sys.platform == "win32":
        return WindowsKeyboardAdapter()
    if sys.platform.startswith("linux"):
        return LinuxXinputAdapter()
    raise PlatformUnsupportedError(
        f"이 OS({platform.system() or sys.platform})용 실시간 어댑터가 아직 없습니다. dry-run 모드만 사용할 수 있습니다."
    )


def build_adapter(name: str) -> InputAdapter:
    """Build an adapter by CLI name: dry-run | mock | windows | linux-xinput."""
    key = (name or "dry-run").strip().lower()
    if key in ("dry-run", "dryrun", "dry_run", "auto"):
        return DryRunAdapter()
    if key == "mock":
        return MockInputAdapter()
    if key == "windows":
        return WindowsKeyboardAdapter()
    if key in ("linux-xinput", "linux", "xinput"):
        return LinuxXinputAdapter()
    raise ValueError(f"알 수 없는 어댑터: {name!r} (사용 가능: dry-run, mock, windows, linux-xinput)")


def adapter_preflights() -> list:
    """Preflight reports for the built-in adapters (used by ``status``)."""
    return [
        DryRunAdapter().preflight(),
        WindowsKeyboardAdapter().preflight(),
        LinuxXinputAdapter().preflight(),
    ]


# --------------------------------------------------------------------------- #
# KillSwitch core
# --------------------------------------------------------------------------- #
class SwitchState(str, Enum):
    DISARMED = "disarmed"
    ARMED = "armed"
    RELEASED = "released"
    # The lock was told to release, but at least one input device could not be
    # restored. The switch is NOT released; release() may be retried.
    RELEASE_FAILED = "release_failed"


class KillSwitch:
    """Time-boxed input lock with multiple release paths and a local audit trail."""

    def __init__(
        self,
        timeout: float = DEFAULT_TIMEOUT,
        *,
        dry_run: bool = True,
        adapter: Optional[InputAdapter] = None,
        confirm_live: bool = False,
        hotkey: Sequence[str] = DEFAULT_HOTKEY,
        hotkey_window: float = DEFAULT_HOTKEY_WINDOW,
        click_count: int = DEFAULT_CLICK_COUNT,
        click_window: float = DEFAULT_CLICK_WINDOW,
        home: Optional[Path] = None,
        audit: Optional[bool] = None,
        clock: Optional[Callable[[], float]] = None,
        on_release: Optional[Callable[[dict], None]] = None,
        timer_factory: Optional[Callable[[float, Callable[[], None]], Any]] = None,
    ) -> None:
        self.timeout = validate_timeout(timeout)
        self.dry_run = bool(dry_run)
        self.hotkey = tuple(normalize_key(k) for k in hotkey)
        self._clock = clock or time.monotonic
        self._on_release = on_release
        self._timer_factory = timer_factory or threading.Timer

        if self.dry_run:
            if adapter is None:
                adapter = DryRunAdapter()
            elif adapter.is_live:
                raise SafetyError(
                    "dry-run 모드에서는 실제(live) 어댑터를 사용할 수 없습니다. "
                    "실제 차단을 원하면 --live --i-understand-risk (dry_run=False, confirm_live=True)를 명시하세요."
                )
        else:
            if not confirm_live:
                raise SafetyError(
                    "live 모드는 명시적 옵트인이 필요합니다: --live --i-understand-risk "
                    "(또는 confirm_live=True). 기본값은 dry-run 시뮬레이션입니다."
                )
            if adapter is None:
                adapter = default_live_adapter()
            if not adapter.is_live:
                raise SafetyError("live 모드에는 실제 어댑터(is_live=True)가 필요합니다.")
            pf = adapter.preflight()
            if not pf.available:
                extra = (" " + " ".join(pf.hints)) if pf.hints else ""
                raise PlatformUnsupportedError(pf.reason + extra)

        self.adapter: InputAdapter = adapter
        self.adapter.set_release_callback(self._on_adapter_recovery)

        self.home: Optional[Path] = Path(home) if home is not None else None
        if audit is None:
            audit = self.home is not None
        self._audit = bool(audit)
        if self._audit and self.home is None:
            self.home = util.resolve_home()

        self.hotkey_matcher = HotkeyMatcher(self.hotkey, hotkey_window, clock=self._clock)
        self.click_matcher = ClickMatcher(click_count, click_window, clock=self._clock)

        self.state = SwitchState.DISARMED
        self.armed_at: Optional[str] = None
        self.deadline_iso: Optional[str] = None
        self.released_at: Optional[str] = None
        self.release_reason: Optional[str] = None
        self.last_adapter_error: Optional[str] = None

        self._armed_mono: Optional[float] = None
        self._deadline_mono: Optional[float] = None
        self._timer: Any = None
        self._release_event = threading.Event()
        self._lock = threading.RLock()
        self._prev_sigint: Any = None

    # -- audit ------------------------------------------------------------- #
    def _log(self, event: str, **fields: Any) -> None:
        if self._audit and self.home is not None:
            payload = {"component": "killswitch", "event": event}
            payload.update(fields)
            try:
                util.append_audit(self.home, payload)
            except OSError:
                pass

    # -- lifecycle --------------------------------------------------------- #
    def arm(self) -> dict:
        """Acquire the lock and start the auto-release timer."""
        with self._lock:
            if self.state in (SwitchState.ARMED, SwitchState.RELEASE_FAILED):
                if self.state == SwitchState.RELEASE_FAILED:
                    raise AlreadyArmedError(
                        "직전 잠금 해제가 완료되지 않았습니다. 입력 장치를 되돌린 뒤 release()를 먼저 재시도하세요."
                    )
                raise AlreadyArmedError("이미 잠금 상태입니다. 먼저 release()로 해제하세요.")
            self.hotkey_matcher.reset()
            self.click_matcher.reset()
            self._release_event.clear()
            self.last_adapter_error = None
            try:
                self.adapter.block()
            except Exception as exc:
                self._log("arm_failed", error=str(exc), adapter=self.adapter.name, dry_run=self.dry_run)
                raise
            now = self._clock()
            self.state = SwitchState.ARMED
            self._armed_mono = now
            self._deadline_mono = now + self.timeout
            self.armed_at = util.now_iso()
            self.deadline_iso = util.iso_after(self.timeout)
            self.released_at = None
            self.release_reason = None
            timer = self._timer_factory(self.timeout, self._handle_timeout)
            timer.daemon = True
            self._timer = timer
            timer.start()
            self._log(
                "armed",
                timeout=self.timeout,
                dry_run=self.dry_run,
                adapter=self.adapter.name,
            )
            return self.status()

    def _handle_timeout(self) -> None:
        self.release("timeout")

    def release(self, reason: str = "manual") -> bool:
        """Release the lock.

        Idempotent: returns False if it was not armed. If the input adapter
        cannot restore at least one device, the state becomes ``release_failed``
        (never ``released``), the failure is recorded, ``False`` is returned and
        the switch may be retried by calling ``release()`` again.
        """
        with self._lock:
            if self.state not in (SwitchState.ARMED, SwitchState.RELEASE_FAILED):
                return False
            timer = self._timer
            self._timer = None
            if timer is not None:
                try:
                    timer.cancel()
                except Exception:
                    pass
            try:
                self.adapter.unblock()
            except Exception as exc:
                self.last_adapter_error = str(exc)
                self.state = SwitchState.RELEASE_FAILED
                self.release_reason = reason
                self.deadline_iso = None
                self._log(
                    "adapter_unblock_failed",
                    error=str(exc),
                    adapter=self.adapter.name,
                    reason=reason,
                )
                self._log(
                    "release_failed",
                    reason=reason,
                    error=str(exc),
                    adapter=self.adapter.name,
                    dry_run=self.dry_run,
                )
                # Wake waiters so callers can report the failure instead of hanging.
                self._release_event.set()
                return False
            self.last_adapter_error = None
            elapsed = 0.0
            if self._armed_mono is not None:
                elapsed = max(0.0, self._clock() - self._armed_mono)
            self.state = SwitchState.RELEASED
            self.released_at = util.now_iso()
            self.release_reason = reason
            self.deadline_iso = None
            self._armed_mono = None
            self._deadline_mono = None
            self._release_event.set()
            self._log(
                "released",
                reason=reason,
                elapsed=round(elapsed, 3),
                adapter=self.adapter.name,
                dry_run=self.dry_run,
            )
            cb = self._on_release
        if cb is not None:
            try:
                cb(self.status())
            except Exception:
                pass
        return True

    # -- release paths ----------------------------------------------------- #
    def feed_key(self, key: str) -> bool:
        """Feed a key event into the recovery hotkey matcher (dry-run / tests)."""
        if self.state not in (SwitchState.ARMED, SwitchState.RELEASE_FAILED):
            return False
        if self.hotkey_matcher.feed(key):
            return self.release("hotkey")
        return False

    def feed_click(self, button: str = "left") -> bool:
        """Feed a mouse click into the triple-click release matcher (dry-run / tests)."""
        if self.state not in (SwitchState.ARMED, SwitchState.RELEASE_FAILED):
            return False
        if self.click_matcher.feed(button):
            return self.release("mouse_click")
        return False

    def ui_release(self) -> bool:
        """Release triggered by the release-UI button click."""
        return self.release("ui_click")

    def handle_sigint(self, signum: Any = None, frame: Any = None) -> None:
        """Signal handler: Ctrl+C (SIGINT) always releases the lock."""
        self.release("sigint")

    def _on_adapter_recovery(self, reason: str) -> None:
        self.release(reason)

    def install_sigint_handler(self) -> bool:
        """Install ``handle_sigint`` for SIGINT. Returns False outside the main thread."""
        try:
            current = signal.getsignal(signal.SIGINT)
            if current == self.handle_sigint:
                return True
            self._prev_sigint = current
            signal.signal(signal.SIGINT, self.handle_sigint)
            return True
        except ValueError:
            self._prev_sigint = None
            return False

    def restore_sigint_handler(self) -> None:
        if self._prev_sigint is not None:
            try:
                signal.signal(signal.SIGINT, self._prev_sigint)
            except ValueError:
                pass
            self._prev_sigint = None

    # -- status ------------------------------------------------------------ #
    def remaining(self) -> float:
        with self._lock:
            if self.state == SwitchState.ARMED and self._deadline_mono is not None:
                return max(0.0, self._deadline_mono - self._clock())
            return 0.0

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Block until a release attempt finishes or ``timeout`` elapses.

        Returns True when the wait ended because of a release attempt — check
        ``state`` (``released`` vs ``release_failed``) for its outcome.
        """
        return self._release_event.wait(timeout)

    def status(self) -> dict:
        with self._lock:
            return {
                "state": self.state.value,
                "dry_run": self.dry_run,
                "adapter": self.adapter.name,
                "adapter_blocked": bool(self.adapter.blocked),
                "timeout": self.timeout,
                "remaining": round(self.remaining(), 2),
                "armed_at": self.armed_at,
                "deadline": self.deadline_iso,
                "released_at": self.released_at,
                "release_reason": self.release_reason,
                "last_adapter_error": self.last_adapter_error,
            }

    # -- context manager --------------------------------------------------- #
    def __enter__(self) -> "KillSwitch":
        self.arm()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.release("context_exit")
        return False


def render_status(status: Mapping[str, Any]) -> str:
    """Human-readable one/two line status for the console."""
    mode = "DRY-RUN" if status.get("dry_run") else "LIVE"
    state = status.get("state")
    adapter = status.get("adapter", "?")
    if state == "armed":
        remaining = float(status.get("remaining", 0.0))
        timeout = float(status.get("timeout", 0.0))
        head = (
            f"🔒 [{mode}] 입력 잠금 중 — 자동 해제까지 {remaining:.1f}초 "
            f"(timeout {timeout:g}초, adapter={adapter})"
        )
        tail = "   해제: Esc×3 (2초 이내) · 마우스 왼쪽 3연타 · Ctrl+C · 해제 UI 클릭"
        return head + "\n" + tail
    if state == "released":
        return f"🔓 [{mode}] 잠금 해제됨 (reason={status.get('release_reason')}, adapter={adapter})"
    if state == "release_failed":
        return (
            f"⚠️ [{mode}] 잠금 해제 실패 — 입력 장치가 아직 차단된 상태일 수 있습니다 "
            f"(reason={status.get('release_reason')}, adapter={adapter})\n"
            f"   원인: {status.get('last_adapter_error')}\n"
            "   조치: 장치를 수동으로 되돌린 뒤 release()를 다시 호출하세요 "
            "(Linux: `xinput enable <id>`)."
        )
    timeout = float(status.get("timeout", 0.0))
    return f"⏸️ [{mode}] 대기(disarmed) — adapter={adapter}, timeout={timeout:g}초"
