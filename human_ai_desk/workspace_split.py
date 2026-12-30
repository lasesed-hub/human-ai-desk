"""Human work window <-> AI-only workspace separation manager for human-ai-desk.

Honest scope (no overclaiming)
------------------------------
This module **generates files** (``.wsb`` / ``.rdp`` / PowerShell / bash scripts
and an HTML HUD) into ``<home>/generated/<mode>/`` and records which mode and
which side (``human`` / ``ai``) is active in ``<home>/state.json``.
It never executes a generated script on its own — the user reviews and runs it.

A single monitor and a single OS session cannot perfectly separate two hardware
mouse cursors (the OS has one pointer per session). The stable patterns are
isolated desktops / separate sessions:

============================  ==================================================
mode                          what it really is
============================  ==================================================
``win-sandbox``               Windows Sandbox (disposable isolated Windows VM)
``win-virtual-desktop``       Windows Virtual Desktops (soft separation, same session)
``rdp``                       RDP to a *separate* VM / PC (hard session separation)
``linux-xvfb``                Headless Xvfb display (+ optional localhost VNC)
============================  ==================================================
"""

from __future__ import annotations

import html
import importlib.util
import json
import os
import platform
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from xml.sax.saxutils import escape as xml_escape

from . import util

STATE_VERSION = 1
HISTORY_LIMIT = 50
SIDES = ("human", "ai")


class WorkspaceError(Exception):
    """Refusal / invalid request in workspace separation."""


class StateError(WorkspaceError):
    """``state.json`` is unreadable or has an invalid schema."""


# --------------------------------------------------------------------------- #
# Mode registry
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ModeInfo:
    id: str
    title: str
    isolation: str
    summary: str


MODES: Dict[str, ModeInfo] = {
    "win-sandbox": ModeInfo(
        id="win-sandbox",
        title="Windows Sandbox 격리 데스크톱",
        isolation="hard (disposable VM)",
        summary=(
            "매번 초기화되는 일회용 Windows 샌드박스에서 AI 작업을 실행합니다. "
            "네트워크·클립보드·호스트 폴더는 기본 차단이며 명시적으로만 엽니다."
        ),
    ),
    "win-virtual-desktop": ModeInfo(
        id="win-virtual-desktop",
        title="Windows 가상 데스크톱",
        isolation="soft (same session)",
        summary=(
            "Win+Ctrl+D 새 가상 데스크톱에 AI 창을 모아 두고 PowerShell 전환 스크립트로 "
            "오갑니다. 같은 세션이라 키보드·마우스·Alt+Tab은 공유되는 소프트 분리입니다."
        ),
    ),
    "rdp": ModeInfo(
        id="rdp",
        title="RDP 별도 세션 (VM·다른 PC)",
        isolation="strong (separate session)",
        summary=(
            "별도 VM 또는 다른 PC로 원격 접속해 AI 작업을 완전히 다른 세션에서 실행합니다. "
            "이 PC 자신으로 되접속하는 루프백 RDP는 로컬 세션이 끊기므로 별도 VM·PC가 필요합니다."
        ),
    ),
    "linux-xvfb": ModeInfo(
        id="linux-xvfb",
        title="Linux Xvfb 가상 디스플레이",
        isolation="isolated display (headless X)",
        summary=(
            "헤드리스 가상 X 디스플레이(:99)에서 AI 앱을 실행하고, 필요하면 localhost 전용 "
            "VNC/noVNC(--vnc)로만 화면을 봅니다."
        ),
    ),
}


# --------------------------------------------------------------------------- #
# Environment detection
# --------------------------------------------------------------------------- #
TOOL_KEYS = (
    "windows_sandbox",
    "powershell",
    "rdp_client",
    "xvfb",
    "x11vnc",
    "websockify",
    "xinput",
    "evdev",
)


@dataclass
class Environment:
    system: str
    is_wsl: bool
    session_type: str
    tools: Dict[str, bool]
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "system": self.system,
            "is_wsl": self.is_wsl,
            "session_type": self.session_type,
            "tools": dict(self.tools),
            "notes": list(self.notes),
        }


def _detect_tools(
    system: str,
    is_wsl: bool,
    environ: Mapping[str, str],
    which: Callable[[str], Optional[str]],
    path_exists: Callable[[str], bool],
    find_spec: Callable[[str], bool],
) -> Dict[str, bool]:
    def has(name: str) -> bool:
        try:
            return bool(which(name))
        except Exception:
            return False

    windows_sandbox = False
    if system == "Windows":
        sysroot = environ.get("SystemRoot", r"C:\Windows")
        windows_sandbox = path_exists(os.path.join(sysroot, "System32", "WindowsSandbox.exe")) or has(
            "WindowsSandbox.exe"
        )
    elif is_wsl:
        windows_sandbox = path_exists("/mnt/c/Windows/System32/WindowsSandbox.exe")

    if system == "Windows":
        rdp_client = has("mstsc.exe") or has("mstsc")
    elif system == "Darwin":
        rdp_client = False
    else:
        rdp_client = has("xfreerdp") or has("remmina") or has("rdesktop")

    return {
        "windows_sandbox": bool(windows_sandbox),
        "powershell": bool(has("powershell.exe") or has("pwsh") or system == "Windows"),
        "rdp_client": bool(rdp_client),
        "xvfb": has("Xvfb"),
        "x11vnc": has("x11vnc"),
        "websockify": has("websockify"),
        "xinput": has("xinput"),
        "evdev": bool(find_spec("evdev")),
    }


