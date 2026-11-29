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
from contextlib import ExitStack, closing, contextmanager, nullcontext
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
        self._active = {}
        self._leases = set()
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
                CREATE TABLE IF NOT EXISTS account_limits
                    (owner INTEGER PRIMARY KEY, tracks INTEGER, mib INTEGER, max_files INTEGER);
                CREATE TABLE IF NOT EXISTS copies
                    (seq INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL,
                     vid TEXT NOT NULL, filename TEXT NOT NULL, size INTEGER NOT NULL,
                     UNIQUE(owner,vid));
                CREATE INDEX IF NOT EXISTS copies_video ON copies(vid);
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
                db.execute('PRAGMA user_version=1')
            if db.execute('PRAGMA user_version').fetchone()[0] < 2:
                # Link legacy audio to each account that referenced it. Keep
                # the old links until the migration transaction has committed.
                for owner, vid, filename, size, _seq in db.execute(
                    'SELECT DISTINCT p.owner,a.vid,a.filename,a.size,a.seq FROM audio a '
                    'JOIN members m USING(vid) JOIN pools p USING(token) ORDER BY a.seq'
                ).fetchall():
                    source = directory / filename
                    if (
                        not source.is_file()
                        or source.stat().st_size != size
                        or not size
                    ):
                        continue
                    self._link(db, owner, vid, source)
                db.execute('DELETE FROM audio')
                db.execute('DELETE FROM saturated')
                db.execute('PRAGMA user_version=2')
        with self.db() as db:
            for path in directory.iterdir():
                if path.name.startswith('.reading-') or (
                    path.is_file() and len(path.stem) == 11
                ):
                    self._remove(path)
            for owner, vid, filename, size in db.execute(
                'SELECT owner,vid,filename,size FROM copies'
            ).fetchall():
                path = self._folder(owner) / filename
                if not path.is_file() or path.stat().st_size != size:
                    self._drop(db, owner, vid, filename)

    def _folder(self, owner):
        return self.directory / f'user-{int(owner)}'

    @staticmethod
    def _remove(path):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)

    def owns_path(self, path):
        return (
            path.parent.parent == self.directory
            and path.parent.name.startswith('user-')
        )

    def _link(self, db, owner, vid, source):
        folder = self._folder(owner)
        folder.mkdir(exist_ok=True)
        filename = vid + source.suffix
        target = folder / filename
        if target.exists() and not target.samefile(source):
            target.unlink()
        if not target.exists():
            os.link(source, target)
        db.execute(
            'INSERT OR IGNORE INTO copies(owner,vid,filename,size) VALUES(?,?,?,?)',
            (owner, vid, filename, target.stat().st_size),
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
        if not self.owns_path(path):
            yield path
            return
        with self._lock:
            tmp = tempfile.TemporaryDirectory(
                dir=self.directory, prefix='.reading-'
            )
            linked = Path(tmp.name) / path.name
            try:
                os.link(path, linked)
            except BaseException:
                tmp.cleanup()
                raise
            self._leases.add(linked.parent)
        try:
            yield linked
        finally:
            with self._lock:
                self._leases.discard(linked.parent)
                tmp.cleanup()

    def response(self, path, **kwargs):
        lease = ExitStack()
        try:
            return CachedFileResponse(
                lease.enter_context(self.lease(path)), lease, **kwargs
            )
        except BaseException:
            lease.close()
            raise

    def _drop(self, db, owner, vid, filename):
        (self._folder(owner) / filename).unlink(missing_ok=True)
        db.execute('DELETE FROM copies WHERE owner=? AND vid=?', (owner, vid))

    def _collect(self, db, owner):
        for vid, filename in db.execute(
            'SELECT vid,filename FROM copies c WHERE owner=? AND NOT EXISTS '
            '(SELECT 1 FROM members JOIN pools USING(token) WHERE owner=c.owner AND vid=c.vid)',
            (owner,),
        ).fetchall():
            self._drop(db, owner, vid, filename)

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
            self._collect(db, owner)
            token = uuid.uuid4().hex
            db.execute(
                'INSERT INTO pools VALUES (?,?,?,?,NULL)',
                (owner, name, fingerprint, token),
            )
            return token

    @staticmethod
    def _limits(db, owner):
        return db.execute(
            'SELECT coalesce(a.tracks,s.tracks),min(coalesce(a.mib,s.mib),s.mib),'
            'coalesce(a.max_files,0),s.mib FROM settings s LEFT JOIN account_limits a ON a.owner=?',
            (owner,),
        ).fetchone()

    def status(self, owner=None):
        with self.db() as db:
            tracks, mib, max_files, server_mib = self._limits(db, owner)
            if owner is None:
                count, used = db.execute(
                    'SELECT count(*),coalesce(sum(size),0) FROM '
                    '(SELECT vid,max(size) AS size FROM copies GROUP BY vid)'
                ).fetchone()
            else:
                count, used = db.execute(
                    'SELECT count(*),coalesce(sum(size),0) FROM copies WHERE owner=?',
                    (owner,),
                ).fetchone()
        return dict(
            tracks=tracks,
            mib=mib,
            max_files=max_files,
            server_mib=server_mib,
            files=count,
            bytes=used,
            running=len(self._active)
            if owner is None
            else tuple(self._active.values()).count(owner),
        )

    def _make_room(self, db, owner, protected=(), rotate=False):
        _, mib, cap, _ = self._limits(db, owner)
        limit = mib * MIB
        count, used = db.execute(
            'SELECT count(*),coalesce(sum(size),0) FROM copies WHERE owner=?',
            (owner,),
        ).fetchone()
        if used <= limit and (not cap or count <= cap) and not rotate:
            return True
        rows = db.execute(
            'SELECT vid,filename,size FROM copies WHERE owner=? ORDER BY seq',
            (owner,),
        )
        victims = []
        for vid, filename, size in rows:
            if used <= limit and (not cap or count <= cap) and not rotate:
                break
            if vid in protected:
                return False
            victims.append((vid, filename))
            count -= 1
            used -= size
            rotate = False
        for vid, filename in victims:
            self._drop(db, owner, vid, filename)
        return True

    def _resize(self, db, owner):
        tracks, mib, _, _ = self._limits(db, owner)
        for token, raw in db.execute(
            'SELECT token,songs FROM pools WHERE owner=? AND songs IS NOT NULL',
            (owner,),
        ).fetchall():
            self._members(db, token, json.loads(raw)[:tracks])
        if mib:
            self._collect(db, owner)
            self._make_room(db, owner)
        else:
            self._remove(self._folder(owner))
            db.execute('DELETE FROM copies WHERE owner=?', (owner,))
        db.execute(
            'DELETE FROM saturated WHERE token IN (SELECT token FROM pools WHERE owner=?)',
            (owner,),
        )

    def configure(self, tracks, mib):
        # Keep accepting the original admin API's default preload count.
        with self.db() as db:
            if tracks is not None and (
                type(tracks) is not int or not 1 <= tracks <= 50
            ):
                raise ValueError('Choose between 1 and 50 tracks')
            if type(mib) is not int or not 1 <= mib <= 2**31 - 1:
                raise ValueError('Enter a positive whole number of MiB')
            db.execute(
                'UPDATE settings SET tracks=coalesce(?,tracks),mib=?',
                (tracks, mib),
            )
            db.execute(
                'UPDATE account_limits SET mib=? WHERE mib>?', (mib, mib)
            )
            for (owner,) in db.execute(
                'SELECT owner FROM pools UNION SELECT owner FROM copies'
            ).fetchall():
                self._resize(db, owner)

    def configure_account(self, owner, tracks, mib, max_files):
        with self.db() as db:
            if type(tracks) is not int or not 1 <= tracks <= 50:
                raise ValueError('Choose between 1 and 50 tracks')
            if (
                type(mib) is not int
                or not 0 <= mib <= self._limits(db, owner)[3]
            ):
                raise ValueError('Choose a cache size within the server limit')
            if type(max_files) is not int or not 0 <= max_files <= 2**31 - 1:
                raise ValueError('Enter a nonnegative file limit')
            db.execute(
                'INSERT OR REPLACE INTO account_limits VALUES(?,?,?,?)',
                (owner, tracks, mib, max_files),
            )
            self._resize(db, owner)

    def clear(self, owner=None):
        with self.db() as db:
            # Retiring tokens prevents an in-flight pass from putting files back.
            if owner is not None:
                self._remove(self._folder(owner))
                db.execute('DELETE FROM pools WHERE owner=?', (owner,))
                db.execute('DELETE FROM copies WHERE owner=?', (owner,))
            else:
                metadata = {
                    'index.sqlite',
                    'index.sqlite-journal',
                    'index.sqlite-wal',
                    'index.sqlite-shm',
                }
                for path in self.directory.iterdir():
                    if path.name not in metadata and path not in self._leases:
                        self._remove(path)
                db.execute('DELETE FROM pools')
                db.execute('DELETE FROM copies')
                db.execute('DELETE FROM audio')
                db.commit()
                db.execute('VACUUM')

    def cached(self, vid, owner=None):
        with self.db() as db:
            for stored_owner, filename, size in db.execute(
                'SELECT owner,filename,size FROM copies WHERE vid=? AND (? IS NULL OR owner=?) ORDER BY seq',
                (vid, owner, owner),
            ).fetchall():
                path = self._folder(stored_owner) / filename
                if path.is_file() and size > 0 and path.stat().st_size == size:
                    return path
                self._drop(db, stored_owner, vid, filename)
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
                with self.db() as db:
                    db.execute(
                        'UPDATE pools SET songs=? WHERE token=?',
                        (json.dumps(songs), token),
                    )
            if resolve and songs:
                songs = await resolve(songs)
            with self.db() as db:
                if not db.execute(
                    'SELECT 1 FROM pools WHERE owner=? AND name=? AND token=?',
                    (owner, name, token),
                ).fetchone():
                    raise LookupError('Reopen the playlist to start a new mix')
                count, mib, _, _ = self._limits(db, owner)
                selected = songs[:count]
                self._members(db, token, selected)
            key = (token, visit)
            if mib and selected and key not in self._passes:
                self._passes[key] = None
                if len(self._passes) > 2048:
                    self._passes.popitem(last=False)
                if token in self._active:
                    return selected
                self._active[token] = owner
                try:
                    task = spawn(self._fill(owner, token, selected, fetch))
                except BaseException:
                    self._active.pop(token, None)
                    raise
                task.add_done_callback(lambda _: self._active.pop(token, None))
            return selected

    @staticmethod
    def _wanted(db, token, vid):
        return db.execute(
            'SELECT 1 FROM members WHERE token=? AND vid=?', (token, vid)
        ).fetchone()

    def _admit(self, owner, token, vid, path, protected, rotate):
        with self.db() as db:
            if not self._wanted(db, token, vid):
                return False
            if not 0 < path.stat().st_size <= self._limits(db, owner)[1] * MIB:
                return False
            # Pin the new file before rotating any existing account links.
            self._link(db, owner, vid, path)
            if not self._make_room(db, owner, protected | {vid}, rotate):
                self._drop(db, owner, vid, vid + path.suffix)
                return False
            return True

    def _inventory(self, db, owner):
        totals = db.execute(
            'SELECT max(seq),count(*),sum(size) FROM copies WHERE owner=?',
            (owner,),
        ).fetchone()
        return json.dumps(totals + self._limits(db, owner))

    def _at_capacity(self, owner, token):
        with self.db() as db:
            db.execute(
                'INSERT OR REPLACE INTO saturated SELECT token,? FROM pools WHERE token=?',
                (self._inventory(db, owner), token),
            )

    async def _fill(self, owner, token, songs, fetch):
        async with self._worker:
            with self.db() as db:
                prior = db.execute(
                    'SELECT inventory FROM saturated WHERE token=?', (token,)
                ).fetchone()
                if prior and prior[0] == self._inventory(db, owner):
                    return
            protected = set()
            rotating = False
            for song in songs:
                vid = song['song_id']
                with self.db() as db:
                    if not self._wanted(db, token, vid):
                        break
                before = self.status(owner)
                if not before['mib']:
                    break
                if self.cached(vid, owner):
                    continue
                path = self.cached(vid)
                if before['bytes'] >= before['mib'] * MIB or (
                    before['max_files']
                    and before['files'] >= before['max_files']
                ):
                    with self.db() as db:
                        oldest = db.execute(
                            'SELECT vid FROM copies WHERE owner=? ORDER BY seq LIMIT 1',
                            (owner,),
                        ).fetchone()
                    if oldest and oldest[0] in protected:
                        self._at_capacity(owner, token)
                        break
                try:
                    # Retry and eviction never enqueue another pass. An existing
                    # recording only needs a hard link in the listener's folder.
                    async with (
                        nullcontext(path) if path else fetch(song)
                    ) as source:
                        if source is None:
                            continue
                        status = self.status(owner)
                        rotating = (
                            rotating
                            or status['bytes'] + source.stat().st_size
                            > status['mib'] * MIB
                        )
                        if not self._admit(
                            owner, token, vid, source, protected, rotating
                        ):
                            self._at_capacity(owner, token)
                            break
                        protected.add(vid)
                except (ValueError, OSError, RuntimeError) as exc:
                    logger.debug('Discovery prefetch skipped {}: {}', vid, exc)
