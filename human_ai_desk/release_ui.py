"""Optional Tkinter release overlay for the killswitch ("mouse click to unlock").

The overlay shows a live countdown and a large "click to release" button.
Clicking the button calls ``KillSwitch.ui_release()`` (reason ``ui_click``).
If Tk is not installed or no display is available (headless / SSH / server),
``run_release_ui`` returns a string starting with ``unavailable:`` so the CLI
can fall back to the console wait loop (Ctrl+C / timer / hotkey).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .killswitch import KillSwitch


def ui_text(remaining: float, timeout: float, dry_run: bool) -> str:
    """Text shown in the release overlay (pure function, unit-tested)."""
    mode = "DRY-RUN 시뮬레이션" if dry_run else "LIVE — 실제 입력 차단"
    remaining = max(0.0, float(remaining))
    return (
        f"입력 잠금 중 ({mode})\n"
        f"자동 해제까지 {remaining:.1f}초 / 최대 {timeout:g}초\n\n"
        "아래 버튼을 클릭하면 즉시 해제됩니다"
    )


def run_release_ui(ks: "KillSwitch") -> str:
    """Run the modal overlay until the killswitch is released.

    Returns ``"released"`` on normal completion, or ``"unavailable: ..."``
    when Tkinter / a display is not available.
    """
    try:
        import tkinter as tk
    except Exception as exc:  # pragma: no cover — depends on host Python build
        return f"unavailable: tkinter import failed ({exc})"

    try:
        root = tk.Tk()
    except Exception as exc:  # pragma: no cover — headless host
        return f"unavailable: no display ({exc})"

    # pragma: no cover — GUI code below is not exercised by unit tests
    root.title("human-ai-desk — input lock")
    root.attributes("-topmost", True)
    root.configure(bg="#1b1b1f")
    try:
        root.geometry("620x360+80+80")
    except Exception:
        pass

    text_var = tk.StringVar(value=ui_text(ks.remaining(), ks.timeout, ks.dry_run))
    label = tk.Label(
        root,
        textvariable=text_var,
        font=("Helvetica", 18, "bold"),
        fg="#f5f5f5",
        bg="#1b1b1f",
        justify="center",
        wraplength=560,
    )
    label.pack(expand=True, fill="both", padx=24, pady=(24, 8))

    def do_release() -> None:
        ks.ui_release()

    button = tk.Button(
        root,
        text="▶ 클릭하여 입력 잠금 해제 (release)",
        command=do_release,
        font=("Helvetica", 20, "bold"),
        bg="#c0392b",
        fg="white",
        activebackground="#e74c3c",
        activeforeground="white",
        padx=16,
        pady=14,
    )
    button.pack(padx=24, pady=(8, 24))

    def refresh() -> None:
        if ks.state.value != "armed":
            root.destroy()
            return
        text_var.set(ui_text(ks.remaining(), ks.timeout, ks.dry_run))
        root.after(100, refresh)

    refresh()
    try:
        root.mainloop()
    except KeyboardInterrupt:
        ks.ui_release()
        try:
            root.destroy()
        except Exception:
            pass
    return "released"