def detect_environment(
    system: Optional[str] = None,
    release: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    which: Optional[Callable[[str], Optional[str]]] = None,
    path_exists: Optional[Callable[[str], bool]] = None,
    find_spec: Optional[Callable[[str], bool]] = None,
) -> Environment:
    """Inspect the current OS / session / tools (all probes are injectable for tests)."""
    system = system or platform.system() or "Unknown"
    release = platform.release() if release is None else release
    env_map = dict(os.environ) if environ is None else dict(environ)
    which_fn = which or shutil.which
    exists_fn = path_exists or os.path.exists
    if find_spec is None:
        def find_spec(name: str) -> bool:  # type: ignore[misc]
            try:
                return importlib.util.find_spec(name) is not None
            except (ImportError, ValueError):
                return False

    release_l = (release or "").lower()
    is_wsl = bool(
        system == "Linux"
        and ("microsoft" in release_l or "WSL_DISTRO_NAME" in env_map or "WSL_INTEROP" in env_map)
    )
    notes: List[str] = []

    if system == "Windows":
        session_type = "windows"
    elif system == "Darwin":
        session_type = "macos"
        notes.append(
            "macOS 전용 격리 모드는 아직 없습니다 — RDP로 별도 VM/PC에 접속하는 .rdp 파일만 생성할 수 있습니다."
        )
    elif is_wsl:
        session_type = "wsl"
        notes.append("WSL 환경입니다 — Windows 모드의 .wsb/.ps1 파일은 Windows 호스트에서 열어 실행합니다.")
        if env_map.get("DISPLAY") or env_map.get("WAYLAND_DISPLAY"):
            notes.append("WSLg 디스플레이가 감지되었습니다.")
    elif system == "Linux":
        xdg = (env_map.get("XDG_SESSION_TYPE") or "").lower()
        if xdg == "wayland" or env_map.get("WAYLAND_DISPLAY"):
            session_type = "wayland"
            notes.append(
                "Wayland 세션: `xinput` 기반 차단은 XWayland에서만 동작할 수 있고, "
                "Xvfb 화면은 네이티브 Wayland 앱에서 바로 보이지 않을 수 있습니다."
            )
        elif env_map.get("DISPLAY") or xdg == "x11":
            session_type = "x11"
        else:
            session_type = "tty"
    else:
        session_type = "unknown"

    tools = _detect_tools(system, is_wsl, env_map, which_fn, exists_fn, find_spec)
    return Environment(system=system, is_wsl=is_wsl, session_type=session_type, tools=tools, notes=notes)


# --------------------------------------------------------------------------- #
# Mode availability / recommendation
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ModeAvailability:
    mode: str
    available: bool
    reasons: Tuple[str, ...]
    hints: Tuple[str, ...]


def mode_availability(mode_id: str, env: Environment) -> ModeAvailability:
    if mode_id not in MODES:
        raise ValueError(f"알 수 없는 모드: {mode_id!r}")
    reasons: List[str] = []
    hints: List[str] = []

    if mode_id == "win-sandbox":
        if env.system == "Windows":
            available = True
            reasons.append("Windows 호스트에서 .wsb 설정과 실행 스크립트를 생성할 수 있습니다.")
            if not env.tools.get("windows_sandbox"):
                hints.append(
                    "WindowsSandbox.exe를 찾지 못했습니다 — 'Windows 기능 켜기/끄기 → Windows 샌드박스'를 "
                    "켜고 재부팅하세요 (Pro/Enterprise/Education, 가상화 필요)."
                )
        elif env.is_wsl:
            available = True
            reasons.append("WSL에서 .wsb 파일을 생성해 Windows 호스트에서 열 수 있습니다.")
            if not env.tools.get("windows_sandbox"):
                hints.append("Windows Sandbox 실행 파일이 감지되지 않았습니다 — Windows에서 기능이 켜져 있는지 확인하세요.")
            hints.append("WSL에서는 `explorer.exe ai-sandbox.wsb`로 Windows에서 열 수 있습니다.")
        else:
            available = False
            reasons.append(f"Windows 전용 모드입니다 (현재 OS: {env.system}).")
    elif mode_id == "win-virtual-desktop":
        if env.system == "Windows":
            available = True
            reasons.append("PowerShell 전환 스크립트(goto-ai/goto-human/new-desktop)를 생성할 수 있습니다.")
        elif env.is_wsl:
            available = True
            reasons.append("스크립트를 생성할 수 있지만 Windows PowerShell에서 실행해야 합니다.")
            hints.append("WSL 경로는 Windows에서 `\\\\wsl$\\...`로 접근하거나 파일을 Windows 폴더로 복사해 실행하세요.")
        else:
            available = False
            reasons.append(f"Windows 전용 모드입니다 (현재 OS: {env.system}).")
        hints.append("같은 OS 세션이라 Alt+Tab·작업표시줄로 오갈 수 있는 소프트 분리입니다.")
    elif mode_id == "rdp":
        available = True
        reasons.append("별도 VM/PC 접속용 .rdp 파일과 실행 스크립트를 생성할 수 있습니다.")
        if not env.tools.get("rdp_client"):
            hints.append("이 OS에서 RDP 클라이언트를 찾지 못했습니다 — Windows는 mstsc.exe, Linux는 xfreerdp/remmina가 필요합니다.")
        hints.append("이 PC 자신으로 되접속하는 루프백 RDP는 로컬 세션을 끊습니다 — 별도 VM·PC를 사용하세요.")
    else:  # linux-xvfb
        if env.system == "Linux":
            available = True
            reasons.append("Xvfb 가상 디스플레이 실행 스크립트를 생성할 수 있습니다.")
            if not env.tools.get("xvfb"):
                hints.append("Xvfb가 설치되어 있지 않습니다 — 설치: sudo apt install xvfb")
            hints.append("--vnc 화면 보기에는 x11vnc·websockify·noVNC가 추가로 필요합니다 (localhost 전용).")
            hints.append("Xvfb는 GPU 가속이 없는 소프트웨어 렌더링입니다.")
        else:
            available = False
            reasons.append(f"Linux 전용 모드입니다 (현재 OS: {env.system}).")

    return ModeAvailability(mode=mode_id, available=available, reasons=tuple(reasons), hints=tuple(hints))


