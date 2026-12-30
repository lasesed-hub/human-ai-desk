"""Command line interface: ``python3 -m human_ai_desk <command>``."""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__, killswitch as ksmod, release_ui, util, workspace_split as wsmod

EXIT_OK = 0
EXIT_ERR = 2


def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    try:
        return bool(sys.stdout.isatty())
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #
def _add_home(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--home",
        metavar="DIR",
        default=None,
        help="상태 디렉터리 (기본: $HUMAN_AI_DESK_HOME 또는 ~/.human-ai-desk)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m human_ai_desk",
        description=(
            "human-ai-desk — 비상 입력 잠금 킬스위치(기본 dry-run, 자동 해제 60초)와 "
            "사람 작업창 ↔ AI 전용 작업공간 분리 런처/HUD (무의존성 Python 3)."
        ),
    )
    parser.add_argument("--version", action="store_true", help="버전 출력")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    # killswitch
    p_kill = sub.add_parser(
        "killswitch",
        help="비상 키보드/입력 잠금 킬스위치 (기본 dry-run 시뮬레이션 · 자동 해제 기본 60초)",
        description=(
            "비상 입력 잠금 킬스위치. 기본은 dry-run 시뮬레이션이며 실제 입력을 차단하지 않습니다. "
            "실제 차단은 --live --i-understand-risk로만 켜지고, 자동 해제 타이머가 항상 동작합니다(최대 600초)."
        ),
    )
    p_kill.add_argument("--timeout", type=float, default=ksmod.DEFAULT_TIMEOUT, metavar="SEC",
                        help="자동 해제까지의 시간(초). 기본 60, 최대 600, 0 이하/무한 불가")
    p_kill.add_argument("--live", action="store_true", help="실제 입력 차단 (--i-understand-risk 필수)")
    p_kill.add_argument("--i-understand-risk", dest="i_understand_risk", action="store_true",
                        help="live 모드의 위험을 이해했음 (명시적 옵트인)")
    p_kill.add_argument("--adapter", default="auto", metavar="NAME",
                        help="auto | dry-run | mock | windows | linux-xinput (기본 auto)")
    p_kill.add_argument("--ui", action="store_true", help="마우스 클릭 해제 UI(Tkinter 오버레이) 표시")
    p_kill.add_argument("--demo", action="store_true", help="dry-run 시뮬레이션 데모(해제 경로 즉시 확인)")
    _add_home(p_kill)

    # init-sandbox
    p_init = sub.add_parser(
        "init-sandbox",
        help="작업공간 분리 파일(.wsb/.rdp/.ps1/.sh) 생성 (실행은 하지 않음)",
        description=(
            "사람 작업창과 AI 전용 작업공간을 분리하기 위한 파일을 <home>/generated/<mode>/에 생성합니다. "
            "생성된 스크립트는 자동 실행되지 않습니다 — 내용을 검토한 뒤 직접 실행하세요."
        ),
    )
    p_init.add_argument("--mode", default=None, metavar="MODE",
                        help="win-sandbox | win-virtual-desktop | rdp | linux-xvfb (기본: 환경 추천)")
    p_init.add_argument("--shared-folder", dest="shared_folder", default=None, metavar="WINPATH",
                        help="[win-sandbox] 호스트 공유 폴더 (Windows 경로, 예: C:\\shared\\ai-exchange)")
    p_init.add_argument("--shared-write", dest="shared_write", action="store_true",
                        help="[win-sandbox] 공유 폴더 쓰기 허용 (기본 읽기 전용)")
    p_init.add_argument("--network", action="store_true", help="[win-sandbox] 샌드박스 네트워크 허용 (기본 차단)")
    p_init.add_argument("--clipboard", action="store_true",
                        help="[win-sandbox/rdp] 클립보드 공유 허용 (기본 차단)")
    p_init.add_argument("--command", dest="logon_command", default=None, metavar="CMD",
                        help="[win-sandbox] 샌드박스 시작 시 실행할 LogonCommand")
    p_init.add_argument("--address", default=None, metavar="HOST[:PORT]",
                        help="[rdp] 접속할 별도 VM/PC 주소")
    p_init.add_argument("--multimon", action="store_true", help="[rdp] 다중 모니터 사용")
    p_init.add_argument("--display", type=int, default=99, metavar="N", help="[linux-xvfb] X 디스플레이 번호 (기본 99)")
    p_init.add_argument("--width", type=int, default=1920, metavar="PX", help="해상도 가로 (기본 1920)")
    p_init.add_argument("--height", type=int, default=1080, metavar="PX", help="해상도 세로 (기본 1080)")
    p_init.add_argument("--vnc", action="store_true",
                        help="[linux-xvfb] localhost 전용 VNC/noVNC 보기 스크립트(view-vnc.sh) 추가 생성")
    p_init.add_argument("--ai-command", dest="ai_command", default=None, metavar="CMD",
                        help="[win-virtual-desktop/linux-xvfb] AI 작업공간 안에서 실행할 명령")
    p_init.add_argument("--json", action="store_true", help="결과를 JSON으로 출력")
    _add_home(p_init)

    # status
    p_status = sub.add_parser("status", help="환경·현재 작업공간·모드·킬스위치 어댑터 상태")
    p_status.add_argument("--json", action="store_true", help="결과를 JSON으로 출력")
    _add_home(p_status)

    # switch
    p_switch = sub.add_parser("switch", help="사람 작업창(human) ↔ AI 전용 작업공간(ai) 전환 + HUD 갱신")
    p_switch.add_argument("side", choices=list(wsmod.SIDES), help="전환할 쪽: ai 또는 human")
    p_switch.add_argument("--mode", default=None, metavar="MODE",
                          help="초기화된 다른 모드로 함께 전환 (기본: 현재 모드)")
    p_switch.add_argument("--json", action="store_true", help="결과를 JSON으로 출력")
    _add_home(p_switch)

    # list
    p_list = sub.add_parser("list", help="분리 모드 목록 · 사용 가능 여부 · 초기화 여부")
    p_list.add_argument("--json", action="store_true", help="결과를 JSON으로 출력")
    _add_home(p_list)

    # hud
    p_hud = sub.add_parser("hud", help="현재 작업창 HUD 배너 출력 (선택: HTML HUD 갱신)")
    p_hud.add_argument("--no-color", dest="no_color", action="store_true", help="ANSI 색상 없이 출력")
    p_hud.add_argument("--html", action="store_true", help="<home>/generated/hud.html을 다시 생성하고 경로 출력")
    _add_home(p_hud)

    # version
    p_ver = sub.add_parser("version", help="버전 출력")

    return parser


