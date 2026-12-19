"""Shared safeguards for the hermetic suite."""
import threading

# For synchronization only. Keep room for teardown within pytest's 120 s
# timeout. Poll intervals and deadlines under test have their own semantics.
HANG_TIMEOUT = 45


class ObservedLock:
    """Expose actual contention on a real lock, independent of thread startup."""

    def __init__(self, lock):
        self._lock = lock
        self.blocked = threading.Event()
        self.timeouts = []

    def acquire(self, blocking=True, timeout=-1):
        if not blocking:
            return self._lock.acquire(False, timeout)
        if self._lock.acquire(False):
            return True
        self.timeouts.append(timeout)
        self.blocked.set()
        return self._lock.acquire(True, timeout)

    def release(self):
        self._lock.release()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *args):
        self.release()


class ManualClock:
    """Measure a synchronous retry budget without charging scheduler delays."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        assert seconds >= 0
        self.now += seconds
        assert self.now <= HANG_TIMEOUT, "retry loop exceeded the test budget"