def recommend_mode(env: Environment) -> str:
    """Recommended separation mode for this environment."""
    if env.system == "Windows":
        return "win-sandbox" if env.tools.get("windows_sandbox") else "win-virtual-desktop"
    if env.is_wsl:
        return "win-sandbox" if env.tools.get("windows_sandbox") else "win-virtual-desktop"
    if env.system == "Linux":
        return "linux-xvfb"
    return "rdp"


# --------------------------------------------------------------------------- #
# Options + generated artifact model
# --------------------------------------------------------------------------- #
@dataclass
class WorkspaceOptions:
    shared_folder: Optional[str] = None
    shared_write: bool = False
    allow_network: bool = False
    allow_clipboard: bool = False
    command: Optional[str] = None
    address: Optional[str] = None
    multimon: bool = False
    display: int = 99
    width: int = 1920
    height: int = 1080
    vnc: bool = False
    ai_command: Optional[str] = None


@dataclass(frozen=True)
class GeneratedFile:
    name: str
    content: str
    executable: bool = False


# Option groups per mode (used to warn about ignored flags).
_OPTION_MODES = {
    "shared_folder": ("win-sandbox",),
    "shared_write": ("win-sandbox",),
    "allow_network": ("win-sandbox",),
    "command": ("win-sandbox",),
    "address": ("rdp",),
    "multimon": ("rdp",),
    "display": ("linux-xvfb",),
    "width": ("rdp", "linux-xvfb"),
    "height": ("rdp", "linux-xvfb"),
    "vnc": ("linux-xvfb",),
    "allow_clipboard": ("win-sandbox", "rdp"),
    "ai_command": ("win-virtual-desktop", "linux-xvfb"),
}
_OPTION_FLAGS = {
    "shared_folder": "--shared-folder",
    "shared_write": "--shared-write",
    "allow_network": "--network",
    "command": "--command",
    "address": "--address",
    "multimon": "--multimon",
    "display": "--display",
    "width": "--width",
    "height": "--height",
    "vnc": "--vnc",
    "allow_clipboard": "--clipboard",
    "ai_command": "--ai-command",
}


def _ignored_option_warnings(mode_id: str, opts: WorkspaceOptions) -> List[str]:
    ignored: List[str] = []
    for attr, modes in _OPTION_MODES.items():
        if mode_id in modes:
            continue
        value = getattr(opts, attr)
        if attr == "width" and value == 1920:
            continue
        if attr == "height" and value == 1080:
            continue
        if attr == "display" and value == 99:
            continue
        is_set = bool(value) if not isinstance(value, bool) else value
        if is_set:
            ignored.append(_OPTION_FLAGS.get(attr, "--" + attr.replace("_", "-")))
    if ignored:
        return [f"'{mode_id}' 모드에서는 다음 옵션이 무시됩니다: {', '.join(sorted(set(ignored)))}"]
    return []


def _validate_common_options(opts: WorkspaceOptions) -> None:
    if not (1 <= int(opts.display) <= 999):
        raise ValueError("--display 값은 1~999 사이여야 합니다.")
    if not (320 <= int(opts.width) <= 7680) or not (320 <= int(opts.height) <= 7680):
        raise ValueError("--width/--height 값은 320~7680 사이여야 합니다.")


def _windows_path_re() -> re.Pattern:
    return re.compile(r"^[A-Za-z]:[\\/].+")


def _validate_windows_path(path: str) -> None:
    if not _windows_path_re().match(path.strip()):
        raise ValueError(
            "Windows Sandbox의 --shared-folder는 Windows 절대 경로(예: C:\\shared\\ai-exchange)여야 합니다. "
            "WSL/Linux 경로는 샌드박스가 읽지 못합니다."
        )


def parse_rdp_address(address: Optional[str]) -> Tuple[str, Optional[int]]:
    """Validate ``HOST[:PORT]`` for an .rdp file. IPv6 literals are rejected."""
    if address is None or not str(address).strip():
        raise ValueError("rdp 모드는 --address HOST[:PORT]가 필요합니다 (예: 192.168.0.10 또는 ai-vm.local:3389).")
    addr = str(address).strip()
    host, port = addr, None
    if addr.count(":") == 1:
        host, port_s = addr.split(":", 1)
        if not port_s.isdigit() or not (1 <= int(port_s) <= 65535):
            raise ValueError(f"RDP 포트가 올바르지 않습니다: {port_s!r} (1~65535)")
        port = int(port_s)
    elif ":" in addr:
        raise ValueError("IPv6 주소 표기는 지원하지 않습니다 — 호스트 이름 또는 IPv4를 사용하세요.")
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,251}[A-Za-z0-9])?", host):
        raise ValueError(f"RDP 호스트 주소가 올바르지 않습니다: {host!r}")
    return host, port


