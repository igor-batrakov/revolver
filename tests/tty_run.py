#!/usr/bin/env python3
"""Runs a command in a pseudo-terminal and answers its y/N question: python3 tty_run.py <answer> <command> [args…].
revo trust works only in a terminal; the tests reach it through this. Output (stdout and stderr together, as a
terminal shows them) goes to stdout; the exit code is the command's."""
import os
import pty
import select
import sys

answer, cmd = sys.argv[1], sys.argv[2:]
pid, fd = pty.fork()
if pid == 0:
    os.execvp(cmd[0], cmd)
out, sent = b"", False
while True:
    r, _, _ = select.select([fd], [], [], 20)
    if not r:
        break
    try:
        chunk = os.read(fd, 4096)
    except OSError:   # the child closed the terminal
        break
    if not chunk:
        break
    out += chunk
    if not sent and b"[y/N]" in out:
        os.write(fd, (answer + "\n").encode())
        sent = True
_, status = os.waitpid(pid, 0)
sys.stdout.write(out.decode("utf-8", "replace").replace("\r\n", "\n"))
sys.exit(os.waitstatus_to_exitcode(status))
