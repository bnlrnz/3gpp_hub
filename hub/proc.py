"""Helpers for child process termination and exit-code reporting."""

from __future__ import annotations

import os
import signal
import subprocess


def kill_process_group(process: subprocess.Popen) -> None:
    """Kill a process started with ``start_new_session=True`` and its children."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        process.kill()


def signal_name(number: int) -> str:
    try:
        return signal.Signals(number).name
    except ValueError:
        return f"signal {number}"


def describe_exit(
    label: str,
    returncode: int,
    *,
    elapsed: float | None = None,
    timeout: int | None = None,
) -> str:
    """One-line description of a non-zero child exit code."""
    if returncode < 0:
        number = -returncode
        message = f"{label} was killed by {signal_name(number)} ({number})"
    else:
        message = f"{label} exited with {returncode}"
    if elapsed is not None:
        message += f" after {elapsed:.1f}s"
    if timeout is not None:
        message += f" (timeout: {timeout}s)"
    return message