# --------------------------------------------------------------------------- #
# Escaping helpers
# --------------------------------------------------------------------------- #
def _xml_text(value: str) -> str:
    """Escape text for XML 1.0 element content and strip illegal control chars."""
    cleaned = "".join(ch for ch in str(value) if ch in "\t\n\r" or ord(ch) >= 0x20)
    return xml_escape(cleaned)


def ps_quote(value: str) -> str:
    """Quote a string as a PowerShell single-quoted literal."""
    return "'" + str(value).replace("'", "''") + "'"


def sh_quote(value: str) -> str:
    """Quote a string as a POSIX shell single-quoted literal."""
    return "'" + str(value).replace("'", "'\"'\"'") + "'"


# --------------------------------------------------------------------------- #
# Generators
# --------------------------------------------------------------------------- #
def _gen_win_sandbox(opts: WorkspaceOptions) -> List[GeneratedFile]:
    lines = ["<Configuration>", "  <VGpu>Disable</VGpu>"]
    net = "Enable" if opts.allow_network else "Disable"
    clip = "Enable" if opts.allow_clipboard else "Disable"
    lines.append(f"  <Networking>{net}</Networking>")
    lines.append(f"  <ClipboardRedirection>{clip}</ClipboardRedirection>")
    if opts.shared_folder:
        folder = opts.shared_folder.strip()
        _validate_windows_path(folder)
        readonly = "false" if opts.shared_write else "true"
        lines.extend(
            [
                "  <MappedFolders>",
                "    <MappedFolder>",
                f"      <HostFolder>{_xml_text(folder)}</HostFolder>",
                "      <SandboxFolder>C:\\Users\\WDAGUtilityAccount\\Desktop\\shared</SandboxFolder>",
                f"      <ReadOnly>{readonly}</ReadOnly>",
                "    </MappedFolder>",
                "  </MappedFolders>",
            ]
        )
    if opts.command:
        lines.extend(
            [
                "  <LogonCommand>",
                f"    <Command>{_xml_text(opts.command)}</Command>",
                "  </LogonCommand>",
            ]
        )
    lines.append("</Configuration>")
    wsb = "\n".join(lines) + "\n"
    cmd = "\r\n".join(
        [
            "@echo off",
            "rem human-ai-desk generated launcher - review before running",
            'start "" "%~dp0ai-sandbox.wsb"',
            "",
        ]
    )
    return [
        GeneratedFile("ai-sandbox.wsb", wsb, executable=False),
        GeneratedFile("open-sandbox.cmd", cmd, executable=False),
    ]


_PS_HEADER = """# human-ai-desk generated script - review before running.
# Windows virtual desktop helper using Win+Ctrl key combinations via keybd_event.
$ErrorActionPreference = 'Stop'
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class HadNative {
    [DllImport("user32.dll")]
    public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
}
"@
function Send-HadCombo([byte[]]$Keys) {
    foreach ($k in $Keys) { [HadNative]::keybd_event($k, 0, 0, [UIntPtr]::Zero) }
    [array]::Reverse($Keys)
    foreach ($k in $Keys) { [HadNative]::keybd_event($k, 0, 2, [UIntPtr]::Zero) }
}
"""


def _ps_desktop_script(comment: str, combo: str, message: str) -> str:
    return _PS_HEADER + f"\n# {comment}\nSend-HadCombo @({combo})\nWrite-Host {ps_quote(message)}\n"


def _gen_win_virtual_desktop(opts: WorkspaceOptions) -> List[GeneratedFile]:
    files = [
        GeneratedFile(
            "goto-ai.ps1",
            _ps_desktop_script(
                "Switch to the AI virtual desktop (Win+Ctrl+Right).",
                "0x5B, 0x11, 0x27",
                "human-ai-desk: switched to AI workspace (virtual desktop right).",
            ),
        ),
        GeneratedFile(
            "goto-human.ps1",
            _ps_desktop_script(
                "Switch back to the human virtual desktop (Win+Ctrl+Left).",
                "0x5B, 0x11, 0x25",
                "human-ai-desk: switched to human workspace (virtual desktop left).",
            ),
        ),
        GeneratedFile(
            "new-desktop.ps1",
            _ps_desktop_script(
                "Create a new virtual desktop for AI work (Win+Ctrl+D).",
                "0x5B, 0x11, 0x44",
                "human-ai-desk: created a new virtual desktop.",
            ),
        ),
        GeneratedFile(
            "close-desktop.ps1",
            _ps_desktop_script(
                "Close the current virtual desktop (Win+Ctrl+F4).",
                "0x5B, 0x11, 0x73",
                "human-ai-desk: closed the current virtual desktop.",
            ),
        ),
    ]
    if opts.ai_command:
        content = (
            "# human-ai-desk generated script - review before running.\n"
            "# Launches the AI workspace command on the current desktop.\n"
            f"$hadCommand = {ps_quote(opts.ai_command)}\n"
            "Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', $hadCommand\n"
        )
        files.append(GeneratedFile("launch-ai-app.ps1", content))
    return files


