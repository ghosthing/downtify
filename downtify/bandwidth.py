"""One live byte budget shared by all inbound media transfers in this server."""

import threading
import time
from collections import deque


class DownloadBandwidth:
    def __init__(self):
        self._changed = threading.Condition()
        self._queue = deque()
        self._rate = 0
        self._balance = 0.0
        self._last = time.monotonic()

    def _refill(self):
        now = time.monotonic()
        self._balance = min(
            self._rate / 10, self._balance + (now - self._last) * self._rate
        )
        self._last = now

    def configure(self, kib_per_second):
        with self._changed:
            self._refill()
            self._rate = kib_per_second * 1024
            self._balance = min(self._balance, self._rate / 10)
            self._changed.notify_all()

    def consume(self, size):
        if not size or not self._rate:
            return
        ticket = object()
        with self._changed:
            self._queue.append(ticket)
            try:
                while size > 0 and self._rate:
                    if self._queue[0] is not ticket:
                        self._changed.wait()
                        continue
                    self._refill()
                    amount = min(size, max(1, self._rate // 10), 32768)
                    if self._balance < amount:
                        self._changed.wait(
                            (amount - self._balance) / self._rate
                        )
                        continue
                    self._balance -= amount
                    size -= amount
                    self._queue.rotate(-1)
                    self._changed.notify_all()
            finally:
                self._queue.remove(ticket)
                self._changed.notify_all()

    def attach(self, ydl):
        # Keep the native Response, including its close/context-manager logic.
        # Wrapping reads also covers retries and fragments before postprocessing.
        original_open = getattr(ydl, 'urlopen', None)
        if original_open is None:
            return

        def open_metered(*args, **kwargs):
            response = original_open(*args, **kwargs)
            read = response.read

            def read_metered(amt=None):
                if not self._rate or amt == 0:
                    return read(amt)
                chunks = []
                remaining = amt if amt is not None and amt > 0 else None
                while remaining is None or remaining > 0:
                    chunk = read(
                        32768 if remaining is None else min(32768, remaining)
                    )
                    if not chunk:
                        break
                    self.consume(len(chunk))
                    chunks.append(chunk)
                    if remaining is not None:
                        remaining -= len(chunk)
                    if response.closed:
                        break
                return b''.join(chunks)

            response.read = read_metered
            return response

        ydl.urlopen = open_metered


downloads = DownloadBandwidth()
