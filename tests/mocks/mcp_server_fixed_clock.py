"""Run the stubbed mcp_server.py so that it names every bill after one fixed second (TEST_NOW).

TEST_RIVALS: these files appear just before the server opens them.
TEST_DISK:   what goes wrong, as <step>-<how>. The steps are json-write, json-sync,
             picture-write and picture-sync; the server gets an error (fail) or dies (crash).
TEST_STUCK:  files that end so cannot be deleted.
"""

import builtins
import errno
import datetime
import os
import pathlib
import runpy
import sys

import mcp.server.stdio  # noqa: F401  (loaded first: pydantic needs the real class)

NOW = datetime.datetime.fromisoformat(os.environ["TEST_NOW"])


class FixedClock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


datetime.datetime = FixedClock

step, _, how = os.environ.get("TEST_DISK", "").rpartition("-")
stuck = os.environ.get("TEST_STUCK")
rivals = set(filter(None, os.environ.get("TEST_RIVALS", "").split(",")))
real_open, real_fsync, real_unlink = open, os.fsync, os.unlink


def open_after_rival(file, *args, **kwargs):
    name = os.path.basename(str(file))
    if name in rivals:
        rivals.remove(name)
        with real_open(file, "w") as f:
            f.write("rival")
    return real_open(file, *args, **kwargs)


def fsync(fd):
    # An empty file has nothing to flush. A picture is far larger than a JSON.
    size = os.fstat(fd).st_size
    if size and step == ("picture-sync" if size > 20000 else "json-sync"):
        if how == "crash":
            os._exit(1)
        raise OSError(errno.EIO, os.strerror(errno.EIO))
    real_fsync(fd)


def unlink(path, *args, **kwargs):
    if stuck and str(path).endswith(stuck):
        raise PermissionError("test, unlink")
    real_unlink(path, *args, **kwargs)


builtins.open, os.fsync, os.unlink = open_after_rival, fsync, unlink

if step in ("json-write", "picture-write"):
    import resource
    import signal
    # Python would write .pyc files too, and the limit is for every file.
    sys.dont_write_bytecode = True
    # Below a JSON, or far above a JSON and far below a picture. Python ignores
    # the signal by default.
    limit = 100 if step == "json-write" else 20000
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
    if how == "crash":
        signal.signal(signal.SIGXFSZ, signal.SIG_DFL)

runpy.run_path(
    str(pathlib.Path(__file__).with_name("mcp_server_mock_mempool.py")), run_name="__main__")