def _gen_rdp(opts: WorkspaceOptions) -> List[GeneratedFile]:
    host, port = parse_rdp_address(opts.address)
    lines = [
        "screen mode id:i:2",
        f"use multimon:i:{1 if opts.multimon else 0}",
        f"desktopwidth:i:{int(opts.width)}",
        f"desktopheight:i:{int(opts.height)}",
        "session bpp:i:32",
        f"full address:s:{host}",
    ]
    if port is not None:
        lines.append(f"server port:i:{port}")
    lines.extend(
        [
            "prompt for credentials:i:1",
            "authentication level:i:2",
            "negotiate security layer:i:1",
            "enablecredsspsupport:i:1",
            f"redirectclipboard:i:{1 if opts.allow_clipboard else 0}",
            "redirectprinters:i:0",
            "redirectcomports:i:0",
            "redirectsmartcards:i:0",
            "redirectdrives:i:0",
            "audiomode:i:2",
            "disable wallpaper:i:1",
        ]
    )
    rdp = "\r\n".join(lines) + "\r\n"
    cmd = "\r\n".join(
        [
            "@echo off",
            "rem human-ai-desk generated launcher - review before running",
            'start "" mstsc.exe "%~dp0ai-desk.rdp"',
            "",
        ]
    )
    return [
        GeneratedFile("ai-desk.rdp", rdp, executable=False),
        GeneratedFile("launch-rdp.cmd", cmd, executable=False),
    ]


def _gen_linux_xvfb(opts: WorkspaceOptions) -> List[GeneratedFile]:
    display = int(opts.display)
    geometry = f"{int(opts.width)}x{int(opts.height)}x24"
    ai_cmd_block = ""
    if opts.ai_command:
        ai_cmd_block = f"AI_CMD={sh_quote(opts.ai_command)}\n"
    run_script = f"""#!/usr/bin/env bash
# human-ai-desk generated script - review before running.
# Starts an isolated headless X display with Xvfb; your main desktop is untouched.
set -euo pipefail

DISPLAY_NUM="${{HAD_DISPLAY_NUM:-{display}}}"
GEOMETRY="${{HAD_GEOMETRY:-{geometry}}}"
{ai_cmd_block}
if ! command -v Xvfb >/dev/null 2>&1; then
  echo "[human-ai-desk] Xvfb not found. Install: sudo apt install xvfb" >&2
  exit 1
fi

XVFB_PID=""
cleanup() {{
  if [[ -n "${{XVFB_PID}}" ]] && kill -0 "$XVFB_PID" 2>/dev/null; then
    kill "$XVFB_PID" 2>/dev/null || true
    wait "$XVFB_PID" 2>/dev/null || true
  fi
}}
trap cleanup EXIT INT TERM

Xvfb ":$DISPLAY_NUM" -screen 0 "$GEOMETRY" -nolisten tcp >/dev/null 2>&1 &
XVFB_PID=$!
sleep 0.5
export DISPLAY=":$DISPLAY_NUM"

if [[ -n "${{AI_CMD:-}}" ]]; then
  echo "[human-ai-desk] running AI workspace command on $DISPLAY"
  bash -lc "$AI_CMD"
elif [[ $# -gt 0 ]]; then
  "$@"
else
  echo "[human-ai-desk] Xvfb :$DISPLAY_NUM is ready (DISPLAY=:$DISPLAY_NUM)."
  echo "Run your AI tool inside it, for example: DISPLAY=:$DISPLAY_NUM your-app"
  echo "Press Ctrl+C to stop the virtual display."
  wait "$XVFB_PID"
fi
"""
    files = [GeneratedFile("run-ai-display.sh", run_script, executable=True)]

    if opts.vnc:
        vnc_script = f"""#!/usr/bin/env bash
# human-ai-desk generated script - review before running.
# Exposes the virtual display over VNC bound to localhost (127.0.0.1) ONLY.
# x11vnc runs without a password on the loopback interface; for a password
# add `-passwd <password>` to the x11vnc line. For remote access use an SSH tunnel.
set -euo pipefail

DISPLAY_NUM="${{HAD_DISPLAY_NUM:-{display}}}"
for tool in x11vnc websockify; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "[human-ai-desk] '$tool' not found. Install: sudo apt install x11vnc websockify novnc" >&2
    exit 1
  fi
done

x11vnc -display ":$DISPLAY_NUM" -localhost -nopw -forever -shared -rfbport 5900 >/dev/null 2>&1 &
VNC_PID=$!
cleanup() {{ kill "$VNC_PID" 2>/dev/null || true; }}
trap cleanup EXIT INT TERM

echo "[human-ai-desk] open http://127.0.0.1:6080/vnc.html (localhost only)."
echo "Press Ctrl+C to stop the VNC viewer bridge."
websockify --web /usr/share/novnc 127.0.0.1:6080 127.0.0.1:5900
"""
        files.append(GeneratedFile("view-vnc.sh", vnc_script, executable=True))

    return files


def generate_artifacts(
    mode_id: str, options: Optional[WorkspaceOptions] = None
) -> Tuple[List[GeneratedFile], List[str]]:
    """Generate the artifact set for ``mode_id`` in memory (no files are written)."""
    if mode_id not in MODES:
        raise ValueError(f"알 수 없는 모드: {mode_id!r} (사용 가능: {', '.join(MODES)})")
    opts = options or WorkspaceOptions()
    _validate_common_options(opts)
    warnings = _ignored_option_warnings(mode_id, opts)
    if mode_id == "win-sandbox":
        files = _gen_win_sandbox(opts)
    elif mode_id == "win-virtual-desktop":
        files = _gen_win_virtual_desktop(opts)
    elif mode_id == "rdp":
        files = _gen_rdp(opts)
    else:
        files = _gen_linux_xvfb(opts)
    return files, warnings


# --------------------------------------------------------------------------- #
# State store
# --------------------------------------------------------------------------- #
def default_state() -> dict:
    return {"version": STATE_VERSION, "mode": None, "side": "human", "generated": {}, "history": []}


def state_path(home: Path) -> Path:
    return Path(home) / "state.json"


