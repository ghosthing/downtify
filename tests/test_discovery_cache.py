import asyncio
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from downtify import api
from downtify.auth import ADMIN, USER, rule_for
from downtify.discovery_cache import MIB, DiscoveryCache
from downtify.stream import StreamCache


def song(number):
    return {'song_id': f'{number:011}', 'name': str(number)}


class Radio:
    def __init__(self, root):
        self.root = root
        self.lookups = 0
        self.downloads = []
        self.tasks = []
        self.size = MIB
        self.fail = False

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.append(task)
        return task

    @asynccontextmanager
    async def fetch(self, track):
        self.downloads.append(track['song_id'])
        if self.fail:
            raise OSError('offline')
        path = self.root / (track['song_id'] + '.m4a')
        with path.open('wb') as f:
            f.truncate(self.size)
        try:
            yield path
        finally:
            path.unlink(missing_ok=True)

    async def run(self, cache, name, token, visit, numbers):
        async def lookup():
            self.lookups += 1
            return [song(i) for i in numbers]

        result = await cache.mix(
            1, name, token, visit, lookup, self.fetch, self.spawn
        )
        await asyncio.gather(*self.tasks)
        return result


def test_reload_sharing_restart_and_fifo(tmp_path):
    async def go():
        folder = tmp_path / 'cache'
        cache = DiscoveryCache(folder)
        cache.configure(3, 3)
        radio = Radio(tmp_path)
        a = cache.open(1, 'A', ['a', 'b'])
        await radio.run(cache, 'A', a, 'first', [1, 2])
        b = cache.open(1, 'B', ['b'])
        await radio.run(cache, 'B', b, 'first', [2, 3])
        assert radio.downloads == [song(i)['song_id'] for i in [1, 2, 3]]
        # Reopening in a different order and reopening after a process restart
        # reuse both recommendations and completed audio.
        cache = DiscoveryCache(folder)
        assert cache.open(1, 'A', ['b', 'a']) == a
        await radio.run(cache, 'A', a, 'second', [99])
        assert radio.lookups == 2
        assert len(radio.downloads) == 3
        oldest = cache.cached(song(1)['song_id'])
        with cache.lease(oldest) as playing:
            c = cache.open(1, 'C', ['c'])
            await radio.run(cache, 'C', c, 'first', [4, 5])
            assert playing.is_file()
        assert cache.cached(song(1)['song_id']) is None
        assert cache.cached(song(2)['song_id']) is None
        assert cache.cached(song(3)['song_id'])
        assert cache.status()['bytes'] == 3 * MIB
        assert cache.open(1, 'B', ['new']) != b
        assert cache.cached(song(3)['song_id']) is None
        assert cache.cached(song(4)['song_id'])
        assert cache.open(1, 'A', ['a', 'b', 'b']) != a

    asyncio.run(go())


def test_no_refill_loop_empty_one_failure_oversize(tmp_path):
    async def go():
        cache = DiscoveryCache(tmp_path / 'cache')
        cache.configure(50, 1)
        radio = Radio(tmp_path)
        for name, numbers, fail, size, attempts in [
            ('empty', [], False, 1, 0),
            ('one', [1, 1, 1], False, MIB, 1),
            ('fail', [2, 3], True, 1, 2),
            ('too large', [4, 5], False, 2 * MIB, 1),
            ('only one fits', [6, 7, 8, 9], False, MIB, 1),
        ]:
            tok = cache.open(1, name, [name])
            before = len(radio.downloads)
            radio.fail, radio.size = fail, size
            await radio.run(cache, name, tok, 'page', numbers)
            await radio.run(cache, name, tok, 'page', numbers)
            for _ in range(10):
                cache.status()
                await asyncio.sleep(0)
            assert len(radio.downloads) - before == attempts
            assert cache.status()['files'] <= 1
        # Even another visit or a service restart cannot churn the same slot.
        done = len(radio.downloads)
        cache = DiscoveryCache(tmp_path / 'cache')
        await radio.run(cache, name, tok, 'next visit', numbers)
        assert len(radio.downloads) == done
        cache.clear()
        assert cache.status()['bytes'] == 0
        with pytest.raises(LookupError):
            await radio.run(cache, name, tok, 'page', numbers)

    asyncio.run(go())


def test_flush_pending_cannot_refill_or_delete_library(tmp_path):
    async def go():
        cache = DiscoveryCache(tmp_path / 'cache')
        token = cache.open(1, 'A', ['a'])
        start, finish = asyncio.Event(), asyncio.Event()
        path = tmp_path / '00000000001.m4a'
        path.write_bytes(b'audio')

        async def radio():
            return [song(1), song(2)]

        @asynccontextmanager
        async def slow(track):
            assert track == song(1)
            start.set()
            await finish.wait()
            yield path

        tasks = []

        def spawn(coro):
            task = asyncio.create_task(coro)
            tasks.append(task)
            return task

        await cache.mix(1, 'A', token, 'open', radio, slow, spawn)
        await start.wait()
        cache.clear()
        finish.set()
        await asyncio.gather(*tasks)
        assert path.read_bytes() == b'audio'
        assert cache.status()['files'] == 0

    asyncio.run(go())


