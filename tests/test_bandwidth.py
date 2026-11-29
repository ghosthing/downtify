import io
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from yt_dlp.networking.common import Response

from downtify.bandwidth import DownloadBandwidth


def test_concurrent_transfers_share_rate_and_preserve_reads():
    limiter = DownloadBandwidth()
    audio = b'a' * 65536

    def fetch():
        ydl = SimpleNamespace(
            urlopen=lambda: Response(
                io.BytesIO(audio), 'http://localhost/audio', {}
            )
        )
        limiter.attach(ydl)
        with ydl.urlopen() as response:
            assert response.read(40000) == audio[:40000]
            assert response.read() == audio[40000:]

    limiter.configure(128)
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(fetch) for _ in range(2)]
        for task in tasks:
            task.result(timeout=8)
    assert time.monotonic() - start >= 0.85


def test_disabling_low_limit_wakes_active_workers():
    limiter = DownloadBandwidth()
    limiter.configure(1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(limiter.consume, 2**20) for _ in range(2)]
        time.sleep(0.03)
        assert all(not task.done() for task in tasks)
        limiter.configure(0)
        for task in tasks:
            task.result(timeout=1)
