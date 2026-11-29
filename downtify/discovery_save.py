"""Keep the audio being previewed and publish a complete library file."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .downloader import embed_metadata
from .library_catalog import UPGRADE_STAGING_MARKER
from .stream import clean_video_id


def keep_audio(downloader, source: Path, song: dict, folder: str) -> str:
    vid = clean_video_id(song['song_id'])
    target_dir, prefix, basename = downloader._target_location(song, folder)
    root = Path(downloader.download_dir).resolve()
    if not target_dir.resolve().is_relative_to(root):
        raise ValueError('Invalid library destination')
    stem = basename.encode('utf-8')[:210].decode('utf-8', 'ignore')
    filename = f'{stem} [{vid}].m4a'
    target = target_dir / filename
    if target.is_symlink():
        raise ValueError('Invalid library destination')
    if not target.is_file():
        # Keep the cached file intact while the player is reading it.
        fd, raw = tempfile.mkstemp(
            dir=target_dir, prefix=UPGRADE_STAGING_MARKER, suffix='.m4a'
        )
        os.close(fd)
        staged = Path(raw)
        try:
            if source.suffix.lower() == '.m4a':
                shutil.copyfile(source, staged)
            else:
                subprocess.run(
                    [
                        'ffmpeg',
                        '-nostdin',
                        '-loglevel',
                        'error',
                        '-y',
                        '-i',
                        str(source),
                        '-map',
                        '0:a:0',
                        '-c:a',
                        'aac',
                        '-q:a',
                        '2',
                        str(staged),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=600,
                )
            embed_metadata(staged, song, download_cover=False)
            staged.chmod(source.stat().st_mode & 0o666)
            # Concurrent clicks may both prepare the audio. Only the first
            # complete copy is linked into the library.
            try:
                os.link(staged, target)
            except FileExistsError:
                pass
            else:
                downloader._downloaded(
                    song,
                    prefix + filename,
                    provider='youtube-music',
                    source_id=vid,
                )
        finally:
            staged.unlink(missing_ok=True)
    return prefix + filename
