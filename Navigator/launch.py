import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import win32api
import win32con
import win32event
import win32security
from win32com.shell import shell, shellcon

import background
from model import BASE, DATA, ROOT, game_pid
from tracker import CANCEL, LOG


def reset_log():
    """A schedule owns one log across all its child processes."""
    LOG.with_suffix(".previous.log").unlink(missing_ok=True)
    LOG.write_text("", encoding="utf8")


def last_message():
    """Bound reads even after many scheduled rounds."""
    try:
        with LOG.open("rb") as source:
            source.seek(max(0, source.seek(0, os.SEEK_END) - 8192))
            lines = source.read().decode("utf8", errors="replace").splitlines()
        return lines[-1] if lines else ""
    except OSError:
        return ""


def is_elevated(pid):
    process = win32api.OpenProcess(0x1000, False, pid)
    token = win32security.OpenProcessToken(process, win32con.TOKEN_QUERY)
    return bool(win32security.GetTokenInformation(token, win32security.TokenElevation))


def ensure_admin():
    """Source entry point. The packaged launcher normally elevated before Python."""
    if is_elevated(os.getpid()):
        return
    import pywintypes

    try:
        shell.ShellExecuteEx(
            lpVerb="runas",
            lpFile=str(Path(sys.executable).with_name("pythonw.exe")),
            lpParameters=subprocess.list2cmdline(["-B", str(BASE / "app.py"), *sys.argv[1:]]),
            lpDirectory=str(BASE),
            nShow=win32con.SW_SHOWNORMAL,
        )
    except pywintypes.error as exc:
        if exc.winerror != 1223:
            raise
        raise SystemExit(1223) from exc
    raise SystemExit(0)


def start(
    line,
    pet=None,
    *,
    sweep=None,
    drawing=None,
    origin=None,
    transfers=None,
    family=False,
    shared=None,
    combat_targets=None,
    capture_rules=None,
    itinerary=None,
    mixed=None,
    system=False,
    scheduled=False,
    next_sweep=False,
    task_started=None,
    test_path=False,
    boss_types=None,
    chest_route=None,
    egg_route=None,
    special_task=None,
    scan_maps=False,
    daily_scan=False,
    avoid_boss=False,
    include_boss=True,
    from_menu=False,
    idle_pause=False,
    idle_home=False,
    tricks=False,
    pause_only=False,
    resume_only=False,
    defense_test=False,
    counter_time=None,
    auto_break=True,
    break_time=None,
):
    pid = game_pid()
    from route_preview import reset_navigation

    reset_navigation()
    CANCEL.unlink(missing_ok=True)
    # Pausing, resuming and moving to another scheduled item all share a run.
    if task_started is None:
        reset_log()
    args = ["-I", str(BASE / "tracker.py"), str(int(line)) if line is not None else "0"]
    args.extend(["--lua-root", str(ROOT), "--user-data", str(DATA), "--game-pid", str(pid)])
    if background.enabled:
        args.append("--background")
    if avoid_boss:
        args.append("--avoid-boss")
    if not include_boss:
        args.append("--exclude-boss")
    if system:
        args.append("--system-path")
    if scheduled:
        args.append("--scheduled")
        if sweep and next_sweep:
            args.append("--next-sweep")
    if task_started is not None:
        args.extend(["--task-started", str(task_started)])
    if test_path:
        args.append("--test-path")
    if chest_route is not None:
        args.extend(["--chests", chest_route])
    if from_menu:
        args.append("--from-menu")
    if shared:
        args.extend(["--shared", json.dumps(shared, separators=(",", ":"))])
    if family:
        args.append("--family")
    if pet:
        args.extend(["--pet", str(int(pet))])
    if drawing is not None:
        args.extend(
            [
                "--drawing",
                json.dumps(drawing, separators=(",", ":")),
                "--origin",
                str(origin),
            ]
        )
    if transfers is not None:
        args.extend(["--transfers", json.dumps(transfers, separators=(",", ":"))])
    if sweep:
        args.extend(["--sweep", ",".join(str(int(i)) for i in sweep)])
    if tricks:
        args.append("--tricks")
    elif idle_pause:
        args.append("--idle-pause")
    elif idle_home:
        args.append("--idle-home")
    elif pause_only:
        args.append("--pause")
    elif resume_only:
        args.append("--resume")
    elif egg_route is not None:
        from eggs import validate
        token, types = egg_route
        args.extend(["--eggs", token, ",".join(validate(types))])
    elif boss_types is not None:
        from boss_sweep import validate
        args.extend(["--boss-sweep", ",".join(validate(boss_types))])
    elif scan_maps:
        args.append("--scan-maps")
        if daily_scan:
            args.append("--daily-scan")
    elif line is None and chest_route is None and special_task is None:
        args.append("--defense-test" if defense_test else "--test")
        if defense_test:
            if counter_time is not None:
                args.extend(["--counter-time", str(counter_time)])
            if not auto_break:
                args.append("--no-auto-break")
            if break_time is not None:
                args.extend(["--break-time", str(break_time)])
    # The full catalogue can exceed the Windows command-line limit.
    payload = None
    mix_file = None
    combat_file = None
    plan_file = None
    rules_file = None
    try:
        if scheduled and capture_rules:
            token = uuid4().hex
            rules_file = DATA / f"rules-{token}.json"
            rules_file.write_text(json.dumps(capture_rules), "utf8")
            args.extend(["--capture-rules", token])
        if itinerary:
            token = uuid4().hex
            plan_file = DATA / f"itinerary-{token}.json"
            plan_file.write_text(json.dumps(itinerary, allow_nan=False), "utf8")
            args.extend(["--itinerary", token])
        if combat_targets:
            token = uuid4().hex
            combat_file = DATA / f"combat-{token}.json"
            combat_file.write_text(json.dumps(combat_targets), "utf8")
            args.extend(["--combat-targets", token])
        if mixed:
            token = uuid4().hex
            mix_file = DATA / f"mixed-{token}.json"
            mix_file.write_text(json.dumps(mixed), "utf8")
            args.extend(["--mixed", token])
        if special_task is not None:
            token = uuid4().hex
            payload = DATA / f"capture-{token}.json"
            payload.write_text(json.dumps(special_task), "utf8")
            args.extend(["--special-task", token])
        result = shell.ShellExecuteEx(
            fMask=shellcon.SEE_MASK_NOCLOSEPROCESS,
            lpVerb="open",
            lpFile=str(Path(sys.executable).with_name("pythonw.exe")),
            lpParameters=subprocess.list2cmdline(args),
            lpDirectory=str(BASE),
            nShow=0,
        )
        return result["hProcess"]
    except Exception:
        if rules_file:
            rules_file.unlink(missing_ok=True)
        if plan_file:
            plan_file.unlink(missing_ok=True)
        if combat_file:
            combat_file.unlink(missing_ok=True)
        if mix_file:
            mix_file.unlink(missing_ok=True)
        if payload:
            payload.unlink(missing_ok=True)
        raise


def finished(handle):
    return win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_OBJECT_0