# --------------------------------------------------------------------------- #
# killswitch
# --------------------------------------------------------------------------- #
def _console_wait(ks: ksmod.KillSwitch) -> None:
    try:
        while not ks.wait(0.25):
            pass
    except KeyboardInterrupt:
        ks.release("sigint")


def _killswitch_demo(ks: ksmod.KillSwitch, home: Path) -> int:
    print("=== human-ai-desk killswitch DEMO (dry-run 시뮬레이션 · 실제 입력 차단 없음) ===")
    ks.arm()
    print(ksmod.render_status(ks.status()))
    print("[demo] Esc 2회 입력 — 아직 해제되지 않아야 합니다")
    print("  released:", ks.feed_key("escape"))
    print("  released:", ks.feed_key("escape"))
    print("  " + ksmod.render_status(ks.status()).splitlines()[0])
    print("[demo] Esc 3회째 입력 — 복구 단축키로 즉시 해제")
    print("  released:", ks.feed_key("escape"))
    print("  " + ksmod.render_status(ks.status()))
    print("[demo] 재무장 후 마우스 왼쪽 3연타 — 마우스 해제 경로")
    ks.arm()
    released = False
    for _ in range(3):
        released = ks.feed_click("left")
    print("  released:", released)
    print("  " + ksmod.render_status(ks.status()))
    print("[demo] 자동 해제 타이머(0.2초) 확인")
    fast = ksmod.KillSwitch(timeout=0.2, dry_run=True, adapter=ksmod.DryRunAdapter(), home=home)
    fast.arm()
    print("  " + ksmod.render_status(fast.status()).splitlines()[0])
    released = fast.wait(2.0)
    print("  released:", released)
    print("  " + ksmod.render_status(fast.status()))
    print(f"감사 로그: {home / 'audit.jsonl'}")
    return EXIT_OK