def test_player_joins_prefetch_and_uses_persisted_bytes(tmp_path):
    async def go():
        streams = StreamCache(tmp_path / 'stream')
        cache = DiscoveryCache(tmp_path / 'mix')
        streams.discovery_lookup = cache.cached
        vid = song(1)['song_id']
        called = []

        def fake(vid, cookies, folder, budget):
            called.append(vid)
            (folder / (vid + '.m4a')).write_bytes(b'audio')

        streams._fetch = fake
        token = cache.open(1, 'A', ['a'])

        async def lookup():
            return [song(1)]

        pending = []

        @asynccontextmanager
        async def stage(track):
            async with streams.discovery_source(vid, '', 0, MIB) as source:
                pending.append(
                    asyncio.create_task(streams.get(vid, max_seconds=0))
                )
                await asyncio.sleep(0)
                yield source

        radio = Radio(tmp_path)
        await cache.mix(1, 'A', token, 'visit', lookup, stage, radio.spawn)
        await asyncio.gather(*radio.tasks)
        assert (await pending[0]).read_bytes() == b'audio'
        assert called == [vid]
        assert not list((tmp_path / 'stream').iterdir())

    asyncio.run(go())


@pytest.mark.parametrize(
    ('tracks', 'mib'), [(0, 1), (51, 1), (1, 0), (1, -1), (True, 1), (1, 1.5)]
)
def test_invalid_manual_limits(tmp_path, tracks, mib):
    cache = DiscoveryCache(tmp_path / 'd')
    with pytest.raises(ValueError, match='Choose|Enter'):
        cache.configure(tracks, mib)


def test_rotation_removes_one_old_file_per_new_file_in_a_full_batch(tmp_path):
    async def go():
        cache = DiscoveryCache(tmp_path / 'cache')
        radio = Radio(tmp_path)
        cache.configure(5, 5)
        token = cache.open(1, 'Big', ['old'])
        await radio.run(cache, 'Big', token, 'visit', [1, 2, 3, 4, 5])
        radio.size = MIB // 10
        token = cache.open(1, 'Small', ['new'])
        await radio.run(cache, 'Small', token, 'visit', [6, 7, 8])
        assert all(cache.cached(song(i)['song_id']) is None for i in (1, 2, 3))
        assert all(cache.cached(song(i)['song_id']) for i in (4, 5, 6, 7, 8))
        assert cache.status()['bytes'] <= 5 * MIB

    asyncio.run(go())


def test_missing_or_zero_file_retried_only_on_an_explicit_new_visit(tmp_path):
    async def go():
        cache = DiscoveryCache(tmp_path / 'cache')
        cache.configure(1, 1)
        radio = Radio(tmp_path)
        tok = cache.open(1, 'A', ['a'])
        await radio.run(cache, 'A', tok, 'first', [1])
        cache.cached(song(1)['song_id']).write_bytes(b'')
        assert cache.cached(song(1)['song_id']) is None
        await radio.run(cache, 'A', tok, 'first', [1])
        assert len(radio.downloads) == 1
        await radio.run(cache, 'A', tok, 'reopened', [1])
        assert len(radio.downloads) == 2
        assert cache.status()['files'] == 1

    asyncio.run(go())


def test_api_opens_snapshot_and_validates_only_on_reopen(
    tmp_path, monkeypatch
):
    cache = DiscoveryCache(tmp_path / 'cache')
    tracks = ['a.mp3', 'b.mp3']

    def playlist(name, request):
        return {'name': name, 'files': tracks.copy()}

    monkeypatch.setattr(api, 'require_playlist_visible', playlist)
    monkeypatch.setattr(api.state, 'mix_cache', cache)
    monkeypatch.setattr(api.state, 'settings', {})
    monkeypatch.setattr(api.state, 'stream_cache', None)
    monkeypatch.setattr(
        api, '_lookup_detailed', lambda req, songs: {'matches': []}
    )
    served = []

    def radio(artist, title, *, limit):
        served.append((artist, title))
        return {'tracks': [song(i) for i in range(50)]}

    monkeypatch.setattr(api.providers, 'youtube_similar_tracks', radio)
    app = FastAPI()
    app.include_router(api.router)
    mix = '/api/library/playlists/discovery'
    settings = '/api/settings/discovery-cache'
    assert rule_for('PUT', settings) == ADMIN
    assert rule_for('POST', mix + '/open') == USER
    with TestClient(app) as client:
        assert client.put(settings, json={'mib': 500, 'tracks': 50}).is_success
        opened = client.post(mix + '/open', json={'name': 'A'}).json()
        payload = dict(name='A', track='seed', artist='artist', **opened)
        assert (
            len(client.post(mix + '/mix', json=payload).json()['tracks']) == 50
        )
        tracks.pop()
        assert client.post(mix + '/mix', json=payload).is_success
        assert len(served) == 1
        other = client.post(mix + '/open', json={'name': 'A'}).json()
        assert other['token'] != opened['token']
        assert client.post(mix + '/mix', json=payload).status_code == 409
        assert client.delete(settings).json()['bytes'] == 0
