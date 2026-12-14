"""Small cross-platform exclusive process lock for background refresh jobs."""
import os
import time
from contextlib import contextmanager


@contextmanager
def process_lock(path, stale_after=7200):
    """Yield False when another live job owns the lock; never wait."""
    fd = None
    try:
        for _ in range(2):
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.write(fd, f"{os.getpid()} {time.time()}\n".encode("ascii"))
                os.fsync(fd)
                break
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(path) <= stale_after:
                        yield False
                        return
                    os.unlink(path)
                except FileNotFoundError:
                    continue
        if fd is None:
            yield False
            return
        yield True
    finally:
        if fd is not None:
            os.close(fd)
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