def cmd_killswitch(args: argparse.Namespace, home: Path) -> int:
    if args.demo and args.live:
        raise ksmod.SafetyError("--demo는 dry-run 전용입니다 (--live와 함께 쓸 수 없음).")
    adapter: Optional[ksmod.InputAdapter] = None
    adapter_name = (args.adapter or "auto").strip().lower()
    if adapter_name != "auto":
        adapter = ksmod.build_adapter(adapter_name)
        if args.live and adapter_name in ("dry-run", "dryrun", "dry_run"):
            raise ksmod.SafetyError("live 모드에는 dry-run 어댑터를 쓸 수 없습니다 — --adapter auto|windows|linux-xinput.")
    ks = ksmod.KillSwitch(
        timeout=args.timeout,
        dry_run=not args.live,
        adapter=adapter,
        confirm_live=args.i_understand_risk,
        home=home,
    )
    if args.demo:
        return _killswitch_demo(ks, home)

    if not args.live:
        print("⚠️  DRY-RUN 모드: 실제 키보드·마우스 입력은 차단되지 않습니다 (상태 시뮬레이션만 기록).")
        print("    실제 차단: --live --i-understand-risk (자동 해제 기본 60초, 최대 600초, 무한 잠금 없음)")
    else:
        print("⚠️  LIVE 모드: 실제 입력 장치를 차단합니다. 자동 해제 타이머가 항상 켜집니다.")
        print("    해제: Ctrl+C · Esc×3 (2초 이내) · 해제 UI 클릭(--ui) · 타이머 만료")

    ks.install_sigint_handler()
    try:
        ks.arm()
        print(ksmod.render_status(ks.status()))
        if args.ui:
            result = release_ui.run_release_ui(ks)
            if result.startswith("unavailable"):
                print(f"해제 UI를 열 수 없어 콘솔 대기로 전환합니다 — {result}")
                _console_wait(ks)
        else:
            _console_wait(ks)
        print(ksmod.render_status(ks.status()))
        if ks.state == ksmod.SwitchState.RELEASE_FAILED:
            print(
                f"오류: 입력 잠금 해제에 실패했습니다 — 장치가 아직 차단된 상태일 수 있습니다: "
                f"{ks.last_adapter_error}",
                file=sys.stderr,
            )
            print(
                "      장치를 수동으로 되돌린 뒤(Linux: `xinput enable <id>`) 다시 실행하세요. "
                "해제가 확인될 때까지 상태는 release_failed 입니다.",
                file=sys.stderr,
            )
            return EXIT_ERR
        if ks.last_adapter_error:
            print(f"경고: 어댑터 해제 중 문제: {ks.last_adapter_error}", file=sys.stderr)
            return EXIT_ERR
        return EXIT_OK
    finally:
        # Only attempt the normal cleanup release while still armed. A failed
        # release stays in release_failed (reported with exit code 2 above) and
        # is never silently retried into a false "released" state.
        if ks.state == ksmod.SwitchState.ARMED:
            ks.release("manual")
        ks.restore_sigint_handler()


# --------------------------------------------------------------------------- #
# workspace commands
# --------------------------------------------------------------------------- #
def cmd_init(args: argparse.Namespace, home: Path) -> int:
    env = wsmod.detect_environment()
    opts = wsmod.WorkspaceOptions(
        shared_folder=args.shared_folder,
        shared_write=args.shared_write,
        allow_network=args.network,
        allow_clipboard=args.clipboard,
        command=args.logon_command,
        address=args.address,
        multimon=args.multimon,
        display=args.display,
        width=args.width,
        height=args.height,
        vnc=args.vnc,
        ai_command=args.ai_command,
    )
    result = wsmod.init_workspace(home, mode_id=args.mode, options=opts, env=env)
    if args.json:
        payload = dataclasses.asdict(result)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_OK
    print(f"✅ 작업공간 초기화 완료: {result.mode} — {wsmod.MODES[result.mode].title}")
    print(f"   생성 위치: {result.directory}")
    for name in result.relative_files:
        print(f"   - {name}")
    if result.recommended:
        print("   (현재 환경 추천 모드입니다)")
    for warning in result.warnings:
        print(f"⚠️  {warning}", file=sys.stderr)
    print("   생성된 파일은 자동 실행되지 않습니다 — 내용을 검토한 뒤 직접 실행하세요.")
    print(f"   HUD: {result.hud_path}")
    print("   다음 단계: python3 -m human_ai_desk switch ai")
    return EXIT_OK


def _status_payload(home: Path, env: wsmod.Environment) -> dict:
    state = wsmod.load_state(home)
    rows = wsmod.build_mode_rows(env, state)
    preflights = [dataclasses.asdict(pf) for pf in ksmod.adapter_preflights()]
    return {
        "version": __version__,
        "home": str(home),
        "environment": env.to_dict(),
        "recommended_mode": wsmod.recommend_mode(env),
        "state": state,
        "modes": rows,
        "killswitch_adapters": preflights,
    }


