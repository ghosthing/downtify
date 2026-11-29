"""Persistent playlist radio pools and a bounded FIFO of their audio files."""

import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import uuid
from collections import OrderedDict
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from weakref import WeakValueDictionary

from loguru import logger
from starlette.responses import FileResponse

from .stream import clean_video_id

MIB = 1024**2


class CachedFileResponse(FileResponse):
    def __init__(self, path, lease, **kwargs):
        self.lease = lease
        super().__init__(path, **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.lease.close()


class DiscoveryCache:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._radio = WeakValueDictionary()
        self._worker = asyncio.Semaphore(1)
        self._passes = OrderedDict()
        self._active = set()
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings
                    (id INTEGER PRIMARY KEY, tracks INTEGER, mib INTEGER);
                INSERT OR IGNORE INTO settings VALUES (1,10,1024);
                CREATE TABLE IF NOT EXISTS pools
                    (owner INTEGER, name TEXT, fingerprint TEXT, token TEXT UNIQUE,
                     songs TEXT, PRIMARY KEY(owner,name));
                CREATE TABLE IF NOT EXISTS saturated
                    (token TEXT PRIMARY KEY REFERENCES pools(token) ON DELETE CASCADE, inventory TEXT);
                CREATE TABLE IF NOT EXISTS audio
                    (seq INTEGER PRIMARY KEY AUTOINCREMENT, vid TEXT UNIQUE,
                     filename TEXT, size INTEGER);
                CREATE TABLE IF NOT EXISTS members
                    (token TEXT REFERENCES pools(token) ON DELETE CASCADE,
                     vid TEXT, PRIMARY KEY(token,vid));
                CREATE INDEX IF NOT EXISTS members_video ON members(vid);
            """)
            if db.execute('PRAGMA user_version').fetchone()[0] == 0:
                if (
                    db.execute('SELECT tracks FROM settings').fetchone()[0]
                    == 30
                ):
                    db.execute('UPDATE settings SET tracks=10')
                    for token, raw in db.execute(
                        'SELECT token,songs FROM pools WHERE songs IS NOT NULL'
                    ).fetchall():
                        self._members(db, token, json.loads(raw)[:10])
                    self._collect(db)
                db.execute('PRAGMA user_version=1')
            known = dict(db.execute('SELECT filename,size FROM audio'))
            for path in directory.iterdir():
                if path.name.startswith('.reading-') and path.is_dir():
                    shutil.rmtree(path)
                elif (
                    path.name not in known
                    and path.is_file()
                    and len(path.stem) == 11
                ):
                    path.unlink()
            for filename, size in known.items():
                path = directory / filename
                if (
                    not path.is_file()
                    or size <= 0
                    or path.stat().st_size != size
                ):
                    path.unlink(missing_ok=True)
                    db.execute(
                        'DELETE FROM audio WHERE filename=?', (filename,)
                    )

    @contextmanager
    def db(self):
        with (
            self._lock,
            closing(sqlite3.connect(self.directory / 'index.sqlite')) as db,
        ):
            db.execute('PRAGMA foreign_keys=ON')
            with db:
                yield db

    @contextmanager
    def lease(self, path):
        if path.parent != self.directory:
            yield path
            return
        with tempfile.TemporaryDirectory(
            dir=self.directory, prefix='.reading-'
        ) as tmp:
            linked = Path(tmp) / path.name
            os.link(path, linked)
            yield linked

    def response(self, path, **kwargs):
        lease = ExitStack()
        try:
            return CachedFileResponse(
                lease.enter_context(self.lease(path)), lease, **kwargs
            )
        except BaseException:
            lease.close()
            raise

    def _drop(self, db, vid, filename):
        path = self.directory / filename
        path.unlink(missing_ok=True)
        db.execute('DELETE FROM audio WHERE vid=?', (vid,))

    def _collect(self, db):
        unused = db.execute(
            'SELECT vid,filename FROM audio WHERE NOT EXISTS '
            '(SELECT 1 FROM members WHERE members.vid=audio.vid)'
        ).fetchall()
        for vid, filename in unused:
            self._drop(db, vid, filename)

    def open(self, owner, name, files):
        # Sorting retains multiplicity but ignores shuffle, display sort and tags.
        fingerprint = hashlib.sha256(
            json.dumps(sorted(files), ensure_ascii=False).encode()
        ).hexdigest()
        with self.db() as db:
            row = db.execute(
                'SELECT token,fingerprint FROM pools WHERE owner=? AND name=?',
                (owner, name),
            ).fetchone()
            if row and row[1] == fingerprint:
                return row[0]
            db.execute(
                'DELETE FROM pools WHERE owner=? AND name=?', (owner, name)
            )
            self._collect(db)
            token = uuid.uuid4().hex
            db.execute(
                'INSERT INTO pools VALUES (?,?,?,?,NULL)',
                (owner, name, fingerprint, token),
            )
            return token

    def status(self):
        with self.db() as db:
            tracks, mib = db.execute(
                'SELECT tracks,mib FROM settings'
            ).fetchone()
            count, used = db.execute(
                'SELECT count(*),coalesce(sum(size),0) FROM audio'
            ).fetchone()
        return dict(
            tracks=tracks,
            mib=mib,
            files=count,
            bytes=used,
            running=len(self._active),
        )

    def _make_room(self, db, incoming, limit, protected=(), rotate_one=False):
        used = db.execute(
            'SELECT coalesce(sum(size),0) FROM audio'
        ).fetchone()[0]
        if used + incoming <= limit and not rotate_one:
            return True
        victims = []
        for vid, filename, size in db.execute(
            'SELECT vid,filename,size FROM audio ORDER BY seq'
        ):
            if vid in protected:
                # A pass never rotates out an item it just admitted.
                break
            victims.append((vid, filename))
            used -= size
            if used + incoming <= limit:
                break
        if used + incoming > limit:
            return False
        for victim in victims:
            self._drop(db, *victim)
        return True

    def configure(self, tracks, mib):
        if type(tracks) is not int or not 1 <= tracks <= 50:
            raise ValueError('Choose between 1 and 50 tracks')
        if type(mib) is not int or not 1 <= mib <= 2**31 - 1:
            raise ValueError('Enter a positive whole number of MiB')
        with self.db() as db:
            db.execute('UPDATE settings SET tracks=?,mib=?', (tracks, mib))
            self._make_room(db, 0, mib * MIB)
            for token, raw in db.execute(
                'SELECT token,songs FROM pools WHERE songs IS NOT NULL'
            ).fetchall():
                self._members(db, token, json.loads(raw)[:tracks])
            self._collect(db)

    def clear(self):
        with self.db() as db:
            # In-flight passes cannot commit with a retired token.
            db.execute('DELETE FROM pools')
            self._collect(db)

    def cached(self, vid):
        with self.db() as db:
            row = db.execute(
                'SELECT filename,size FROM audio WHERE vid=?', (vid,)
            ).fetchone()
            if row:
                path = self.directory / row[0]
                if (
                    path.is_file()
                    and row[1] > 0
                    and path.stat().st_size == row[1]
                ):
                    return path
                self._drop(db, vid, row[0])
        return None

    @staticmethod
    def _members(db, token, songs):
        db.execute('DELETE FROM members WHERE token=?', (token,))
        db.executemany(
            'INSERT OR IGNORE INTO members VALUES (?,?)',
            [(token, song['song_id']) for song in songs],
        )

    def _read(self, owner, name, token):
        with self.db() as db:
            row = db.execute(
                'SELECT songs FROM pools WHERE owner=? AND name=? AND token=?',
                (owner, name, token),
            ).fetchone()
            if row is None:
                raise LookupError('Reopen the playlist to start a new mix')
            return None if row[0] is None else json.loads(row[0])

    def suggested_to(self, owner, vid):
        with self.db() as db:
            return bool(
                db.execute(
                    'SELECT 1 FROM members JOIN pools USING(token) '
                    'WHERE owner=? AND vid=? LIMIT 1',
                    (owner, vid),
                ).fetchone()
            )

    async def mix(
        self, owner, name, token, visit, lookup, fetch, spawn, resolve=None
    ):
        lock = self._radio.setdefault(token, asyncio.Lock())
        async with lock:
            songs = self._read(owner, name, token)
            if songs is None:
                songs = []
                seen = set()
                for song in await lookup():
                    if not isinstance(song, dict):
                        continue
                    try:
                        vid = clean_video_id(song.get('song_id'))
                    except ValueError:
                        continue
                    if vid not in seen:
                        songs.append(song)
                        seen.add(vid)
                    if len(songs) == 50:
                        break
                self._read(owner, name, token)
                with self.db() as db:
                    db.execute(
                        'UPDATE pools SET songs=? WHERE token=?',
                        (json.dumps(songs), token),
                    )
            if resolve and songs:
                songs = await resolve(songs)
                self._read(owner, name, token)
            with self.db() as db:
                count = db.execute('SELECT tracks FROM settings').fetchone()[0]
                selected = songs[:count]
                self._members(db, token, selected)
            key = (token, visit)
            if selected and key not in self._passes:
                self._passes[key] = None
                if len(self._passes) > 2048:
                    self._passes.popitem(last=False)
                if token in self._active:
                    return selected
                self._active.add(token)
                try:
                    task = spawn(self._fill(token, selected, fetch))
                except BaseException:
                    self._active.discard(token)
                    raise
                task.add_done_callback(lambda _: self._active.discard(token))
            return selected

    @staticmethod
    def _wanted(db, token, vid):
        return db.execute(
            'SELECT 1 FROM members WHERE token=? AND vid=?', (token, vid)
        ).fetchone()

    def _admit(self, token, vid, path, protected, rotate):
        with self.db() as db:
            if not self._wanted(db, token, vid):
                return False
            row = db.execute(
                'SELECT filename FROM audio WHERE vid=?', (vid,)
            ).fetchone()
            if row and (self.directory / row[0]).is_file():
                return True
            if row:
                db.execute('DELETE FROM audio WHERE vid=?', (vid,))
            limit = db.execute('SELECT mib FROM settings').fetchone()[0] * MIB
            size = path.stat().st_size
            if size <= 0 or size > limit:
                return False
            # Pin before eviction, so an expired/missing download can't cost
            # the user any good tracks. The two caches are on the same volume.
            target = self.directory / path.name
            os.link(path, target)
            try:
                if not self._make_room(db, size, limit, protected, rotate):
                    target.unlink()
                    return False
                db.execute(
                    'INSERT INTO audio(vid,filename,size) VALUES (?,?,?)',
                    (vid, target.name, size),
                )
            except BaseException:
                target.unlink(missing_ok=True)
                raise
            return True

    @staticmethod
    def _inventory(db):
        # Reopening a pool that exhausted a one-slot cache must not alternate
        # the same two files on every visit or after a process restart.
        totals = db.execute(
            'SELECT max(seq), count(*), sum(size) FROM audio'
        ).fetchone()
        limits = db.execute('SELECT tracks,mib FROM settings').fetchone()
        return json.dumps(totals + limits)

    def _at_capacity(self, token):
        with self.db() as db:
            db.execute(
                'INSERT OR REPLACE INTO saturated SELECT token,? FROM pools WHERE token=?',
                (self._inventory(db), token),
            )

    async def _fill(self, token, songs, fetch):
        # One finite snapshot. Status reads, failures, eviction and low occupancy
        # never schedule another pass. At most one attempt per distinct video.
        async with self._worker:
            with self.db() as db:
                prior = db.execute(
                    'SELECT inventory FROM saturated WHERE token=?', (token,)
                ).fetchone()
                if prior and prior[0] == self._inventory(db):
                    return
            protected = set()
            rotating = False
            for song in songs:
                vid = song['song_id']
                with self.db() as db:
                    if not self._wanted(db, token, vid):
                        break
                if self.cached(vid):
                    continue
                before = self.status()
                if before['bytes'] >= before['mib'] * MIB:
                    with self.db() as db:
                        oldest = db.execute(
                            'SELECT vid FROM audio ORDER BY seq LIMIT 1'
                        ).fetchone()
                    if not oldest or oldest[0] in protected:
                        self._at_capacity(token)
                        break
                try:
                    async with fetch(song) as path:
                        if path is None:
                            continue
                        status = self.status()
                        rotating = (
                            rotating
                            or status['bytes'] + path.stat().st_size
                            > status['mib'] * MIB
                        )
                        if not self._admit(
                            token, vid, path, protected, rotating
                        ):
                            self._at_capacity(token)
                            break
                        protected.add(vid)
                except (ValueError, OSError, RuntimeError) as exc:
                    logger.debug('Discovery prefetch skipped {}: {}', vid, exc)
