import asyncio
import sqlite3
import subprocess
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mutagen.mp4 import MP4

from downtify import api
from downtify.discovery_cache import DiscoveryCache
from downtify.download_sources import DownloadSources
from downtify.library_catalog import LibraryContext
from downtify.stream import StreamCache


@pytest.mark.parametrize(('before', 'after'), [(30, 10), (17, 17)])
def test_migrate_count_once_and_preserve_disk_limit(tmp_path, before, after):
    with sqlite3.connect(tmp_path / 'index.sqlite') as db:
        db.execute(
            'CREATE TABLE settings(id INTEGER PRIMARY KEY, tracks INTEGER, mib INTEGER)'
        )
        db.execute('INSERT INTO settings VALUES (1, ?, 2222)', (before,))
    cache = DiscoveryCache(tmp_path)
    assert (cache.status()['tracks'], cache.status()['mib']) == (after, 2222)
    cache.configure(30, 2222)
    assert DiscoveryCache(tmp_path).status()['tracks'] == 30


def test_shared_playlist_independent_accounts_and_local_playback(
    tmp_path, monkeypatch
):
    cache = DiscoveryCache(tmp_path / 'cache')
    assert (cache.status()['tracks'], cache.status()['mib']) == (10, 1024)
    monkeypatch.setattr(api.state, 'mix_cache', cache)
    monkeypatch.setattr(api.state, 'stream_cache', None)
    monkeypatch.setattr(api.state, 'settings', {})
    files = ['seed.mp3']
    monkeypatch.setattr(
        api,
        'require_playlist_visible',
        lambda name, req: {'files': files.copy()},
    )
    hits = {}
    monkeypatch.setattr(
        api,
        '_lookup_detailed',
        lambda req, songs: {
            'matches': [
                {'input_index': i, 'row': hits[song['song_id']]}
                for i, song in enumerate(songs)
                if song['song_id'] in hits
            ]
        },
    )
    ids = {'A': 'aaaaaaaaaaa', 'B': 'bbbbbbbbbbb'}
    monkeypatch.setattr(
        api.providers,
        'youtube_similar_tracks',
        lambda artist, track, limit: {
            'tracks': [
                {'song_id': ids[artist], 'name': artist, 'artists': ['DJ']}
            ]
        },
    )
    app = FastAPI()

    @app.middleware('http')
    async def principal(request, call_next):
        request.state.principal = SimpleNamespace(
            user_id=int(request.headers['x-test-account'])
        )
        return await call_next(request)

    app.include_router(api.router)
    with TestClient(app) as client:

        def post(user, route, **kwargs):
            return client.post(
                '/api/library/playlists/discovery/' + route,
                headers={'x-test-account': str(user)},
                json={'name': 'Shared', 'track': 'Seed', **kwargs},
            )

        a, b = (post(user, 'open').json() for user in [1, 2])
        assert a['token'] != b['token']
        assert (
            post(1, 'mix', artist='A', **a).json()['tracks'][0]['song_id']
            == ids['A']
        )
        assert post(2, 'mix', artist='A', owner=1, **a).status_code == 409
        assert (
            post(2, 'mix', artist='B', **b).json()['tracks'][0]['song_id']
            == ids['B']
        )
        assert not cache.suggested_to(2, ids['A'])
        assert files == ['seed.mp3']
        hits[ids['A']] = {'file': 'Existing/recording.m4a', 'artist': 'DJ'}
        local = post(1, 'mix', artist='A', **a).json()['tracks'][0]
        assert (local['source'], local['file']) == (
            'library',
            'Existing/recording.m4a',
        )


def test_verified_server_audio_no_network_or_foreign_tags(
    tmp_path, monkeypatch
):
    vid = 'aaaaaaaaaaa'
    path = tmp_path / 'private recording.m4a'
    subprocess.run(
        [
            'ffmpeg',
            '-v',
            'error',
            '-f',
            'lavfi',
            '-i',
            'sine=duration=0.3',
            '-metadata',
            'title=Other user private label',
            str(path),
        ],
        check=True,
    )
    sources = DownloadSources(tmp_path / 'sources.sqlite')
    sources.record(path.name, path, vid, [])
    cache = DiscoveryCache(tmp_path / 'mix')
    monkeypatch.setattr(api.state, 'mix_cache', cache)
    monkeypatch.setattr(api.state, 'download_sources', sources)
    monkeypatch.setattr(
        api, 'library_context', lambda: LibraryContext(download_dir=tmp_path)
    )
    streams = StreamCache(tmp_path / 'streams')
    streams.library_recording = api.discovery_recording
    monkeypatch.setattr(
        streams, '_fetch', lambda *a: pytest.fail('unexpected network fetch')
    )
    calls = []

    async def run():
        @asynccontextmanager
        async def fetch(song):
            calls.append(song['song_id'])
            async with streams.discovery_source(
                vid, '', 0, 1024**2, owner=1
            ) as audio:
                yield audio

        async def radio():
            return [{'song_id': vid}]

        tasks = []

        def spawn(coro):
            tasks.append(asyncio.create_task(coro))
            return tasks[-1]

        for owner in (1, 2):
            assert api.discovery_recording(owner, vid) is None
            tok = cache.open(owner, 'shared', [])
            await cache.mix(owner, 'shared', tok, 'visit', radio, fetch, spawn)
            await asyncio.gather(*tasks)
        assert calls == [vid]
        streams.discovery_lookup = cache.cached
        result = await streams.get(vid, owner=2)
        assert result.name == vid + '.m4a'
        assert 'Other user private label' not in str(MP4(result).tags)
        assert 'Other user private label' in str(MP4(path).tags)

    asyncio.run(run())
