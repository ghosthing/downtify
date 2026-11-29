import asyncio
import hashlib
import json
import subprocess
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from downtify import api, m3u
from downtify.downloader import Downloader
from downtify.library_catalog import LibraryContext
from downtify.manual_playlists import create_manual_playlist
from downtify.playlist_catalog import PlaylistCatalog


def save(**body):
    async def receive():
        return {'type': 'http.request', 'body': json.dumps(body).encode()}

    return asyncio.run(
        api.save_discovery_track(
            Request({'type': 'http', 'headers': []}, receive)
        )
    )


def test_three_destinations_from_one_stream(tmp_path, monkeypatch):
    ctx = LibraryContext(download_dir=tmp_path / 'library')
    downloader = Downloader(ctx.download_dir)
    source = tmp_path / 'cache.m4a'
    subprocess.run(
        [
            'ffmpeg',
            '-loglevel',
            'error',
            '-f',
            'lavfi',
            '-i',
            'sine=duration=0.1',
            str(source),
        ],
        check=True,
    )
    digest = hashlib.sha256(source.read_bytes()).digest()
    original = ctx.download_dir / 'original.m4a'
    original.write_bytes(source.read_bytes())
    rows = [{'filename': original.name}]
    imported, _ = m3u.write_m3u(
        ctx.download_dir, 'Psytrance', rows, playlist_subdir='Psytrance'
    )
    create_manual_playlist(ctx, 'Second')
    cache = AsyncMock()
    cache.get.return_value = source
    monkeypatch.setattr(api.state, 'stream_cache', cache)
    monkeypatch.setattr(api.state, 'downloader', downloader)
    monkeypatch.setattr(api.state, 'settings', {})
    monkeypatch.setattr(api, 'library_context', lambda: ctx)
    monkeypatch.setattr(
        api, 'filter_paths_for_request', lambda paths, req: paths
    )
    monkeypatch.setattr(
        api,
        'require_playlist_visible',
        lambda name, req: {'mine': True, 'manual': name == 'Second'},
    )
    saved = save(
        name='Psytrance',
        video_id='abcdefghijk',
        title='After Dark',
        artist='Måå',
    )
    file = saved['file']
    assert file.startswith('Psytrance/')
    assert (ctx.download_dir / file).is_file()
    assert digest == hashlib.sha256(source.read_bytes()).digest()
    assert m3u.read_m3u_tracks(imported, ctx.download_dir) == [
        original.name,
        file,
    ]
    save(name='Psytrance', file=file)
    m3u.write_m3u(
        ctx.download_dir, 'Psytrance', rows, playlist_subdir='Psytrance'
    )
    assert m3u.read_m3u_tracks(imported, ctx.download_dir) == [
        original.name,
        file,
    ]
    save(name='Second', file=file)
    save(name='New mix', create=True, file=file)
    for name in ('Second', 'New mix'):
        path = m3u.find_m3u_for_name(ctx.download_dir, name)
        assert m3u.read_m3u_tracks(path, ctx.download_dir) == [file]
    cache.get.assert_awaited_once()
    monkeypatch.setattr(
        api, 'require_playlist_visible', lambda *args: {'mine': False}
    )
    with pytest.raises(HTTPException) as denied:
        save(name='Second', file=file)
    assert denied.value.status_code == 403


def test_keep_catalog_only_across_source_refresh(tmp_path):
    full = tmp_path / 'demo.mp3'
    full.write_bytes(b'demo')
    catalog = PlaylistCatalog(tmp_path / 'catalog.db')
    catalog.keep_discovery_file('Mix', full.name, full)
    catalog.keep_discovery_file('Mix', full.name, full)
    catalog.replace_playlist_tracks('Mix', [])
    assert [row['filename'] for row in catalog.list_tracks('Mix')] == [
        full.name
    ]
