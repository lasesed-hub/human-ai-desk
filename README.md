# 🖥️ human-ai-desk

**비상 키보드/입력 잠금 킬스위치 + 사람 작업창 ↔ AI 전용 작업공간 분리 런처 & 전환 HUD**

*Zero-dependency Python 3 toolkit pairing an emergency input-lock killswitch with a human-desk ↔ AI-workspace separation launcher and switching HUD.*

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)](#-기술-스택--테스트)
[![Dependencies: 0](https://img.shields.io/badge/dependencies-0-brightgreen.svg)](#-기술-스택--테스트)
[![Tests: 168 passing](https://img.shields.io/badge/tests-168%20passing-success.svg)](#-기술-스택--테스트)

**핵심 3줄 · Key features**
- 비상 입력 잠금 킬스위치 — 항상 타임아웃(기본 60초·최대 600초), 4가지 해제 경로, 기본은 dry-run 시뮬레이션
- 사람 작업창 ↔ AI 전용 작업공간 분리 4모드(`win-sandbox` · `win-virtual-desktop` · `rdp` · `linux-xvfb`)와 전환 HUD
- 100% 로컬 · 생성 스크립트 자동 실행 없음 · 168개 단위 테스트

**복붙 퀵스타트 · Quick start (30초)**
```bash
git clone https://github.com/lasesed-hub/human-ai-desk.git && cd human-ai-desk
python3 -m human_ai_desk killswitch --demo   # 실제 입력 차단 없이 해제 경로 시연
python3 -m unittest discover -s tests        # 168 tests
```

---

## 한눈에 보기 (한국어)

**human-ai-desk**는 한 대의 PC에서 **사람의 작업 공간**과 **AI에게 맡긴 작업 공간**을 분리해 쓰는 사람을 위한 무의존성 Python 3 도구입니다.
Python 3.9+ 표준 라이브러리만으로 동작하며 외부 패키지·계정·서버·네트워크 호출이 **전혀 없습니다**.

- 🛑 **비상 입력 잠금 킬스위치** — 입력이 폭주하거나 키보드가 말을 안 들을 때 즉시 잠그고, **자동 해제 타이머(기본 60초, 최대 600초, 무한 잠금 불가)**로 반드시 풀립니다. **기본값은 Dry-run 시뮬레이션**이라 실수로 PC가 먹통이 되지 않습니다.
- 🧩 **작업공간 분리 4모드** — `win-sandbox`(Windows Sandbox `.wsb` 자동 생성) · `win-virtual-desktop`(Win+Ctrl 가상 데스크톱 스크립트) · `rdp`(별도 VM/PC `.rdp`) · `linux-xvfb`(헤드리스 Xvfb + localhost VNC). `init-sandbox`가 스크립트를 생성하고, `switch`가 전환 안내와 HUD를 갱신합니다.
- 🖥️ **전환 HUD** — 터미널 배너(`hud`)와 자체 완결 HTML HUD(`~/.human-ai-desk/generated/hud.html`)로 지금이 **👤 사람 작업창**인지 **🤖 AI 전용 작업공간**인지 색으로 구분합니다.
- 🔍 **100% 로컬 · 자동 실행 없음** — 생성된 `.wsb`/`.ps1`/`.sh`/`.cmd`/`.rdp`는 **사용자가 검토한 뒤 직접 실행**합니다. 이 도구는 어떤 스크립트도 대신 실행하지 않습니다.
- 🧪 **168개 단위 테스트** — 실제 키보드/마우스·네트워크·외부 명령을 건드리지 않고 전부 임시 폴더에서 검증합니다.

### At a glance (English)

**human-ai-desk** is a zero-dependency Python 3.9+ toolkit for people who want a hard boundary between their own desk and an AI workspace on one machine.

- 🛑 **Emergency input-lock killswitch** — always time-boxed (default 60 s, hard ceiling 600 s, no infinite lock), **dry-run simulation by default**, with a Windows low-level keyboard hook (`WH_KEYBOARD_LL`) and a Linux `xinput` adapter as opt-in live backends. Four release paths: auto timer, recovery hotkey (Esc ×3 in 2 s), mouse (release-UI click / triple-click), Ctrl+C (SIGINT).
- 🧩 **Workspace separation manager** — generates `win-sandbox` (Windows Sandbox `.wsb`), `win-virtual-desktop` (Win+Ctrl PowerShell scripts), `rdp` (`.rdp` for a *separate* VM/PC) and `linux-xvfb` (headless Xvfb + optional localhost-only VNC) artifacts. `init-sandbox` writes them, `switch` updates the state and HUD, `list`/`status` report what is possible on this machine.
- 🖥️ **Switching HUD** — terminal banner and a self-contained HTML HUD that is colour-coded for **👤 HUMAN DESK** vs **🤖 AI WORKSPACE**.
- 🔍 **100% local, nothing auto-executed** — generated scripts are for you to review and run yourself; no network calls, no telemetry, no accounts.

---

## 🤔 왜 필요한가요?

AI에게 일을 맡기다 보면 "지금 내가 쓰는 화면/키보드가 나를 위한 것인지, AI 작업을 위한 것인지"가 섞입니다. 키 입력이 폭주하거나, AI가 마우스·키보드를 잡고 있는 동안 내 작업 창을 건드리면 곤란하죠. human-ai-desk는 이 두 가지를 분리합니다.

1. **즉시 멈추는 비상 브레이크** — 키보드/입력을 잠그되 **절대 영구 잠금이 되지 않도록** 자동 해제 타이머를 항상 켭니다.
2. **사람 데스크와 AI 데스크의 분리** — 하나의 모니터·하나의 세션에 커서 두 개를 억지로 만들지 않고, OS가 제공하는 **격리 데스크톱(Sandbox) · 별도 세션(RDP/VM) · 가상 디스플레이(Xvfb)** 로 나눕니다.

---

## 🛡️ 안전 설계 원칙 (킬스위치)

| 원칙 | 구현 |
|---|---|
| **무한 잠금 금지** | `timeout` 기본값 **60초**, 최대 **600초**. `None`·`0`·음수·`NaN`·`inf`는 `InvalidTimeoutError`로 거부됩니다. |
| **기본은 시뮬레이션** | 아무 옵션 없이 실행하면 `DryRunAdapter`로 동작 — 실제 OS 입력을 건드리지 않고 상태 전이·타이머·해제 경로만 검증합니다. |
| **live는 이중 옵트인** | 실제 차단은 `--live --i-understand-risk`(라이브러리: `dry_run=False, confirm_live=True`)를 **둘 다** 명시해야만 켜집니다. |
| **해제 경로 4가지** | ① 자동 해제 타이머(항상 동작) ② 복구 단축키 **Esc ×3 (2초 이내)** ③ 마우스 해제(**`--ui` 오버레이 버튼 클릭** 또는 시뮬레이션 왼쪽 3연타) ④ **Ctrl+C(SIGINT)** |
| **해제 실패를 성공으로 덮지 않음** | 어댑터 해제가 실패해 장치가 차단된 채 남으면 상태를 `release_failed`로 두고 `release()`는 `False`·CLI는 종료 코드 2를 반환하며 `last_adapter_error`와 감사 로그(`adapter_unblock_failed`, `release_failed`)에 기록합니다. `release()`를 다시 호출해 재시도할 수 있고, 실패 중에는 재무장(`arm`)을 거부합니다. Linux `xinput` 어댑터는 비활성화 도중 실패하면 이미 끈 장치를 즉시 되돌립니다. |
| **감사 로그** | `arm` / `release` / `arm_failed` / `adapter_unblock_failed` / `release_failed`가 모두 `~/.human-ai-desk/audit.jsonl`에 남습니다. |
| **프로세스와 함께 종료** | Windows 후크는 프로세스가 종료되면 OS가 자동 제거합니다. 컨텍스트 매니저(`with KillSwitch(...)`)와 CLI `finally`도 해제를 보장합니다. |

### 빠른 데모 (실제 입력 차단 없음)

```bash
python3 -m human_ai_desk killswitch --demo
```

- Esc 2회 → 아직 잠김 / Esc 3회째 → `reason=hotkey` 해제 / 재무장 후 마우스 3연타 → `reason=mouse_click` 해제 / 0.2초 타이머 → `reason=timeout` 해제를 순서대로 보여줍니다.

### 일반 실행 (기본 dry-run)

```bash
python3 -m human_ai_desk killswitch --timeout 60            # 60초짜리 시뮬레이션 잠금 (Ctrl+C로 즉시 해제)
python3 -m human_ai_desk killswitch --timeout 30 --ui       # Tkinter 해제 오버레이(클릭하여 해제) 표시
```

### 실제 차단 (live · 옵트인)

```bash
# Windows 10/11 — WH_KEYBOARD_LL 전역 키보드 후크
python3 -m human_ai_desk killswitch --live --adapter windows --i-understand-risk --timeout 60

# Linux (X11/XWayland) — xinput disable (xinput 패키지 필요: sudo apt install xinput)
python3 -m human_ai_desk killswitch --live --adapter linux-xinput --i-understand-risk --timeout 60
```

- `--live`만 쓰고 `--i-understand-risk`를 빠뜨리면 **거부**됩니다.
- `--adapter windows`는 Windows에서만, `--adapter linux-xinput`은 Linux에서만 동작하며 다른 OS에서는 `PlatformUnsupportedError`로 거부됩니다.
- `--adapter`를 생략하면(`auto`) 현재 OS에 맞는 live 어댑터를 고릅니다.

### live 어댑터 구조

| 어댑터 | 플랫폼 | 방식 | 비고 |
|---|---|---|---|
| `dry-run` (기본) | 전 OS | 시뮬레이션 | 실제 입력 차단 없음 |
| `mock` | 전 OS | 테스트용 인메모리 | 단위 테스트·데모 |
| `windows` | Windows 10/11 | `SetWindowsHookExW(WH_KEYBOARD_LL)` + 메시지 루프 | 후크가 Esc ×3을 감지하면 `release("hotkey")` 호출. 프로세스 종료 시 OS가 후크 자동 제거 |
| `linux-xinput` | Linux X11/XWayland | `xinput list` → 슬레이브 키보드 `disable`, 해제 시 `enable` | XTEST 가상 키보드는 제외. 부분 실패 시 롤백 |

> **정직한 검증 범위 안내** — 이 저장소의 단위 테스트는 Linux 컨테이너에서 실행되며, Windows/`xinput` live 어댑터의 **실제 입력 차단 동작은 실기에서 자동 검증되지 않았습니다.** 테스트가 검증하는 것은 ⓐ preflight·플랫폼 거부 ⓑ 옵트인 게이트 ⓒ `xinput` 명령 시퀀스(가짜 러너로 파싱·롤백·재시도까지) ⓓ 해제 경로·타이머·감사 로그 전부입니다. 실기에서 처음 켤 때는 `--timeout 15`처럼 짧게 시작해 해제(타이머·Ctrl+C)를 먼저 확인하세요.

### 🔧 복구 방법 (live 사용 중 문제가 생겼을 때)

- **Windows**: 프로세스를 종료(`Ctrl+Alt+Del` → 작업 관리자 → `python.exe`)하면 후크가 사라지고 입력이 바로 돌아옵니다. 후크 자체가 Esc ×3 복구 단축키를 감시합니다.
- **Linux `xinput`**: 프로세스가 강제 종료(`kill -9`)되면 키보드가 비활성 상태로 남을 수 있습니다. 다른 TTY(`Ctrl+Alt+F3`)나 SSH에서:
  ```bash
  xinput list --short          # 비활성화된 키보드 id 확인
  xinput enable <id>           # 다시 활성화
  ```
  로그아웃/재부팅으로도 복구됩니다. 정상 경로(타이머 만료·Ctrl+C)는 항상 `enable`까지 실행하며, 일부 장치의 `enable`이 실패하면 상태를 `released`로 바꾸지 않고 `release_failed`(CLI 종료 코드 2)로 남겨 수동 복구·재시도를 안내합니다.
- **dry-run**: 아무 것도 실제로 바뀌지 않으므로 복구가 필요 없습니다.

---

## 🧩 사람 작업창 ↔ AI 전용 작업공간 분리

```bash
python3 -m human_ai_desk list                       # 환경 추천 + 4개 모드 사용 가능/초기화 여부
python3 -m human_ai_desk init-sandbox               # 현재 환경 추천 모드로 파일 생성
python3 -m human_ai_desk switch ai                  # AI 작업공간으로 전환 + HUD 갱신
python3 -m human_ai_desk switch human               # 사람 작업창으로 복귀 + HUD 갱신
python3 -m human_ai_desk status                     # 환경·현재 모드/쪽·킬스위치 어댑터 상태
python3 -m human_ai_desk hud --html                 # 터미널 HUD + HTML HUD 재생성
```

### 4가지 분리 모드

| 모드 | 실제 격리 수준 | 플랫폼 | 생성 파일 |
|---|---|---|---|
| `win-sandbox` | **하드 격리** — 일회용 Windows Sandbox VM | Windows / WSL(생성) | `ai-sandbox.wsb`, `open-sandbox.cmd` |
| `win-virtual-desktop` | **소프트 분리** — 같은 세션의 Windows 가상 데스크톱 | Windows / WSL(생성) | `goto-ai.ps1`, `goto-human.ps1`, `new-desktop.ps1`, `close-desktop.ps1` (+`launch-ai-app.ps1`) |
| `rdp` | **강한 분리** — 별도 VM·다른 PC의 원격 세션 | 전 OS(생성) | `ai-desk.rdp`, `launch-rdp.cmd` |
| `linux-xvfb` | **격리된 가상 디스플레이** — 헤드리스 X 서버 `:99` | Linux | `run-ai-display.sh` (+`--vnc` 시 `view-vnc.sh`) |

### 모드별 예시

```bash
# 1) Windows Sandbox — 네트워크/클립보드/호스트 폴더는 기본 차단, 명시할 때만 허용
#    선택 옵션: --shared-folder "C:\shared\ai-exchange" --shared-write --network --clipboard --command "cmd.exe /c echo ready"
python3 -m human_ai_desk init-sandbox --mode win-sandbox --shared-folder "C:\shared\ai-exchange"
# → 공유 폴더는 기본 읽기 전용(--shared-write로 쓰기 허용). 생성된 open-sandbox.cmd (또는 ai-sandbox.wsb)를 Windows에서 직접 실행

# 2) Windows 가상 데스크톱 — 소프트 분리
python3 -m human_ai_desk init-sandbox --mode win-virtual-desktop --ai-command "code C:\ai"
# → PowerShell에서 goto-ai.ps1 / goto-human.ps1 실행 (Win+Ctrl+→/← 와 동일)

# 3) RDP 별도 세션 — 반드시 별도 VM/다른 PC 주소 (이 PC 루프백 RDP는 로컬 세션이 끊김)
python3 -m human_ai_desk init-sandbox --mode rdp --address 192.168.0.10:3389
# → ai-desk.rdp를 열거나 launch-rdp.cmd 실행. 자격 증명은 파일에 저장하지 않음

# 4) Linux Xvfb 가상 디스플레이 (+ localhost 전용 noVNC 보기)
python3 -m human_ai_desk init-sandbox --mode linux-xvfb --vnc --ai-command "code --disable-gpu"
# → bash ~/.human-ai-desk/generated/linux-xvfb/run-ai-display.sh
# → (보기) bash ~/.human-ai-desk/generated/linux-xvfb/view-vnc.sh  → http://127.0.0.1:6080/vnc.html
```

### ⚠️ 솔직한 OS 한계 (먼저 아셔야 할 것)

- **단일 모니터·단일 OS 세션에서 하드웨어 마우스 커서 2개를 완벽히 분리하는 것은 OS 보안 구조상 불가능합니다** (한 세션에 포인터는 하나). 그래서 이 도구는 "커서 2개"를 흉내 내지 않고 **격리 데스크톱 / 별도 세션 / 가상 디스플레이** 방식으로 분리합니다.
- **`win-virtual-desktop`은 소프트 분리**입니다 — 같은 세션이라 Alt+Tab·작업표시줄·Win+Ctrl+→/←로 오갈 수 있고, 키보드·마우스 포커스도 공유됩니다. "화면 묶음"에 가깝습니다.
- **Windows Sandbox**는 **Pro/Enterprise/Education + 가상화 활성화**가 필요하고, 세션이 끝나면 내부가 **매번 초기화**됩니다. 파일을 주고받으려면 `--shared-folder`(Windows 절대 경로)로 명시한 공유 폴더만 사용합니다. 기본은 **읽기 전용·네트워크 차단·클립보드 차단**입니다.
- **루프백 RDP 금지** — Windows 클라이언트는 같은 PC로의 동시 RDP 세션을 허용하지 않아 로컬 세션이 끊깁니다. `rdp` 모드는 **별도 VM 또는 다른 PC**를 위한 것입니다.
- **`linux-xvfb`**는 GPU 가속이 없는 소프트웨어 렌더링이고, 화면을 보려면 `x11vnc`·`websockify`·`noVNC`가 추가로 필요합니다(`view-vnc.sh`는 **localhost 전용**으로만 바인딩; 원격 접속은 SSH 터널 권장). Wayland 네이티브 세션에서는 Xvfb 화면이 바로 보이지 않을 수 있습니다.
- **macOS** 전용 격리 모드는 아직 없습니다 — `rdp`로 별도 VM/PC에 붙는 `.rdp` 파일만 생성할 수 있습니다.
- **생성된 스크립트는 자동 실행되지 않습니다.** `init-sandbox`/`switch`는 파일을 쓰고 명령을 안내할 뿐, `subprocess`/`os.system`/`Popen`을 호출하지 않습니다(테스트로 강제 확인).

---

## 🖥️ 전환 HUD

- **터미널 HUD**: `python3 -m human_ai_desk hud` (색상 자동, `--no-color` 지원)
- **HTML HUD**: `~/.human-ai-desk/generated/hud.html` — `init-sandbox`/`switch`/`hud --html` 때마다 다시 생성됩니다. 외부 자산 없는 단일 HTML 파일이라 브라우저 탭에 열어 두고 새로고침만 하면 됩니다. `side-human`(청록) / `side-ai`(보라)로 배경이 바뀌고 현재 모드·다음 전환 명령·생성 파일 목록을 보여줍니다. 모든 값은 HTML 이스케이프됩니다.

```
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  🤖 AI WORKSPACE · AI 전용 작업공간
  모드: linux-xvfb — Linux Xvfb 가상 디스플레이
  다음 전환: python3 -m human_ai_desk switch human
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

---

## 📜 명령어 레퍼런스

| 명령 | 설명 |
|---|---|
| `killswitch [--timeout SEC] [--adapter NAME] [--ui] [--demo]` | 비상 입력 잠금 (기본 dry-run, 자동 해제 기본 60초·최대 600초) |
| `killswitch --live --i-understand-risk [--adapter windows\|linux-xinput]` | 실제 입력 차단 (명시적 이중 옵트인) |
| `init-sandbox [--mode MODE] [옵션]` | 분리 스크립트 생성 (`--shared-folder`, `--shared-write`, `--network`, `--clipboard`, `--command`, `--address`, `--multimon`, `--display`, `--width`, `--height`, `--vnc`, `--ai-command`, `--json`) |
| `switch ai\|human [--mode MODE] [--json]` | 작업공간 전환 기록 + HUD 갱신 + 실행 안내 |
| `list [--json]` | 모드 목록 · 사용 가능 여부 · 초기화 여부 |
| `status [--json]` | 환경 · 현재 모드/쪽 · 킬스위치 어댑터 preflight |
| `hud [--no-color] [--html]` | 터미널 HUD 출력, `--html`로 HTML HUD 재생성 |
| `version` | 버전 출력 |

공통 옵션: `--home DIR` (기본 `$HUMAN_AI_DESK_HOME` 또는 `~/.human-ai-desk`).

### 종료 코드

- `0` 성공 · `2` 사용 오류/안전 거부(타임아웃 범위 위반, live 옵트인 누락, 플랫폼 미지원, 미초기화 모드, 손상된 state 등) · `130` Ctrl+C 중단

---

## 📁 저장 위치

```
~/.human-ai-desk/
├── state.json                 # 현재 모드(mode), 현재 쪽(side), 모드별 생성 파일, 최근 50개 이력
├── audit.jsonl                # 킬스위치 arm/release 및 작업공간 init/switch 감사 로그 (JSON Lines)
└── generated/
    ├── hud.html               # HTML HUD
    └── <mode>/                # 모드별 생성 파일 (.wsb/.cmd/.ps1/.rdp/.sh)
```

- `state.json`은 임시 파일 + `os.replace`로 원자적으로 기록됩니다.
- `state.json`이 손상되면 임의로 덮어쓰지 않고 `StateError`(CLI 종료 코드 2)로 알립니다 — 파일을 확인/삭제한 뒤 다시 실행하세요.

---

## 🔒 보안 · 프라이버시

- **네트워크 요청 없음 · 텔레메트리 없음 · 계정 없음 · API 키 없음.** 모든 데이터는 `~/.human-ai-desk/`에만 있습니다.
- **자동 실행 없음.** 생성된 `.wsb`/`.cmd`/`.ps1`/`.rdp`/`.sh`는 사용자가 내용을 검토하고 직접 실행합니다.
- **기본 차단(deny by default).** Windows Sandbox는 네트워크·클립보드·호스트 폴더가 모두 꺼진 상태로 생성됩니다. RDP 파일은 클립보드·프린터·드라이브·스마트카드 리디렉션이 꺼져 있고 비밀번호를 저장하지 않습니다. VNC 보기 스크립트는 `127.0.0.1`에만 바인딩됩니다.
- **인젝션 방어.** XML(`.wsb`)·HTML(HUD)·PowerShell·bash에 들어가는 사용자 입력은 각 형식에 맞게 이스케이프됩니다(단위 테스트 확인).
- **개인정보 없음.** 이 저장소에는 사용자 이름·이메일·전화번호·주소·계정이 들어 있지 않습니다.

---

## 🧪 기술 스택 · 테스트

- **언어**: Python 3.9+ (표준 라이브러리만 사용, 외부 의존성 0)
- **패키지 구조**
  ```
  human_ai_desk/
  ├── __init__.py          # 버전
  ├── __main__.py          # python3 -m human_ai_desk
  ├── killswitch.py        # 킬스위치 코어 · 매처 · 어댑터 (dry-run/mock/windows/linux-xinput)
  ├── release_ui.py        # Tkinter 해제 오버레이 (클릭하여 해제 + 카운트다운)
  ├── workspace_split.py   # 환경 감지 · 모드 추천 · 아티팩트 생성 · state · HUD
  ├── util.py              # 홈 경로 · 원자적 쓰기 · 감사 로그
  └── cli.py               # argparse CLI
  tests/test_human_ai_desk.py
  ```
- **테스트 실행**

  ```bash
  python3 -m unittest discover -s tests -v     # 168 tests, ~1s, 의존성 0
  ```

  테스트는 실제 키보드/마우스를 건드리지 않으며(가짜 러너·Mock 어댑터 사용), 외부 명령을 실행하지 않고(생성 단계에서 `subprocess.run`/`Popen`/`os.system`을 금지하는 테스트 포함), 네트워크를 쓰지 않습니다.

---

# English

**human-ai-desk** is a zero-dependency Python 3.9+ toolkit (standard library only) that combines two things:

1. **An emergency input-lock killswitch** that is *always* time-boxed — default **60 s**, hard ceiling **600 s**; `None`, `0`, negative, `NaN` and `inf` are rejected, so an infinite lock does not exist. The **default adapter is dry-run** (no OS input is touched). Live blocking is **double opt-in** (`--live --i-understand-risk` ⇔ `dry_run=False, confirm_live=True`) and comes with two backends: a Windows low-level keyboard hook (`WH_KEYBOARD_LL`) and a Linux `xinput disable` adapter. Four release paths exist: the auto-release timer, a recovery hotkey (**Esc ×3 within 2 s**), mouse release (release-UI button click with `--ui`, or a simulated triple left-click), and **SIGINT (Ctrl+C)**. Every arm/release is appended to `~/.human-ai-desk/audit.jsonl`.

2. **A human ↔ AI workspace separation manager** that **generates** (never executes) artifacts for four isolation modes:

   | Mode | Real isolation | Platform | Generated files |
   |---|---|---|---|
   | `win-sandbox` | hard — disposable Windows Sandbox VM | Windows (generate from WSL too) | `ai-sandbox.wsb`, `open-sandbox.cmd` |
   | `win-virtual-desktop` | soft — same-session virtual desktops | Windows (generate from WSL too) | `goto-ai.ps1`, `goto-human.ps1`, `new-desktop.ps1`, `close-desktop.ps1` (+`launch-ai-app.ps1`) |
   | `rdp` | strong — a separate VM/PC remote session | any (generation) | `ai-desk.rdp`, `launch-rdp.cmd` |
   | `linux-xvfb` | isolated headless X display `:99` | Linux | `run-ai-display.sh` (+`view-vnc.sh` with `--vnc`) |

   `init-sandbox` writes the files under `~/.human-ai-desk/generated/<mode>/` and updates `state.json`; `switch ai|human` records the active side, refreshes the terminal/HTML HUD and prints the exact command to run; `list`/`status` report what is available on this machine and why.

### Honest OS limitations

- **One monitor / one OS session has one mouse pointer.** Perfectly separating two hardware cursors in a single session is not something the OS security model allows. This tool therefore does *not* pretend to offer two cursors; it separates **desktops/sessions/displays** instead (Windows Sandbox, RDP to a separate VM/PC, Xvfb).
- **`win-virtual-desktop` is soft separation** — same session, Alt+Tab and Win+Ctrl+←/→ still move between desktops, and keyboard/mouse focus is shared.
- **Windows Sandbox** needs Pro/Enterprise/Education with virtualization enabled and resets on every run. Defaults are locked down: no network, no clipboard, no mapped folders; a mapped folder must be an absolute Windows path and is **read-only** unless `--shared-write` is given.
- **Loopback RDP to the same Windows machine is not supported** (the local session is disconnected). Use a separate VM or PC.
- **`linux-xvfb`** uses software rendering; viewing the display needs `x11vnc`/`websockify`/`noVNC`, and `view-vnc.sh` binds to **localhost only**.
- **macOS** has no dedicated isolation mode yet — only the `rdp` file generator.
- **Nothing is auto-executed.** The generator never invokes `subprocess`/`os.system`/`Popen` (verified by tests).

### Verify-before-trust note

The unit suite runs on Linux. The Windows hook and the real `xinput` effects of the live adapters are **not exercised against real devices in automated tests**. What *is* tested: platform preflight/refusal, the live opt-in gate, the `xinput` command sequence (parsing, partial-failure rollback, enable-retry) via a fake runner, all release paths, the auto timer, audit logging, XML/HTML/PowerShell/bash escaping, state handling, and the CLI. When enabling live mode on a real machine for the first time, start with a short `--timeout 15` and confirm release works.

### Quick start

```bash
git clone https://github.com/lasesed-hub/human-ai-desk.git
cd human-ai-desk

python3 -m human_ai_desk killswitch --demo        # dry-run demo: hotkey / mouse / timer release
python3 -m human_ai_desk list                     # 4 modes, availability, recommendation
python3 -m human_ai_desk init-sandbox             # generate for the recommended mode
python3 -m human_ai_desk switch ai                # switch to AI workspace side + HUD
python3 -m human_ai_desk status
python3 -m unittest discover -s tests -v          # 168 tests
```

### Tests

```bash
python3 -m unittest discover -s tests -v
```

168 tests, zero dependencies, ~1 second. No real keyboard/mouse access, no external commands executed, no network.

### License

[MIT](LICENSE) © human-ai-desk contributors

---

## ⚠️ 고지 / Disclaimer

- 이 도구는 OS의 입력 차단·가상 데스크톱·샌드박스·RDP·Xvfb 기능을 **사용자가 직접 실행하는 스크립트**로 조합하는 독립 오픈소스 프로젝트이며, 어떤 OS·보안 제품과도 제휴하지 않았습니다.
- live 킬스위치는 실제 입력을 차단하므로 **반드시 짧은 타임아웃과 해제 경로를 먼저 확인**하고 사용하세요. 복구 방법은 위 "🔧 복구 방법" 절에 정리되어 있습니다.
- Windows Sandbox·RDP·Windows 가상 데스크톱의 동작과 요구 사항은 Windows 버전·정책에 따라 달라질 수 있습니다. 사용 전 각 OS 공식 문서를 확인하세요.


---

## 🧰 More tools from @lasesed-hub

무의존성(MIT) AI 생산성 툴 시리즈입니다. 하나가 도움이 됐다면 다른 툴도 둘러보고 ⭐를 눌러 주세요 — 해외 사용자를 위해 모든 README는 영문 + 한국어입니다.

| Repo | What it does |
|---|---|
| [benefit-radar-kr](https://github.com/lasesed-hub/benefit-radar-kr) | Korean birthday perks, welfare programs & free contest deadlines in one PWA — [live demo](https://lasesed-hub.github.io/benefit-radar-kr/) |
| [multi-ai-hub](https://github.com/lasesed-hub/multi-ai-hub) | Quota, task log & prompt handoff hub for ChatGPT / Claude / Gemini / Ollama (CLI + local dashboard) |
| [handoff-at-14](https://github.com/lasesed-hub/handoff-at-14) | Writes a ready-to-paste `HANDOFF.md` when your AI budget hits 14% (Claude Code skill + CLI) |
| [ai-quota-queue](https://github.com/lasesed-hub/ai-quota-queue) | Auto-pause → sequential queue scheduler that stops parallel AI calls from burning quota |
| [thermal-governor-ai](https://github.com/lasesed-hub/thermal-governor-ai) | CPU/GPU thermal guardian: warn → throttle → pause → auto-resume (dry-run by default) |
| [ps-agent-runner](https://github.com/lasesed-hub/ps-agent-runner) | Guarded PowerShell batch runner for isolated environments (dry-run by default) |
| [human-ai-desk](https://github.com/lasesed-hub/human-ai-desk) **(this repo)** | Emergency input-lock killswitch + human desk ↔ AI workspace separation launcher & HUD |
| [hallu-guard-testbed](https://github.com/lasesed-hub/hallu-guard-testbed) | Hallucination taxonomy, zero-trust claim verifier, replay detection, rollback & freeze |
| [path-anchor-a](https://github.com/lasesed-hub/path-anchor-a) | Freezes project paths into `WORKSPACE_MAP.md` once so AI sessions stop hunting folders |

If one of these saves you time, a ⭐ on the repo helps others find it.
