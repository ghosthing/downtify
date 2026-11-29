import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from downtify import api
from downtify.auth import ADMIN, USER, rule_for
from downtify.discovery_cache import MIB, DiscoveryCache
from tests.test_discovery_cache import Radio, song


async def visit(cache, radio, owner, name, nums):
    token = cache.open(owner, name, [name])

    async def lookup():
        return [song(i) for i in nums]

    await cache.mix(
        owner, name, token, 'visit', lookup, radio.fetch, radio.spawn
    )
    await asyncio.gather(*radio.tasks)
    return token


def test_independent_bytes_file_limits_and_shared_audio(tmp_path):
    async def run():
        cache = DiscoveryCache(tmp_path / 'cache')
        cache.configure(None, 2)
        cache.configure_account(1, 10, 2, 1)
        radio = Radio(tmp_path)
        await visit(cache, radio, 1, 'first', [1])
        await visit(cache, radio, 2, 'other', [1, 2])
        vid = song(1)['song_id']
        assert cache.cached(vid, 1).samefile(cache.cached(vid, 2))
        assert len(radio.downloads) == 2
        await visit(cache, radio, 1, 'second', [3])
        assert cache.status(1)['files'] == 1
        assert cache.status(2)['files'] == 2
        assert cache.status()['bytes'] == 3 * MIB
        assert cache.cached(vid, 2).is_file()
        cache.configure(None, 1)
        assert cache.status(1)['mib'] == cache.status(2)['mib'] == 1
        assert cache.status(1)['bytes'] == cache.status(2)['bytes'] == MIB
        cache.configure_account(2, 5, 0, 1)
        await visit(cache, radio, 2, 'disabled', [4])
        assert cache.status(2)['files'] == 0
        assert len(radio.downloads) == 3
        restarted = DiscoveryCache(cache.directory)
        assert restarted.status(2)['mib'] == 0
        assert restarted.status(1)['files'] == 1

    asyncio.run(run())


def test_full_flush_with_empty_index_and_shared_open_files(tmp_path):
    async def run():
        cache = DiscoveryCache(tmp_path / 'cache')
        radio = Radio(tmp_path)
        vid = song(1)['song_id']
        await visit(cache, radio, 1, 'mine', [1])
        await visit(cache, radio, 2, 'other', [1])
        other = cache.cached(vid, 2)
        mine = cache.cached(vid, 1)
        library_song = tmp_path / 'library.m4a'
        library_song.write_bytes(b'keep')
        # Exercise real orphaned files and directories, including a symlink.
        orphan = mine.parent / 'unfinished'
        orphan.mkdir()
        (orphan / 'item.part').touch()
        (orphan / 'linked-song').symlink_to(library_song)
        with cache.db() as db:
            db.execute('DELETE FROM copies WHERE owner=1')
        assert cache.status(1)['files'] == 0
        cache.clear(1)
        assert not mine.parent.exists()
        assert other.is_file()
        assert library_song.read_bytes() == b'keep'
        with cache.lease(other) as playing:
            with cache.db() as db:
                db.execute('DELETE FROM copies')
            (cache.directory / 'legacy-orphan.audio').touch()
            assert cache.status()['files'] == 0
            cache.clear()
            assert playing.is_file()
            assert not other.parent.exists()
            assert not (cache.directory / 'legacy-orphan.audio').exists()
        assert {p.name for p in cache.directory.iterdir()} == {'index.sqlite'}
        assert library_song.read_bytes() == b'keep'

    asyncio.run(run())


def test_personal_purge_invalidates_pending_download(tmp_path):
    async def run():
        cache = DiscoveryCache(tmp_path / 'cache')
        radio = Radio(tmp_path)
        started, release = asyncio.Event(), asyncio.Event()
        token = cache.open(1, 'A', [])

        async def lookup():
            return [song(1)]

        @asynccontextmanager
        async def pause(track):
            started.set()
            await release.wait()
            async with radio.fetch(track) as path:
                yield path

        await cache.mix(1, 'A', token, 'visit', lookup, pause, radio.spawn)
        await started.wait()
        cache.clear(1)
        release.set()
        await asyncio.gather(*radio.tasks)
        assert cache.status(1)['files'] == 0
        assert not (cache.directory / 'user-1').exists()

    asyncio.run(run())


def test_v1_audio_migrates_shared_ownership_after_restart(tmp_path):
    cache = DiscoveryCache(tmp_path)
    vid = song(1)['song_id']
    source = tmp_path / (vid + '.m4a')
    source.write_bytes(b'audio')
    for owner in (1, 2):
        token = cache.open(owner, 'Shared', [])
        with cache.db() as db:
            db.execute('INSERT INTO members VALUES (?,?)', (token, vid))
    with cache.db() as db:
        db.execute(
            'INSERT INTO audio(vid,filename,size) VALUES(?,?,?)',
            (vid, source.name, 5),
        )
        db.execute('PRAGMA user_version=1')
    migrated = DiscoveryCache(tmp_path)
    assert not source.exists()
    assert migrated.cached(vid, 1).samefile(migrated.cached(vid, 2))
    assert DiscoveryCache(tmp_path).status()['bytes'] == 5
    migrated.clear(1)
    assert migrated.cached(vid, 2).read_bytes() == b'audio'


def test_personal_api_uses_signed_in_account_and_admin_ceiling(
    tmp_path, monkeypatch
):
    cache = DiscoveryCache(tmp_path / 'cache')
    monkeypatch.setattr(api.state, 'mix_cache', cache)
    app = FastAPI()

    @app.middleware('http')
    async def as_account(request, call_next):
        request.state.principal = SimpleNamespace(
            user_id=int(request.headers['account'])
        )
        return await call_next(request)

    app.include_router(api.router)
    mine = '/api/me/discovery-cache'
    server = '/api/settings/discovery-cache'
    for method in ('GET', 'PUT', 'DELETE'):
        assert rule_for(method, mine) == USER
        assert rule_for(method, server) == ADMIN
    with TestClient(app) as client:
        personal = dict(tracks=3, mib=40, max_files=4, owner=2)

        def put(row):
            return client.put(mine, headers={'account': '1'}, json=row)

        assert put(personal).is_success
        assert client.get(mine, headers={'account': '2'}).json()['mib'] == 1024
        for bad in (-1, 1025, True, 1.5):
            assert put(dict(personal, mib=bad)).status_code == 400
        assert client.put(
            server, headers={'account': '1'}, json={'mib': 12}
        ).is_success
        assert client.get(mine, headers={'account': '1'}).json()['mib'] == 12
        assert put(dict(personal, mib=0)).is_success
        assert (
            client.delete(mine + '?owner=2', headers={'account': '1'}).json()[
                'mib'
            ]
            == 0
        )
        cache.clear()
        assert cache.status(1)['tracks'] == 3