def load_state(home: Path) -> dict:
    path = state_path(home)
    if not path.exists():
        return default_state()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StateError(f"state.json을 읽을 수 없습니다 ({path}): {exc}") from exc
    if not isinstance(raw, dict):
        raise StateError(f"state.json 형식이 올바르지 않습니다 ({path})")
    state = default_state()
    side = raw.get("side", "human")
    if not isinstance(side, str) or side not in SIDES:
        raise StateError(f"state.json의 side가 올바르지 않습니다: {side!r}")
    mode = raw.get("mode")
    if mode is not None:
        # Type-check before the dict membership test: a list/dict value would
        # otherwise raise an uncaught TypeError (unhashable) instead of StateError.
        if not isinstance(mode, str):
            raise StateError(f"state.json의 mode가 문자열이 아닙니다: {mode!r}")
        if mode not in MODES:
            raise StateError(f"state.json에 알 수 없는 모드가 있습니다: {mode!r}")
    generated = raw.get("generated", {})
    if not isinstance(generated, dict):
        raise StateError("state.json의 generated 항목이 올바르지 않습니다.")
    clean_generated: Dict[str, Any] = {}
    for key, value in generated.items():
        if key not in MODES or not isinstance(value, dict):
            continue
        files = value.get("files", [])
        if not isinstance(files, list):
            files = []
        clean_generated[key] = {
            "dir": str(value.get("dir", "")),
            "files": [str(f) for f in files],
            "created_at": str(value.get("created_at", "")),
        }
    history = raw.get("history", [])
    if not isinstance(history, list):
        history = []
    state.update(
        {
            "mode": mode,
            "side": side,
            "generated": clean_generated,
            "history": history[-HISTORY_LIMIT:],
        }
    )
    return state


def save_state(home: Path, state: dict) -> Path:
    home = Path(home)
    state["history"] = list(state.get("history", []))[-HISTORY_LIMIT:]
    text = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return util.atomic_write_text(state_path(home), text)


def _append_history(state: dict, entry: dict) -> None:
    history = list(state.get("history", []))
    history.append(entry)
    state["history"] = history[-HISTORY_LIMIT:]


# --------------------------------------------------------------------------- #
# HUD
# --------------------------------------------------------------------------- #
_RESET = "\033[0m"
_SIDE_COLORS = {"human": "\033[1;36m", "ai": "\033[1;35m"}


def _side_label(side: str) -> str:
    if side == "ai":
        return "🤖 AI WORKSPACE · AI 전용 작업공간"
    return "👤 HUMAN DESK · 사람 작업창"


def format_hud(state: Mapping[str, Any], env: Optional[Environment] = None, color: bool = True) -> str:
    """Terminal HUD banner (ANSI colors only when ``color=True``)."""
    side = state.get("side", "human")
    if side not in SIDES:
        side = "human"
    mode_id = state.get("mode")
    if mode_id in MODES:
        mode_line = f"{mode_id} — {MODES[mode_id].title}"
    else:
        mode_line = mode_id or "(미초기화 — init-sandbox를 실행하세요)"
    next_side = "human" if side == "ai" else "ai"
    plain_lines = [
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"  {_side_label(side)}",
        f"  모드: {mode_line}",
        f"  다음 전환: python3 -m human_ai_desk switch {next_side}",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
    ]
    if not color:
        return "\n".join(plain_lines)
    c = _SIDE_COLORS[side]
    colored = [plain_lines[0], f"{c}{plain_lines[1]}{_RESET}", plain_lines[2], plain_lines[3], plain_lines[4]]
    return "\n".join(colored)


_HUD_CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; min-height: 100vh; font-family: -apple-system, "Segoe UI", "Noto Sans KR", sans-serif;
       display: flex; align-items: center; justify-content: center; padding: 32px; transition: background 0.2s; }