def cmd_status(args: argparse.Namespace, home: Path) -> int:
    env = wsmod.detect_environment()
    if args.json:
        print(json.dumps(_status_payload(home, env), ensure_ascii=False, indent=2))
        return EXIT_OK
    state = wsmod.load_state(home)
    rows = wsmod.build_mode_rows(env, state)
    rec = wsmod.recommend_mode(env)
    lines: List[str] = [
        f"human-ai-desk {__version__} · 홈: {home}",
        f"환경: {env.system}{' (WSL)' if env.is_wsl else ''} · 세션: {env.session_type}",
        f"추천 모드: {rec} — {wsmod.MODES[rec].title}",
        "",
        wsmod.format_hud(state, env, color=_supports_color()),
        "",
        wsmod.format_mode_table(rows),
        "",
        "킬스위치 어댑터 (기본은 dry-run 시뮬레이션):",
    ]
    for pf in ksmod.adapter_preflights():
        avail = "사용가능" if pf.available else "사용불가"
        kind = "live" if pf.live else "simulation"
        lines.append(f"  - {pf.adapter:<22} [{avail}] [{kind}] {pf.reason}")
        for hint in pf.hints:
            lines.append(f"      ⚠ {hint}")
    if env.notes:
        lines.append("")
        lines.append("참고:")
        for note in env.notes:
            lines.append(f"  · {note}")
    lines.append("")
    lines.append("⚠️  단일 모니터·단일 OS 세션에서 하드웨어 마우스 커서 2개를 완벽히 분리하는 것은 OS 구조상 불가능합니다.")
    lines.append("    격리 데스크톱(Windows Sandbox) · 별도 세션(RDP/VM·다른 PC) · 가상 디스플레이(Xvfb)가 안정적인 정석입니다.")
    print("\n".join(lines))
    return EXIT_OK


def cmd_switch(args: argparse.Namespace, home: Path) -> int:
    env = wsmod.detect_environment()
    result = wsmod.switch_workspace(home, args.side, mode=args.mode, env=env)
    state = wsmod.load_state(home)
    if args.json:
        payload = dataclasses.asdict(result)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_OK
    print(wsmod.format_hud(state, env, color=_supports_color()))
    print()
    print(f"전환 완료: {result.side.upper()} · 모드 {result.mode}")
    print("실행 안내 (자동 실행하지 않음):")
    for line in result.instructions:
        print(f"  • {line}")
    if result.missing_files:
        print(f"⚠️  생성된 파일이 일부 없습니다: {', '.join(result.missing_files)} "
              f"— `init-sandbox --mode {result.mode}`로 다시 생성하세요.")
    print(f"HUD 갱신: {result.hud_path}")
    return EXIT_OK


def cmd_list(args: argparse.Namespace, home: Path) -> int:
    env = wsmod.detect_environment()
    state = wsmod.load_state(home)
    rows = wsmod.build_mode_rows(env, state)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return EXIT_OK
    rec = wsmod.recommend_mode(env)
    print(f"추천 모드: {rec} · 환경: {env.system}{' (WSL)' if env.is_wsl else ''}/{env.session_type}")
    print(wsmod.format_mode_table(rows))
    print()
    print("참고: 단일 모니터·단일 OS 세션에서 하드웨어 마우스 커서 2개를 완벽히 분리하는 것은 OS 구조상 불가능합니다.")
    print("      격리 데스크톱(Windows Sandbox) · 별도 세션(RDP/VM·다른 PC) · 가상 디스플레이(Xvfb)가 정석입니다.")
    return EXIT_OK


def cmd_hud(args: argparse.Namespace, home: Path) -> int:
    env = wsmod.detect_environment()
    state = wsmod.load_state(home)
    color = False if args.no_color else _supports_color()
    print(wsmod.format_hud(state, env, color=color))
    if args.html:
        path = wsmod.write_hud_html(home, state, env)
        print(f"HTML HUD: {path}")
    return EXIT_OK


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if getattr(args, "version", False) or args.command == "version":
            print(f"human-ai-desk {__version__}")
            return EXIT_OK
        if not args.command:
            parser.print_help()
            return EXIT_OK
        home = util.resolve_home(getattr(args, "home", None))
        if args.command == "killswitch":
            return cmd_killswitch(args, home)
        if args.command == "init-sandbox":
            return cmd_init(args, home)
        if args.command == "status":
            return cmd_status(args, home)
        if args.command == "switch":
            return cmd_switch(args, home)
        if args.command == "list":
            return cmd_list(args, home)
        if args.command == "hud":
            return cmd_hud(args, home)
        parser.print_help()
        return EXIT_OK
    except (ksmod.SafetyError, wsmod.WorkspaceError, ValueError, OSError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return EXIT_ERR
    except KeyboardInterrupt:
        print("\n중단되었습니다.", file=sys.stderr)
        return 130
