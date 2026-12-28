"""Join the parent's Windows job before starting the ACP agent command."""

import ctypes
import msvcrt
import os
import shutil
import subprocess
import sys
import threading
from ctypes import wintypes

_READY = b"UNIFIED_AI_CLIENT_WINDOWS_JOB_READY\n"


def main() -> int:
    if len(sys.argv) < 3:
        return 1
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenJobObjectW.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.OpenJobObjectW(0x0001, False, sys.argv[1])
    if not job:
        return 1
    try:
        if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
            return 1
    finally:
        kernel.CloseHandle(job)

    msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    try:
        command = sys.argv[2:]
        resolved_command = shutil.which(command[0])
        if resolved_command and os.path.splitext(resolved_command)[1].casefold() in {".bat", ".cmd"}:
            child = subprocess.Popen(
                subprocess.list2cmdline([resolved_command, *command[1:]]),
                shell=True,
                stdin=sys.stdin.buffer,
                stdout=subprocess.PIPE,
                stderr=sys.stderr.buffer,
            )
        else:
            child = subprocess.Popen(
                command,
                stdin=sys.stdin.buffer,
                stdout=subprocess.PIPE,
                stderr=sys.stderr.buffer,
            )
    except OSError:
        return 1
    assert child.stdout is not None
    sys.stdout.buffer.write(_READY)
    sys.stdout.buffer.flush()

    def forward() -> None:
        try:
            while data := child.stdout.read1(65536):
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
        except (BrokenPipeError, OSError):
            pass

    forwarder = threading.Thread(target=forward, daemon=True)
    forwarder.start()
    try:
        result = child.wait()
    except KeyboardInterrupt:
        child.terminate()
        child.wait()
        return 130
    forwarder.join(timeout=1)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