body.side-human { background: radial-gradient(circle at 30% 20%, #14414f, #0b1e26 70%); color: #e6f7fb; }
body.side-ai { background: radial-gradient(circle at 30% 20%, #46206b, #1d1030 70%); color: #f3e9ff; }
main { max-width: 760px; width: 100%; background: rgba(0, 0, 0, 0.35); border-radius: 24px;
       padding: 40px 44px; box-shadow: 0 20px 60px rgba(0, 0, 0, 0.45); }
.eyebrow { margin: 0 0 8px; font-size: 13px; letter-spacing: 0.14em; text-transform: uppercase; opacity: 0.7; }
h1 { margin: 0 0 12px; font-size: 40px; line-height: 1.15; }
.mode { font-size: 20px; margin: 0 0 20px; font-weight: 600; }
.hint { font-size: 16px; margin: 0 0 20px; }
code { background: rgba(255, 255, 255, 0.14); padding: 4px 8px; border-radius: 8px; font-size: 0.95em; }
ul { margin: 0 0 20px; padding-left: 20px; line-height: 1.7; }
.updated { font-size: 13px; opacity: 0.65; margin: 0 0 8px; }
.note { font-size: 13px; opacity: 0.8; margin: 0; }
"""


def render_hud_html(state: Mapping[str, Any], env: Optional[Environment] = None) -> str:
    """Render a self-contained HTML HUD (no external assets, all values escaped)."""
    side = state.get("side", "human")
    if side not in SIDES:
        side = "human"
    mode_id = state.get("mode")
    if mode_id in MODES:
        mode_title = f"{mode_id} — {MODES[mode_id].title}"
        mode_summary = MODES[mode_id].summary
    else:
        mode_title = str(mode_id or "(미초기화 — init-sandbox를 실행하세요)")
        mode_summary = ""
    next_side = "human" if side == "ai" else "ai"
    generated = state.get("generated", {}) if isinstance(state.get("generated"), dict) else {}
    files: List[str] = []
    if mode_id in generated and isinstance(generated.get(mode_id), dict):
        files = [str(f) for f in generated[mode_id].get("files", [])]
    updated = util.now_iso()

    title = "🤖 AI 전용 작업공간" if side == "ai" else "👤 사람 작업창"
    env_line = ""
    if env is not None:
        env_line = f"{env.system}{' (WSL)' if env.is_wsl else ''} · 세션: {env.session_type}"

    file_items = "".join(f"<li><code>{html.escape(name)}</code></li>" for name in files) or "<li>아직 생성된 파일이 없습니다.</li>"
    summary_html = f'<p class="hint">{html.escape(mode_summary)}</p>' if mode_summary else ""
    env_html = f'<p class="updated">환경: {html.escape(env_line)}</p>' if env_line else ""

    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>human-ai-desk HUD — {html.escape(side.upper())}</title>
<style>{_HUD_CSS}</style>
</head>
<body class="side-{html.escape(side)}">
<main>
  <p class="eyebrow">human-ai-desk · 전환 HUD</p>
  <h1>{html.escape(title)}</h1>
  <p class="mode">모드: {html.escape(mode_title)}</p>
  {summary_html}
  <p class="hint">다음 전환: <code>python3 -m human_ai_desk switch {html.escape(next_side)}</code></p>
  <ul>{file_items}</ul>
  <p class="updated">갱신: {html.escape(updated)}</p>
  {env_html}
  <p class="note">이 파일은 <code>init-sandbox</code> / <code>switch</code> 실행 때마다 다시 생성됩니다. 브라우저에서 열어 두고 새로고침하세요. 이 도구는 스크립트를 자동 실행하지 않습니다.</p>
</main>
</body>
</html>
"""


def write_hud_html(home: Path, state: Mapping[str, Any], env: Optional[Environment] = None) -> Path:
    path = Path(home) / "generated" / "hud.html"
    util.atomic_write_text(path, render_hud_html(state, env))
    return path


# --------------------------------------------------------------------------- #
# Operations: init / switch / list
# --------------------------------------------------------------------------- #
@dataclass
class InitResult:
    mode: str
    directory: str
    files: List[str]
    relative_files: List[str]
    warnings: List[str]
    recommended: bool
    hud_path: str


@dataclass
class SwitchResult:
    side: str
    mode: str
    hud_path: str
    instructions: List[str]
    missing_files: List[str]


def init_workspace(
    home: Path,
    mode_id: Optional[str] = None,
    options: Optional[WorkspaceOptions] = None,
    env: Optional[Environment] = None,
) -> InitResult:
    """Generate artifacts for ``mode_id`` (default: recommended) and record state.

    Writes only under ``<home>/generated/<mode>/`` and ``<home>/state.json``;
    never executes anything.
    """
    home = Path(home)
    env = env or detect_environment()
    opts = options or WorkspaceOptions()
    if mode_id is None:
        mode_id = recommend_mode(env)
    if mode_id not in MODES:
        raise WorkspaceError(f"알 수 없는 모드: {mode_id!r} (사용 가능: {', '.join(MODES)})")
    avail = mode_availability(mode_id, env)
    if not avail.available:
        raise WorkspaceError(
            f"'{mode_id}' 모드는 이 환경에서 사용할 수 없습니다: " + " ".join(avail.reasons)
            + (" " + " ".join(avail.hints) if avail.hints else "")
        )

    files, warnings = generate_artifacts(mode_id, opts)
    out_dir = home / "generated" / mode_id
    for gen in files:
        util.atomic_write_text(out_dir / gen.name, gen.content, executable=gen.executable)

    state = load_state(home)
    state["mode"] = mode_id
    if state.get("side") not in SIDES:
        state["side"] = "human"
    state["generated"][mode_id] = {
        "dir": str(out_dir),
        "files": [gen.name for gen in files],
        "created_at": util.now_iso(),
    }
    _append_history(state, {"ts": util.now_iso(), "event": "init", "mode": mode_id, "side": state["side"]})
    save_state(home, state)
    hud_path = write_hud_html(home, state, env)
    util.append_audit(
        home,
        {"component": "workspace", "event": "init", "mode": mode_id, "files": [gen.name for gen in files]},
    )
    return InitResult(
        mode=mode_id,
        directory=str(out_dir),
        files=[str(out_dir / gen.name) for gen in files],
        relative_files=[gen.name for gen in files],
        warnings=list(warnings),
        recommended=(mode_id == recommend_mode(env)),
        hud_path=str(hud_path),
    )


def _launch_instructions(mode_id: str, side: str, home: Path, generated_files: Sequence[str]) -> List[str]:
    home = Path(home)
    d = home / "generated" / mode_id
    if mode_id == "win-sandbox":
        if side == "ai":
            return [
                f"Windows에서 실행: {d}\\open-sandbox.cmd (또는 {d}\\ai-sandbox.wsb 더블클릭)",
                "샌드박스 창이 AI 전용 작업공간입니다. 호스트 데스크톱은 사람 작업창으로 남습니다.",
            ]
        return ["Windows Sandbox 창을 닫거나 최소화하세요 — 호스트 데스크톱이 사람 작업창입니다."]
    if mode_id == "win-virtual-desktop":
        if side == "ai":
            lines = [
                f'PowerShell에서 실행: powershell -ExecutionPolicy Bypass -File "{d}\\goto-ai.ps1" (Win+Ctrl+→ 와 동일)',
                f'처음이라면 새 데스크톱 생성: powershell -ExecutionPolicy Bypass -File "{d}\\new-desktop.ps1"',
            ]
            if "launch-ai-app.ps1" in generated_files:
                lines.append(f'AI 앱 실행: powershell -ExecutionPolicy Bypass -File "{d}\\launch-ai-app.ps1"')
            return lines
        return [f'PowerShell에서 실행: powershell -ExecutionPolicy Bypass -File "{d}\\goto-human.ps1" (Win+Ctrl+← 와 동일)']
    if mode_id == "rdp":
        if side == "ai":
            return [
                f"실행: {d}\\launch-rdp.cmd (mstsc로 ai-desk.rdp 접속)",
                "원격 세션이 AI 전용 작업공간입니다. 자격 증명은 저장되지 않으며 접속 때 직접 입력합니다.",
            ]
        return ["mstsc(RDP) 창을 최소화하거나 연결을 끊으세요 — 로컬 데스크톱이 사람 작업창입니다."]
    # linux-xvfb
    if side == "ai":
        lines = [
            f'실행: bash "{d}/run-ai-display.sh" [실행할 AI 명령...]',
        ]
        if "view-vnc.sh" in generated_files:
            lines.append(f'화면 보기(localhost 전용): bash "{d}/view-vnc.sh" → http://127.0.0.1:6080/vnc.html')
        else:
            lines.append("화면까지 보려면 `init-sandbox --mode linux-xvfb --vnc`로 view-vnc.sh를 추가 생성하세요.")
        return lines
    return ["가상 디스플레이 프로세스(run-ai-display.sh)를 Ctrl+C로 종료하거나, 다른 터미널에서 사람 작업을 이어가세요."]


def switch_workspace(
    home: Path,
    side: str,
    mode: Optional[str] = None,
    env: Optional[Environment] = None,
) -> SwitchResult:
    """Record a switch to ``human`` or ``ai`` side and refresh the HUD.

    Requires the target mode to be initialized first (``init-sandbox``).
    Never executes a generated script; returns the exact commands for the user.
    """
    home = Path(home)
    if side not in SIDES:
        raise WorkspaceError("side는 'ai' 또는 'human'이어야 합니다.")
    env = env or detect_environment()
    state = load_state(home)
    if mode is not None and mode not in MODES:
        raise WorkspaceError(f"알 수 없는 모드: {mode!r}")
    target = mode or state.get("mode")
    if not target:
        raise WorkspaceError(
            "아직 초기화된 작업공간이 없습니다. 먼저 `python3 -m human_ai_desk init-sandbox`를 실행하세요."
        )
    entry = state.get("generated", {}).get(target)
    if not entry:
        raise WorkspaceError(
            f"'{target}' 모드가 아직 초기화되지 않았습니다. "
            f"먼저 `python3 -m human_ai_desk init-sandbox --mode {target}`를 실행하세요."
        )
    files = list(entry.get("files", []))
    missing = [f for f in files if not (home / "generated" / target / f).exists()]

    state["mode"] = target
    state["side"] = side
    _append_history(state, {"ts": util.now_iso(), "event": "switch", "mode": target, "side": side})
    save_state(home, state)
    hud_path = write_hud_html(home, state, env)
    util.append_audit(home, {"component": "workspace", "event": "switch", "mode": target, "side": side})
    instructions = _launch_instructions(target, side, home, files)
    return SwitchResult(
        side=side,
        mode=target,
        hud_path=str(hud_path),
        instructions=instructions,
        missing_files=missing,
    )


def build_mode_rows(env: Environment, state: Optional[Mapping[str, Any]] = None) -> List[dict]:
    """Combine mode registry, environment availability and state into table rows."""
    state = state or {}
    generated = state.get("generated", {}) if isinstance(state, Mapping) else {}
    rec = recommend_mode(env)
    rows: List[dict] = []
    for mid, info in MODES.items():
        av = mode_availability(mid, env)
        entry = generated.get(mid) if isinstance(generated, Mapping) else None
        entry = entry if isinstance(entry, Mapping) else {}
        rows.append(
            {
                "id": mid,
                "title": info.title,
                "isolation": info.isolation,
                "summary": info.summary,
                "available": av.available,
                "reasons": list(av.reasons),
                "hints": list(av.hints),
                "initialized": bool(entry),
                "files": list(entry.get("files", [])) if entry else [],
                "dir": str(entry.get("dir", "")) if entry else "",
                "recommended": mid == rec,
                "active": bool(state and state.get("mode") == mid),
            }
        )
    return rows


def format_mode_table(rows: Iterable[Mapping[str, Any]]) -> str:
    lines: List[str] = []
    for r in rows:
        mark = "★" if r.get("recommended") else " "
        avail = "사용가능" if r.get("available") else "사용불가"
        st = "초기화됨" if r.get("initialized") else "미초기화"
        active = " (현재 모드)" if r.get("active") else ""
        lines.append(f"{mark} {r['id']:<20} [{avail}] [{st}] {r['title']}{active}")
        lines.append(f"    격리: {r['isolation']} · {r['summary']}")
        for reason in r.get("reasons", []):
            lines.append(f"    · {reason}")
        for hint in r.get("hints", []):
            lines.append(f"    ⚠ {hint}")
        if r.get("initialized"):
            lines.append(f"    생성 위치: {r['dir']} ({len(r.get('files', []))}개 파일)")
    return "\n".join(lines)
