import functools
import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

_SHARE_LINKS_COLUMNS = """
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'track',
    track_id INTEGER UNIQUE REFERENCES tracks(id) ON DELETE CASCADE,
    session_id INTEGER UNIQUE REFERENCES sessions(id) ON DELETE CASCADE,
    setlist_id INTEGER UNIQUE REFERENCES setlists(id) ON DELETE CASCADE,
    song_id INTEGER REFERENCES songs(id) ON DELETE CASCADE,
    group_id INTEGER REFERENCES groups(id) ON DELETE CASCADE,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at TEXT,
    UNIQUE(song_id, group_id)"""

SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'editor',
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS user_groups (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, group_id)
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    name TEXT NOT NULL DEFAULT '',
    date TEXT,
    source_file TEXT NOT NULL,
    duration_sec REAL,
    notes TEXT DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    split_state TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS songs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    artist TEXT NOT NULL DEFAULT '',
    sheet TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    score_path TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(group_id, name)
);

-- Which bands play which song. Songs are a shared catalog; songs.group_id is
-- the song's "home" band and is always also present here.
CREATE TABLE IF NOT EXISTS group_songs (
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    song_id INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (group_id, song_id)
);

CREATE INDEX IF NOT EXISTS idx_group_songs_song ON group_songs(song_id);

-- Reference videos for a song (how-to lessons, backing tracks). Shared by all
-- bands that play the song.
CREATE TABLE IF NOT EXISTS song_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    song_id INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'lesson' CHECK(kind IN ('lesson', 'backing_track', 'other')),
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_song_links_song ON song_links(song_id);

-- Videos someone marked as bad. Flagging moves the row here from song_links (so
-- it disappears from the song at once); the library-curation routine looks for a
-- replacement and sets resolved_at. Rows are kept so the same video (video_key:
-- the YouTube id, or the URL) is never added to that song again by the routine.
CREATE TABLE IF NOT EXISTS video_flags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    song_id INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    video_key TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT 'other',
    flagged_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_video_flags_song ON video_flags(song_id);

-- Tabs someone marked as bad. `tab` / `source` are the tab as it was then.
-- `removed` = 1: the tab was taken off the song at once (wrong song, inaccurate…)
-- and the library-curation routine looks for another version; 0 (messy): it
-- stays until the routine has cleaned it. Rows are kept so the routine can't
-- put the same version (by `source`) back on that song.
CREATE TABLE IF NOT EXISTS tab_flags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    song_id INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    tab TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT 'other',
    removed INTEGER NOT NULL DEFAULT 1,
    flagged_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_tab_flags_song ON tab_flags(song_id);

-- Kinds of video the library-curation routine looked for and couldn't get for a
-- song, so it doesn't search again every night. 'not_found' counts for
-- VIDEO_MISS_DAYS; 'not_applicable' (e.g. a backing track for a solo piano
-- piece) for good. Adding a video of that kind to the song removes the row.
CREATE TABLE IF NOT EXISTS video_misses (
    song_id INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT 'not_found',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (song_id, kind)
);

-- Per-user song activity, for "recently opened / performed" sorting.
CREATE TABLE IF NOT EXISTS song_activity (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    song_id INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    last_opened_at TEXT,
    last_performed_at TEXT,
    PRIMARY KEY (user_id, song_id)
);

-- Google Drive folders shared with the app's service account, for importing recordings.
-- group_id is the band imports default to (NULL = choose per file).
CREATE TABLE IF NOT EXISTS drive_folders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- One row per Drive file that was imported, skipped, or found to duplicate a recording.
CREATE TABLE IF NOT EXISTS drive_imports (
    drive_file_id TEXT PRIMARY KEY,
    file_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,  -- imported | skipped | duplicate
    session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Log of the scheduled library-curation routine (new songs, videos, histories).
-- items is a JSON list of {song_id, song_name, action}.
CREATE TABLE IF NOT EXISTS curation_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    summary TEXT NOT NULL DEFAULT '',
    items TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    song_id INTEGER REFERENCES songs(id) ON DELETE SET NULL,
    track_number INTEGER NOT NULL,
    start_sec REAL NOT NULL,
    end_sec REAL NOT NULL,
    duration_sec REAL NOT NULL,
    audio_path TEXT NOT NULL,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL DEFAULT 'upload',
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending',
    progress TEXT NOT NULL DEFAULT '',
    session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    error TEXT,
    detail TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS setlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    date TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(group_id, name)
);

CREATE TABLE IF NOT EXISTS setlist_songs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    setlist_id INTEGER NOT NULL REFERENCES setlists(id) ON DELETE CASCADE,
    song_id INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    UNIQUE(setlist_id, position)
);

CREATE TABLE IF NOT EXISTS activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_activity_log_user ON activity_log(user_id);
CREATE INDEX IF NOT EXISTS idx_activity_log_event ON activity_log(event_type);
CREATE INDEX IF NOT EXISTS idx_activity_log_created ON activity_log(created_at);

-- Public links to one track, recording, setlist or song. Exactly one target column
-- is set (per `kind`). group_id is the band the link belongs to (for a song, the
-- band of whoever shared it). expires_at is UTC; NULL means it never expires.
CREATE TABLE IF NOT EXISTS share_links (
"""
    + _SHARE_LINKS_COLUMNS
    + """
);

CREATE TABLE IF NOT EXISTS invite_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS track_transcripts (
    track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    audio_path TEXT NOT NULL,
    model TEXT NOT NULL,
    text TEXT NOT NULL,
    segments TEXT,
    levels TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS track_auto_tags (
    track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    song_id INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    score REAL NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Log of the automatic song-tagging runs (identify.py). summary is the run's counts
-- (JSON), items a JSON list of what it changed: tracks tagged, cut or joined.
-- finished_at stays NULL while a run is going, and for good when it was killed.
CREATE TABLE IF NOT EXISTS tagging_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    summary TEXT NOT NULL DEFAULT '{}',
    items TEXT NOT NULL DEFAULT '[]',
    error TEXT,
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS password_reset_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

"""
)


VALID_ROLES = {"superadmin", "admin", "editor", "readonly"}
# What a recording is; '' means not set
SESSION_KINDS = ("jam", "gig", "demo", "studio")


@dataclass
class User:
    id: int
    email: str
    name: str
    role: str
    password_hash: str
    created_at: str
    last_active_at: str | None = None
    # Unix time the password was last set; logins from before it are refused
    password_changed_at: int | None = None


@dataclass
class Group:
    id: int
    name: str
    created_at: str
    features: str = ""


@dataclass
class Session:
    id: int
    group_id: int
    name: str
    date: str | None
    source_file: str
    duration_sec: float | None
    notes: str
    created_at: str
    track_count: int = 0
    tagged_count: int = 0
    song_names: str = ""
    active_job_id: str | None = None
    created_by: int | None = None
    updated_by: int | None = None
    updated_at: str | None = None
    kind: str = ""
    # How the tracks were cut: "auto" (detected, not yet refined from the transcripts),
    # "refined" (detected, then split/merged by song) or "" (by hand, or before this existed)
    split_state: str = ""


@dataclass
class Track:
    id: int
    session_id: int
    song_id: int | None
    song_name: str | None
    track_number: int
    start_sec: float
    end_sec: float
    duration_sec: float
    audio_path: str
    notes: str
    created_at: str = ""


@dataclass
class Song:
    id: int
    group_id: int
    name: str
    artist: str = ""
    sheet: str = ""
    notes: str = ""
    take_count: int = 0
    first_date: str | None = None
    last_date: str | None = None
    created_by: int | None = None
    updated_by: int | None = None
    updated_at: str | None = None
    background: str = ""
    background_sources: str = ""  # JSON list of {title, url}
    created_at: str | None = None
    tab: str = ""
    tab_source: str = ""  # where the tab came from (a URL or "Ultimate Guitar, 186 votes, 4.8★")
    score_path: str | None = None  # storage key of the notated score (MusicXML), if any


@dataclass
class Job:
    id: str
    type: str
    group_id: int
    status: str
    progress: str
    session_id: int | None
    error: str | None
    created_at: str
    updated_at: str
    # JSON: structured progress for the processing screen (see update_job_progress)
    detail: str | None = None


@dataclass
class Setlist:
    id: int
    group_id: int
    name: str
    date: str | None
    notes: str
    created_at: str
    song_count: int = 0
    created_by: int | None = None
    updated_by: int | None = None
    updated_at: str | None = None


@dataclass
class SetlistSong:
    position: int
    song_id: int
    song_name: str
    artist: str
    sheet: str
    added_by: int | None = None


# What a share link can point at, and the share_links column holding its id
SHARE_KINDS = {
    "track": "track_id",
    "session": "session_id",
    "setlist": "setlist_id",
    "song": "song_id",
}


@dataclass
class ShareLink:
    id: int
    token: str
    kind: str
    track_id: int | None
    session_id: int | None
    setlist_id: int | None
    song_id: int | None
    group_id: int | None
    created_by: int | None
    created_at: str
    expires_at: str | None

    @property
    def target_id(self) -> int:
        return getattr(self, SHARE_KINDS[self.kind])


def share_expired(link: ShareLink) -> bool:
    """Whether a share link's expiry (UTC, 'YYYY-MM-DD HH:MM:SS') has passed."""
    if not link.expires_at:
        return False
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return link.expires_at <= now


@dataclass
class InviteToken:
    id: int
    token: str
    user_id: int
    expires_at: str
    created_at: str
    used_at: str | None = None


@dataclass
class PasswordResetToken:
    id: int
    token: str
    user_id: int
    expires_at: str
    created_at: str
    used_at: str | None = None


def clean_session_name(source_file: str) -> str:
    """Generate a clean display name from a source filename.

    Strips file extension and date patterns (M-D-YY, M-D-YYYY, YYYY-MM-DD).
    """
    name = Path(source_file).stem
    # Remove date patterns
    name = re.sub(r"\b\d{4}-\d{1,2}-\d{1,2}\b", "", name)  # YYYY-MM-DD
    name = re.sub(r"\b\d{1,2}-\d{1,2}-\d{2,4}\b", "", name)  # M-D-YY or M-D-YYYY
    # Clean up leftover separators and whitespace
    name = re.sub(r"\s*-\s*$", "", name)  # trailing dash
    name = re.sub(r"^\s*-\s*", "", name)  # leading dash
    name = re.sub(r"\s{2,}", " ", name)  # collapse multiple spaces
    return name.strip()


def _rollback_on_error(method):
    """Roll this thread's connection back when a Database method fails.

    Each thread keeps one long-lived connection. Without this, a statement that
    fails halfway through a method (a constraint, a full disk) leaves that
    connection inside an open transaction: it holds SQLite's write lock, so every
    other thread's writes time out, and whatever it had written so far is committed
    later by an unrelated request. Only the outermost call rolls back, so a method
    that calls another and handles its error keeps working as before.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        local = self._local
        depth = getattr(local, "depth", 0)
        local.depth = depth + 1
        try:
            return method(self, *args, **kwargs)
        except BaseException:
            if depth == 0:
                conn = getattr(self._local, "conn", None)
                if conn is not None and conn.in_transaction:
                    try:
                        conn.rollback()
                    except sqlite3.Error:
                        pass
            raise
        finally:
            local.depth = depth

    return wrapper


class Database:
    def __init__(self, db_path: Path | None = None):
        if db_path is None:
            from jam_session_processor.config import get_config

            db_path = get_config().db_path
        self.db_path = db_path
        # One connection per thread: FastAPI runs sync endpoints in a thread pool,
        # and a single shared sqlite3 connection breaks under concurrent requests
        # ("bad parameter or other API misuse"). SQLite (WAL) handles the
        # concurrency across connections.
        self._local = threading.local()
        self._all_conns: list[sqlite3.Connection] = []
        self._conns_lock = threading.Lock()
        self._closed = False
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.row_factory = sqlite3.Row
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        """This thread's connection (created on first use)."""
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._connect()
            self._local.conn = conn
            with self._conns_lock:
                self._all_conns.append(conn)
        return conn

    @conn.setter
    def conn(self, value: sqlite3.Connection):
        self._closed = False
        self._local.conn = value
        with self._conns_lock:
            self._all_conns.append(value)

    def ping(self) -> None:
        """Run a trivial query against the schema; raises if the DB is unusable."""
        self.conn.execute("SELECT 1 FROM users LIMIT 1").fetchall()

    def _init_schema(self):
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self._migrate()

    def _migrate(self):
        cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(users)").fetchall()}
        if "role" not in cols:
            self.conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'editor'")
            self.conn.commit()

        track_cols = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(tracks)").fetchall()
        }
        if "fingerprint" in track_cols:
            self.conn.execute("ALTER TABLE tracks DROP COLUMN fingerprint")
            self.conn.commit()

        session_cols = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(sessions)").fetchall()
        }
        if "duration_sec" not in session_cols:
            self.conn.execute("ALTER TABLE sessions ADD COLUMN duration_sec REAL")
            self.conn.commit()
        if "kind" not in session_cols:
            self.conn.execute("ALTER TABLE sessions ADD COLUMN kind TEXT NOT NULL DEFAULT ''")
            self.conn.commit()
        if "split_state" not in session_cols:
            self.conn.execute(
                "ALTER TABLE sessions ADD COLUMN split_state TEXT NOT NULL DEFAULT ''"
            )
            self.conn.commit()
        job_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "detail" not in job_cols:
            self.conn.execute("ALTER TABLE jobs ADD COLUMN detail TEXT")
            self.conn.commit()
        transcript_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(track_transcripts)").fetchall()
        }
        for col in ("segments", "levels"):
            if col not in transcript_cols:
                self.conn.execute(f"ALTER TABLE track_transcripts ADD COLUMN {col} TEXT")
                self.conn.commit()

        song_cols = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(songs)").fetchall()
        }
        if "artist" not in song_cols:
            self.conn.execute("ALTER TABLE songs ADD COLUMN artist TEXT NOT NULL DEFAULT ''")
            self.conn.commit()

        if "last_active_at" not in cols:
            self.conn.execute("ALTER TABLE users ADD COLUMN last_active_at TEXT")
        if "password_changed_at" not in cols:
            self.conn.execute("ALTER TABLE users ADD COLUMN password_changed_at INTEGER")
            self.conn.commit()

        # Add creator/updater tracking columns
        fk_clause = "INTEGER REFERENCES users(id) ON DELETE SET NULL"
        for table in ("sessions", "songs", "setlists"):
            table_cols = {
                row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            if "created_by" not in table_cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN created_by {fk_clause}")
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN updated_by {fk_clause}")
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN updated_at TEXT")
                self.conn.commit()

        setlist_song_cols = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(setlist_songs)").fetchall()
        }
        if "added_by" not in setlist_song_cols:
            self.conn.execute(f"ALTER TABLE setlist_songs ADD COLUMN added_by {fk_clause}")
            self.conn.commit()

        group_cols = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(groups)").fetchall()
        }
        if "features" not in group_cols:
            self.conn.execute("ALTER TABLE groups ADD COLUMN features TEXT NOT NULL DEFAULT ''")
            self.conn.commit()

        # Song background ("About" tab): paragraph with [n] markers + JSON sources
        song_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(songs)").fetchall()}
        if "background" not in song_cols:
            self.conn.execute("ALTER TABLE songs ADD COLUMN background TEXT NOT NULL DEFAULT ''")
            self.conn.execute(
                "ALTER TABLE songs ADD COLUMN background_sources TEXT NOT NULL DEFAULT ''"
            )
            self.conn.commit()
        if "tab" not in song_cols:
            # Guitar tablature (intros, riffs, solos), kept apart from the chords/lyrics chart
            self.conn.execute("ALTER TABLE songs ADD COLUMN tab TEXT NOT NULL DEFAULT ''")
            self.conn.commit()
        if "tab_source" not in song_cols:
            # Where a tab came from, kept out of the tab's text
            self.conn.execute("ALTER TABLE songs ADD COLUMN tab_source TEXT NOT NULL DEFAULT ''")
            self.conn.commit()
        if "score_path" not in song_cols:
            # Notated sheet music: storage key of an uploaded MusicXML file
            self.conn.execute("ALTER TABLE songs ADD COLUMN score_path TEXT")
            self.conn.commit()

        # Share links: any kind of target, plus an expiry. The old track-only table
        # (track_id NOT NULL) is replaced; its links are dropped, not carried over.
        share_cols = {
            r["name"] for r in self.conn.execute("PRAGMA table_info(share_links)").fetchall()
        }
        if "kind" not in share_cols:
            self.conn.execute("DROP TABLE share_links")
            self.conn.execute(f"CREATE TABLE share_links ({_SHARE_LINKS_COLUMNS}\n)")
            self.conn.commit()

        # Shared song catalog: every song is linked to its home band.
        self.conn.execute(
            "INSERT OR IGNORE INTO group_songs (group_id, song_id) SELECT group_id, id FROM songs"
        )
        self.conn.commit()

        # Indexes for the lookups every page makes (a recording's tracks, a song's
        # takes, a band's recordings) and for cascading deletes. Created here, after
        # the column migrations, so every indexed column exists on old databases.
        self.conn.executescript("""
            CREATE INDEX IF NOT EXISTS idx_tracks_session ON tracks(session_id);
            CREATE INDEX IF NOT EXISTS idx_tracks_song ON tracks(song_id);
            CREATE INDEX IF NOT EXISTS idx_sessions_group ON sessions(group_id);
            CREATE INDEX IF NOT EXISTS idx_jobs_session ON jobs(session_id);
            CREATE INDEX IF NOT EXISTS idx_setlists_group ON setlists(group_id);
            CREATE INDEX IF NOT EXISTS idx_setlist_songs_song ON setlist_songs(song_id);
            CREATE INDEX IF NOT EXISTS idx_user_groups_group ON user_groups(group_id);
        """)

    def close(self):
        """Close every thread's connection."""
        with self._conns_lock:
            conns, self._all_conns = self._all_conns, []
        for conn in conns:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        self._local = threading.local()
        self._closed = True

    def reset(self):
        """Drop every table and recreate the schema."""
        tables = [
            row["name"]
            for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        try:
            for name in tables:
                self.conn.execute(f'DROP TABLE IF EXISTS "{name}"')
            self.conn.commit()
        finally:
            self.conn.execute("PRAGMA foreign_keys = ON")
        self._init_schema()

    # --- Activity tracking ---

    def update_last_active(self, user_id: int):
        self.conn.execute(
            "UPDATE users SET last_active_at = datetime('now') WHERE id = ?", (user_id,)
        )
        self.conn.commit()

    def log_activity(
        self, user_id: int, group_id: int | None, event_type: str, detail: str | None = None
    ):
        self.conn.execute(
            "INSERT INTO activity_log (user_id, group_id, event_type, detail) VALUES (?, ?, ?, ?)",
            (user_id, group_id, event_type, detail),
        )
        self.conn.commit()

    # --- Google Drive import ---

    def add_drive_folder(
        self, folder_id: str, name: str, group_id: int | None, created_by: int | None
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO drive_folders (folder_id, name, group_id, created_by) VALUES (?, ?, ?, ?)",
            (folder_id, name, group_id, created_by),
        )
        self.conn.commit()
        return cur.lastrowid

    def list_drive_folders(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT f.id, f.folder_id, f.name, f.group_id, g.name AS group_name, f.created_at"
            " FROM drive_folders f LEFT JOIN groups g ON g.id = f.group_id ORDER BY f.name"
        ).fetchall()
        return [dict(r) for r in rows]

    def get_drive_folder(self, folder_pk: int) -> dict | None:
        row = self.conn.execute(
            "SELECT f.id, f.folder_id, f.name, f.group_id, g.name AS group_name, f.created_at"
            " FROM drive_folders f LEFT JOIN groups g ON g.id = f.group_id WHERE f.id = ?",
            (folder_pk,),
        ).fetchone()
        return dict(row) if row else None

    def update_drive_folder_group(self, folder_pk: int, group_id: int | None):
        self.conn.execute(
            "UPDATE drive_folders SET group_id = ? WHERE id = ?", (group_id, folder_pk)
        )
        self.conn.commit()

    def delete_drive_folder(self, folder_pk: int):
        self.conn.execute("DELETE FROM drive_folders WHERE id = ?", (folder_pk,))
        self.conn.commit()

    def get_drive_imports(self, file_ids: list[str]) -> dict[str, dict]:
        if not file_ids:
            return {}
        out: dict[str, dict] = {}
        for i in range(0, len(file_ids), 500):
            chunk = file_ids[i : i + 500]
            rows = self.conn.execute(
                "SELECT d.drive_file_id, d.status, d.session_id, d.group_id, s.name AS session_name"
                " FROM drive_imports d LEFT JOIN sessions s ON s.id = d.session_id"
                f" WHERE d.drive_file_id IN ({','.join('?' * len(chunk))})",
                chunk,
            ).fetchall()
            out.update({r["drive_file_id"]: dict(r) for r in rows})
        return out

    def set_drive_import(
        self,
        drive_file_id: str,
        status: str,
        file_name: str = "",
        session_id: int | None = None,
        group_id: int | None = None,
        created_by: int | None = None,
    ):
        self.conn.execute(
            "INSERT INTO drive_imports"
            " (drive_file_id, file_name, status, session_id, group_id, created_by)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(drive_file_id) DO UPDATE SET status = excluded.status,"
            " file_name = excluded.file_name, session_id = excluded.session_id,"
            " group_id = excluded.group_id, created_by = excluded.created_by,"
            " created_at = datetime('now')",
            (drive_file_id, file_name, status, session_id, group_id, created_by),
        )
        self.conn.commit()

    def clear_drive_import(self, drive_file_id: str):
        self.conn.execute("DELETE FROM drive_imports WHERE drive_file_id = ?", (drive_file_id,))
        self.conn.commit()

    def storage_references(self) -> tuple[list[dict], list[dict]]:
        """Every session's source file and every track's audio path, for storage stats."""
        sessions = self.conn.execute(
            "SELECT s.id, s.name, s.date, s.source_file, s.duration_sec, g.name AS group_name"
            " FROM sessions s LEFT JOIN groups g ON g.id = s.group_id"
        ).fetchall()
        tracks = self.conn.execute("SELECT session_id, audio_path FROM tracks").fetchall()
        return [dict(r) for r in sessions], [dict(r) for r in tracks]

    def add_curation_run(self, summary: str, items_json: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO curation_runs (summary, items) VALUES (?, ?)", (summary, items_json)
        )
        self.conn.commit()
        return cur.lastrowid

    def list_curation_runs(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, summary, items, created_at FROM curation_runs ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_activity_stats(self) -> dict:
        """Return per-user stats and recent activity for the admin stats page."""
        # Per-user event counts
        user_rows = self.conn.execute(
            """SELECT u.id, u.email, u.name, u.last_active_at,
                      al.event_type, COUNT(al.id) as cnt
               FROM users u
               LEFT JOIN activity_log al ON al.user_id = u.id
               GROUP BY u.id, al.event_type
               ORDER BY u.email"""
        ).fetchall()
        users: dict[int, dict] = {}
        for row in user_rows:
            uid = row["id"]
            if uid not in users:
                users[uid] = {
                    "id": uid,
                    "email": row["email"],
                    "name": row["name"],
                    "last_active_at": row["last_active_at"],
                    "event_counts": {},
                }
            if row["event_type"]:
                users[uid]["event_counts"][row["event_type"]] = row["cnt"]

        # Recent activity
        recent = self.conn.execute(
            """SELECT u.name as user_name, al.event_type, al.detail, al.created_at
               FROM activity_log al
               JOIN users u ON al.user_id = u.id
               ORDER BY al.created_at DESC
               LIMIT 50"""
        ).fetchall()

        # Totals
        session_count = self.conn.execute("SELECT COUNT(*) as cnt FROM sessions").fetchone()["cnt"]
        song_count = self.conn.execute("SELECT COUNT(*) as cnt FROM songs").fetchone()["cnt"]
        setlist_count = self.conn.execute("SELECT COUNT(*) as cnt FROM setlists").fetchone()["cnt"]

        return {
            "users": list(users.values()),
            "recent_activity": [dict(r) for r in recent],
            "totals": {
                "sessions": session_count,
                "songs": song_count,
                "setlists": setlist_count,
            },
        }

    def get_library_stats(self) -> dict:
        """High-level stats on the whole song catalog, for Admin → Catalog."""
        from .tab_clean import _HEADER_RE, is_chord_line, is_staff_line

        songs = self.conn.execute(
            """SELECT s.id, s.name, s.artist, s.sheet, s.created_at,
                      s.tab != '' AS has_tab,
                      s.score_path IS NOT NULL AND s.score_path != '' AS has_score,
                      s.background != '' AS has_background,
                      s.created_at >= datetime('now', '-30 days') AS new_30d,
                      s.created_at >= datetime('now', '-365 days') AS new_365d,
                      (SELECT COUNT(*) FROM tracks t WHERE t.song_id = s.id) AS takes
               FROM songs s"""
        ).fetchall()
        kinds = {
            r["song_id"]: set(r["kinds"].split(","))
            for r in self.conn.execute(
                "SELECT song_id, GROUP_CONCAT(DISTINCT kind) AS kinds FROM song_links"
                " GROUP BY song_id"
            )
        }

        def sheet_parts(sheet: str) -> tuple[bool, bool]:
            chords = lyrics = False
            for line in sheet.split("\n"):
                if not line.strip() or _HEADER_RE.match(line) or is_staff_line(line):
                    continue
                # "Verse: C | Em | Am | F" (a section's progression) is chords too
                body = re.sub(r"^\s*[A-Za-z][\w ]{0,20}:\s*", "", line).replace("|", " ")
                if is_chord_line(line) or (body.strip() and is_chord_line(body)):
                    chords = True
                elif re.search(r"[A-Za-z]{2}", line):
                    lyrics = True
                if chords and lyrics:
                    break
            return chords, lyrics

        content = dict.fromkeys(
            [
                "chart",
                "chords",
                "lyrics",
                "lyrics_only",
                "chords_only",
                "tab",
                "score",
                "background",
                "original",
                "lesson",
                "backing_track",
                "nothing",
            ],
            0,
        )
        artists: dict[str, int] = {}
        no_artist = recorded = takes = 0
        added = {"30d": 0, "365d": 0}
        per_song: dict[int, dict] = {}
        for r in songs:
            has_chart = bool(r["sheet"].strip())
            chords, lyrics = sheet_parts(r["sheet"]) if has_chart else (False, False)
            vids = kinds.get(r["id"], set())
            flags = {
                "chart": has_chart,
                "chords": chords,
                "lyrics": lyrics,
                "lyrics_only": lyrics and not chords,
                "chords_only": chords and not lyrics,
                "tab": bool(r["has_tab"]),
                "score": bool(r["has_score"]),
                "background": bool(r["has_background"]),
                "original": "other" in vids,
                "lesson": "lesson" in vids,
                "backing_track": "backing_track" in vids,
            }
            flags["nothing"] = not (has_chart or flags["tab"] or flags["score"])
            for k, v in flags.items():
                content[k] += v
            per_song[r["id"]] = {**flags, "takes": r["takes"]}
            artist = r["artist"].strip()
            if artist:
                artists[artist] = artists.get(artist, 0) + 1
            else:
                no_artist += 1
            if r["takes"]:
                recorded += 1
                takes += r["takes"]
            added["30d"] += bool(r["new_30d"])
            added["365d"] += bool(r["new_365d"])

        track_row = self.conn.execute(
            """SELECT COUNT(*) AS total,
                      SUM(t.song_id IS NULL) AS untagged,
                      SUM(a.song_id IS NOT NULL AND a.song_id = t.song_id) AS auto_tagged
               FROM tracks t LEFT JOIN track_auto_tags a ON a.track_id = t.id"""
        ).fetchone()
        video_counts = {
            r["kind"]: r["cnt"]
            for r in self.conn.execute("SELECT kind, COUNT(*) AS cnt FROM song_links GROUP BY kind")
        }
        open_video_flags = self.conn.execute(
            "SELECT COUNT(*) FROM video_flags WHERE resolved_at IS NULL"
        ).fetchone()[0]
        open_tab_flags = self.conn.execute(
            "SELECT COUNT(*) FROM tab_flags WHERE resolved_at IS NULL"
        ).fetchone()[0]

        most_recorded = sorted(
            (r for r in songs if r["takes"]), key=lambda r: (-r["takes"], r["name"].lower())
        )[:10]
        top_artists = sorted(artists.items(), key=lambda a: (-a[1], a[0].lower()))[:10]

        bands = []
        group_rows = self.conn.execute("SELECT id, name FROM groups ORDER BY name").fetchall()
        links = self.conn.execute("SELECT group_id, song_id FROM group_songs").fetchall()
        band_songs: dict[int, list[int]] = {}
        for link in links:
            band_songs.setdefault(link["group_id"], []).append(link["song_id"])
        for g in group_rows:
            ids = [i for i in band_songs.get(g["id"], []) if i in per_song]
            # Takes of a shared song count for every band that plays it here;
            # "recorded" means the song has a take in any band.
            bands.append(
                {
                    "id": g["id"],
                    "name": g["name"],
                    "songs": len(ids),
                    "chart": sum(per_song[i]["chart"] for i in ids),
                    "tab": sum(per_song[i]["tab"] for i in ids),
                    "recorded": sum(1 for i in ids if per_song[i]["takes"]),
                }
            )

        return {
            "songs": len(songs),
            "artists": len(artists),
            "no_artist": no_artist,
            "added": added,
            "content": content,
            "recordings": {
                "recorded_songs": recorded,
                "unrecorded_songs": len(songs) - recorded,
                "takes": takes,
                "tracks": track_row["total"] or 0,
                "untagged_tracks": track_row["untagged"] or 0,
                "auto_tagged_tracks": track_row["auto_tagged"] or 0,
            },
            "videos": {
                "original": video_counts.get("other", 0),
                "lesson": video_counts.get("lesson", 0),
                "backing_track": video_counts.get("backing_track", 0),
            },
            "open_flags": {"videos": open_video_flags, "tabs": open_tab_flags},
            "most_recorded": [
                {"id": r["id"], "name": r["name"], "artist": r["artist"], "takes": r["takes"]}
                for r in most_recorded
            ],
            "top_artists": [{"artist": a, "songs": n} for a, n in top_artists],
            "bands": bands,
        }

    # --- Users ---

    def create_user(
        self, email: str, password_hash: str, name: str = "", role: str = "editor"
    ) -> int:
        email = email.strip()
        if role not in VALID_ROLES:
            valid = ", ".join(sorted(VALID_ROLES))
            raise ValueError(f"Invalid role '{role}'. Must be one of: {valid}")
        cur = self.conn.execute(
            "INSERT INTO users (email, password_hash, name, role) VALUES (?, ?, ?, ?)",
            (email, password_hash, name, role),
        )
        self.conn.commit()
        return cur.lastrowid

    def get_user_name(self, user_id: int | None) -> str | None:
        """Return the display name for a user, or None if user_id is None/not found."""
        if user_id is None:
            return None
        row = self.conn.execute("SELECT name, email FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return None
        return row["name"] or row["email"]

    def get_user_by_email(self, email: str) -> User | None:
        email = email.strip()
        row = self.conn.execute(
            "SELECT * FROM users WHERE LOWER(email) = LOWER(?)", (email,)
        ).fetchone()
        if not row:
            return None
        return User(**row)

    def get_user(self, user_id: int) -> User | None:
        row = self.conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return None
        return User(**row)

    def list_users(self) -> list[User]:
        rows = self.conn.execute("SELECT * FROM users ORDER BY email").fetchall()
        return [User(**row) for row in rows]

    def update_user_password(self, user_id: int, password_hash: str):
        self.conn.execute(
            "UPDATE users SET password_hash = ?, password_changed_at = ? WHERE id = ?",
            (password_hash, int(time.time()), user_id),
        )
        self.conn.commit()

    def update_user_name(self, user_id: int, name: str):
        self.conn.execute("UPDATE users SET name = ? WHERE id = ?", (name, user_id))
        self.conn.commit()

    def update_user_role(self, user_id: int, role: str):
        if role not in VALID_ROLES:
            valid = ", ".join(sorted(VALID_ROLES))
            raise ValueError(f"Invalid role '{role}'. Must be one of: {valid}")
        self.conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        self.conn.commit()

    def delete_user(self, user_id: int):
        """Delete a user. CASCADE removes user_groups memberships."""
        self.conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        self.conn.commit()

    # --- Groups ---

    def create_group(self, name: str) -> int:
        cur = self.conn.execute("INSERT INTO groups (name) VALUES (?)", (name,))
        self.conn.commit()
        return cur.lastrowid

    def get_group(self, group_id: int) -> Group | None:
        row = self.conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
        if not row:
            return None
        return Group(**row)

    def get_group_by_name(self, name: str) -> Group | None:
        row = self.conn.execute("SELECT * FROM groups WHERE name = ?", (name,)).fetchone()
        if not row:
            return None
        return Group(**row)

    def list_groups(self) -> list[Group]:
        rows = self.conn.execute("SELECT * FROM groups ORDER BY name").fetchall()
        return [Group(**row) for row in rows]

    def delete_group(self, group_id: int):
        """Delete a group. CASCADE removes sessions, tracks, memberships and songs
        that only this group plays; songs other groups also play are re-homed."""
        self.conn.execute(
            """UPDATE songs SET group_id = (
                   SELECT MIN(gs.group_id) FROM group_songs gs
                   WHERE gs.song_id = songs.id AND gs.group_id != ?)
               WHERE group_id = ? AND EXISTS (
                   SELECT 1 FROM group_songs gs
                   WHERE gs.song_id = songs.id AND gs.group_id != ?)""",
            (group_id, group_id, group_id),
        )
        self.conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))
        self.conn.commit()

    def update_group_features(self, group_id: int, features: str):
        self.conn.execute("UPDATE groups SET features = ? WHERE id = ?", (features, group_id))
        self.conn.commit()

    # --- Membership ---

    def assign_user_to_group(self, user_id: int, group_id: int):
        self.conn.execute(
            "INSERT OR IGNORE INTO user_groups (user_id, group_id) VALUES (?, ?)",
            (user_id, group_id),
        )
        self.conn.commit()

    def remove_user_from_group(self, user_id: int, group_id: int):
        self.conn.execute(
            "DELETE FROM user_groups WHERE user_id = ? AND group_id = ?",
            (user_id, group_id),
        )
        self.conn.commit()

    def get_user_groups(self, user_id: int) -> list[Group]:
        rows = self.conn.execute(
            """SELECT g.* FROM groups g
               JOIN user_groups ug ON ug.group_id = g.id
               WHERE ug.user_id = ?
               ORDER BY g.name""",
            (user_id,),
        ).fetchall()
        return [Group(**row) for row in rows]

    def get_group_ids_for_user(self, user_id: int) -> list[int]:
        rows = self.conn.execute(
            "SELECT group_id FROM user_groups WHERE user_id = ?", (user_id,)
        ).fetchall()
        return [row["group_id"] for row in rows]

    def get_users_for_group(self, group_id: int) -> list[User]:
        rows = self.conn.execute(
            """SELECT u.* FROM users u
               JOIN user_groups ug ON ug.user_id = u.id
               WHERE ug.group_id = ?
               ORDER BY u.name""",
            (group_id,),
        ).fetchall()
        return [User(**row) for row in rows]

    def group_stats(self) -> dict[int, dict]:
        """Per-group totals for the admin Groups page, keyed by group id."""
        rows = self.conn.execute(
            """SELECT g.id, g.created_at,
                   (SELECT COUNT(*) FROM group_songs gs WHERE gs.group_id = g.id) AS song_count,
                   (SELECT COUNT(*) FROM setlists sl WHERE sl.group_id = g.id) AS setlist_count,
                   (SELECT COUNT(*) FROM sessions s WHERE s.group_id = g.id) AS session_count,
                   (SELECT COALESCE(SUM(s.duration_sec), 0) FROM sessions s
                     WHERE s.group_id = g.id) AS recorded_sec,
                   (SELECT MAX(s.date) FROM sessions s WHERE s.group_id = g.id)
                     AS last_session_date,
                   (SELECT COUNT(*) FROM tracks t JOIN sessions s ON s.id = t.session_id
                     WHERE s.group_id = g.id) AS track_count,
                   (SELECT COUNT(*) FROM tracks t JOIN sessions s ON s.id = t.session_id
                     WHERE s.group_id = g.id AND t.song_id IS NOT NULL) AS tagged_track_count
               FROM groups g"""
        ).fetchall()
        stats = {row["id"]: {**dict(row), "members": []} for row in rows}
        members = self.conn.execute(
            """SELECT ug.group_id, u.name, u.email FROM user_groups ug
               JOIN users u ON u.id = ug.user_id
               ORDER BY LOWER(COALESCE(NULLIF(u.name, ''), u.email))"""
        ).fetchall()
        for m in members:
            if m["group_id"] in stats:
                stats[m["group_id"]]["members"].append(m["name"] or m["email"])
        return stats

    # --- Sessions ---

    def create_session(
        self,
        source_file: str,
        group_id: int,
        date: str | None = None,
        notes: str = "",
        created_by: int | None = None,
    ) -> int:
        name = clean_session_name(source_file)
        cur = self.conn.execute(
            "INSERT INTO sessions (group_id, name, source_file, date, notes, created_by)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (group_id, name, source_file, date, notes, created_by),
        )
        self.conn.commit()
        return cur.lastrowid

    def update_session_name(self, session_id: int, name: str, updated_by: int | None = None):
        self.conn.execute(
            "UPDATE sessions SET name = ?, updated_by = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (name, updated_by, session_id),
        )
        self.conn.commit()

    def get_session(self, session_id: int) -> Session | None:
        row = self.conn.execute(
            """SELECT s.*,
                      COUNT(t.id) as track_count,
                      COUNT(t.song_id) as tagged_count,
                      COALESCE((SELECT GROUP_CONCAT(DISTINCT s2.name)
                                FROM tracks t2 JOIN songs s2 ON t2.song_id = s2.id
                                WHERE t2.session_id = s.id), '') as song_names,
                      (SELECT j.id FROM jobs j
                       WHERE j.session_id = s.id
                         AND j.status IN ('pending', 'processing')
                       ORDER BY j.created_at DESC LIMIT 1
                      ) as active_job_id
               FROM sessions s
               LEFT JOIN tracks t ON t.session_id = s.id
               WHERE s.id = ?
               GROUP BY s.id""",
            (session_id,),
        ).fetchone()
        if not row:
            return None
        return Session(**row)

    def list_sessions(self, group_ids: list[int] | None = None) -> list[Session]:
        if group_ids is not None and not group_ids:
            return []
        base = """SELECT s.*,
                      COUNT(t.id) as track_count,
                      COUNT(t.song_id) as tagged_count,
                      COALESCE((SELECT GROUP_CONCAT(DISTINCT s2.name)
                                FROM tracks t2 JOIN songs s2 ON t2.song_id = s2.id
                                WHERE t2.session_id = s.id), '') as song_names,
                      (SELECT j.id FROM jobs j
                       WHERE j.session_id = s.id
                         AND j.status IN ('pending', 'processing')
                       ORDER BY j.created_at DESC LIMIT 1
                      ) as active_job_id
               FROM sessions s
               LEFT JOIN tracks t ON t.session_id = s.id"""
        if group_ids is not None:
            placeholders = ",".join("?" for _ in group_ids)
            base += f" WHERE s.group_id IN ({placeholders})"
            base += " GROUP BY s.id ORDER BY s.date DESC, s.id DESC"
            rows = self.conn.execute(base, group_ids).fetchall()
        else:
            base += " GROUP BY s.id ORDER BY s.date DESC, s.id DESC"
            rows = self.conn.execute(base).fetchall()
        return [Session(**row) for row in rows]

    def find_session_by_source(self, source_file: str, group_id: int) -> Session | None:
        row = self.conn.execute(
            """SELECT s.*,
                      COUNT(t.id) as track_count,
                      COUNT(t.song_id) as tagged_count,
                      COALESCE((SELECT GROUP_CONCAT(DISTINCT s2.name)
                                FROM tracks t2 JOIN songs s2 ON t2.song_id = s2.id
                                WHERE t2.session_id = s.id), '') as song_names,
                      (SELECT j.id FROM jobs j
                       WHERE j.session_id = s.id
                         AND j.status IN ('pending', 'processing')
                       ORDER BY j.created_at DESC LIMIT 1
                      ) as active_job_id
               FROM sessions s
               LEFT JOIN tracks t ON t.session_id = s.id
               WHERE s.source_file = ? AND s.group_id = ?
               GROUP BY s.id""",
            (source_file, group_id),
        ).fetchone()
        if not row:
            return None
        return Session(**row)

    def delete_session(self, session_id: int):
        """Delete a session and its tracks (DB only).

        File cleanup is the caller's responsibility.
        """
        self.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self.conn.commit()

    def update_session_date(self, session_id: int, date: str | None, updated_by: int | None = None):
        self.conn.execute(
            "UPDATE sessions SET date = ?, updated_by = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (date, updated_by, session_id),
        )
        self.conn.commit()

    def update_session_notes(self, session_id: int, notes: str, updated_by: int | None = None):
        self.conn.execute(
            "UPDATE sessions SET notes = ?, updated_by = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (notes, updated_by, session_id),
        )
        self.conn.commit()

    def update_session_kind(self, session_id: int, kind: str, updated_by: int | None = None):
        if kind not in SESSION_KINDS and kind != "":
            raise ValueError(f"Unknown recording type: {kind}")
        self.conn.execute(
            "UPDATE sessions SET kind = ?, updated_by = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (kind, updated_by, session_id),
        )
        self.conn.commit()

    def move_track(
        self,
        track_id: int,
        session_id: int,
        track_number: int,
        start_sec: float,
        end_sec: float,
        audio_path: str,
    ):
        """Re-home a track (used when recordings are merged). Tag, notes and
        share link stay with the track."""
        self.conn.execute(
            "UPDATE tracks SET session_id = ?, track_number = ?, start_sec = ?,"
            " end_sec = ?, audio_path = ? WHERE id = ?",
            (session_id, track_number, start_sec, end_sec, audio_path, track_id),
        )
        self.conn.commit()

    def finish_session_merge(
        self,
        target_id: int,
        merged_ids: list[int],
        source_file: str,
        duration_sec: float,
        notes: str,
        updated_by: int | None = None,
    ):
        """Point the kept recording at its new combined source and drop the
        recordings merged into it (their tracks must already have been moved)."""
        marks = self._in(merged_ids)
        self.conn.execute(
            "UPDATE sessions SET source_file = ?, duration_sec = ?, notes = ?,"
            " updated_by = ?, updated_at = datetime('now') WHERE id = ?",
            (source_file, duration_sec, notes, updated_by, target_id),
        )
        self.conn.execute(
            f"UPDATE drive_imports SET session_id = ? WHERE session_id IN ({marks})",
            [target_id, *merged_ids],
        )
        self.conn.execute(f"DELETE FROM sessions WHERE id IN ({marks})", merged_ids)
        self.conn.commit()

    def update_session_group(self, session_id: int, new_group_id: int):
        """Move a session to a new group. Tagged songs are linked to the new group
        (or retagged to a same-named song that group already plays)."""
        tracks = self.get_tracks_for_session(session_id)
        for t in tracks:
            if t.song_id and t.song_name:
                existing = self.find_song_in_groups(t.song_name, [new_group_id])
                if existing and existing != t.song_id:
                    self.conn.execute(
                        "UPDATE tracks SET song_id = ? WHERE id = ?", (existing, t.id)
                    )
                else:
                    self._link(t.song_id, new_group_id)
        self.conn.execute(
            "UPDATE sessions SET group_id = ? WHERE id = ?", (new_group_id, session_id)
        )
        self.conn.commit()

    def update_session_source_file(self, session_id: int, source_file: str):
        self.conn.execute(
            "UPDATE sessions SET source_file = ? WHERE id = ?", (source_file, session_id)
        )
        self.conn.commit()

    def update_session_duration(self, session_id: int, duration_sec: float):
        self.conn.execute(
            "UPDATE sessions SET duration_sec = ? WHERE id = ?", (duration_sec, session_id)
        )
        self.conn.commit()

    def find_duplicate_session(
        self, group_id: int, duration_sec: float, exclude_session_id: int | None = None
    ) -> Session | None:
        """Find a session in the same group with exactly matching duration."""
        where = "s.group_id = ? AND s.duration_sec = ?"
        params: list = [group_id, duration_sec]
        if exclude_session_id is not None:
            where += " AND s.id != ?"
            params.append(exclude_session_id)
        row = self.conn.execute(
            f"""SELECT s.*,
                      COUNT(t.id) as track_count,
                      COUNT(t.song_id) as tagged_count,
                      COALESCE((SELECT GROUP_CONCAT(DISTINCT s2.name)
                                FROM tracks t2 JOIN songs s2 ON t2.song_id = s2.id
                                WHERE t2.session_id = s.id), '') as song_names,
                      (SELECT j.id FROM jobs j
                       WHERE j.session_id = s.id
                         AND j.status IN ('pending', 'processing')
                       ORDER BY j.created_at DESC LIMIT 1
                      ) as active_job_id
               FROM sessions s
               LEFT JOIN tracks t ON t.session_id = s.id
               WHERE {where}
               GROUP BY s.id
               LIMIT 1""",
            params,
        ).fetchone()
        if not row:
            return None
        return Session(**row)

    # --- Tracks ---

    def create_track(
        self,
        session_id: int,
        track_number: int,
        start_sec: float,
        end_sec: float,
        audio_path: str,
    ) -> int:
        duration_sec = end_sec - start_sec
        cur = self.conn.execute(
            """INSERT INTO tracks
               (session_id, track_number, start_sec, end_sec, duration_sec, audio_path)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (session_id, track_number, start_sec, end_sec, duration_sec, audio_path),
        )
        self.conn.commit()
        return cur.lastrowid

    def get_tracks_for_session(self, session_id: int) -> list[Track]:
        rows = self.conn.execute(
            """SELECT t.*, s.name as song_name
               FROM tracks t
               LEFT JOIN songs s ON t.song_id = s.id
               WHERE t.session_id = ?
               ORDER BY t.track_number""",
            (session_id,),
        ).fetchall()
        return [Track(**row) for row in rows]

    def tag_track(
        self,
        track_id: int,
        song_name: str,
        group_id: int,
        user_id: int | None = None,
        visible_group_ids: list[int] | None = None,
    ) -> int:
        """Tag a track with a song name. Reuses a same-named song from the group (or
        from the caller's other groups, linking it); otherwise creates one."""
        song_id = self._get_or_create_song(
            song_name, group_id, created_by=user_id, visible_group_ids=visible_group_ids
        )
        self.conn.execute(
            "UPDATE tracks SET song_id = ? WHERE id = ?",
            (song_id, track_id),
        )
        self.conn.commit()
        return song_id

    def untag_track(self, track_id: int):
        """Remove the song tag from a track."""
        self.conn.execute("UPDATE tracks SET song_id = NULL WHERE id = ?", (track_id,))
        self.conn.commit()

    def update_track_notes(self, track_id: int, notes: str):
        self.conn.execute("UPDATE tracks SET notes = ? WHERE id = ?", (notes, track_id))
        self.conn.commit()

    def get_track(self, track_id: int) -> Track | None:
        """Fetch a single track by ID."""
        row = self.conn.execute(
            """SELECT t.*, s.name as song_name
               FROM tracks t
               LEFT JOIN songs s ON t.song_id = s.id
               WHERE t.id = ?""",
            (track_id,),
        ).fetchone()
        if not row:
            return None
        return Track(**row)

    # --- Automatic song tagging (speech-to-text matching, see identify.py) ---

    def tracks_needing_transcript(self, session_id: int | None = None) -> list[sqlite3.Row]:
        """Tracks with no transcript of their current audio, newest recordings first
        (optionally only one recording's tracks)."""
        return self.conn.execute(
            """SELECT t.id, t.audio_path
               FROM tracks t
               JOIN sessions s ON s.id = t.session_id
               LEFT JOIN track_transcripts tt ON tt.track_id = t.id
               WHERE (tt.track_id IS NULL OR tt.audio_path != t.audio_path)
                 AND (? IS NULL OR t.session_id = ?)
               ORDER BY s.date DESC, s.id DESC, t.track_number""",
            (session_id, session_id),
        ).fetchall()

    def save_transcript(
        self,
        track_id: int,
        audio_path: str,
        model: str,
        text: str,
        segments: list | None = None,
        levels: list | None = None,
    ):
        """``segments``: timed phrases ``[start, end, text, compression_ratio]``;
        ``levels``: loudness (dB) per second. Both optional (older transcripts lack them)."""
        self.conn.execute(
            """INSERT INTO track_transcripts (track_id, audio_path, model, text, segments, levels)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(track_id) DO UPDATE SET audio_path = excluded.audio_path,
                 model = excluded.model, text = excluded.text, segments = excluded.segments,
                 levels = excluded.levels, created_at = datetime('now')""",
            (
                track_id,
                audio_path,
                model,
                text,
                json.dumps(segments) if segments is not None else None,
                json.dumps(levels) if levels is not None else None,
            ),
        )
        self.conn.commit()

    def rename_transcript_audio(self, track_id: int, old_path: str, new_path: str):
        """Keep a track's transcript current when its audio file is only renamed."""
        self.conn.execute(
            "UPDATE track_transcripts SET audio_path = ? WHERE track_id = ? AND audio_path = ?",
            (new_path, track_id, old_path),
        )
        self.conn.commit()

    def set_split_state(self, session_id: int, state: str):
        self.conn.execute("UPDATE sessions SET split_state = ? WHERE id = ?", (state, session_id))
        self.conn.commit()

    def sessions_to_refine(self) -> list[int]:
        """Recordings whose automatic split can be refined from the transcripts: split
        by detection and not touched since (no track tagged by a person, no track
        notes), with a timed transcript of every track."""
        rows = self.conn.execute(
            """SELECT s.id FROM sessions s
               WHERE s.split_state = 'auto'
                 AND EXISTS (SELECT 1 FROM tracks t WHERE t.session_id = s.id)
                 AND NOT EXISTS (
                   SELECT 1 FROM tracks t
                   LEFT JOIN track_transcripts tt
                     ON tt.track_id = t.id AND tt.audio_path = t.audio_path
                   LEFT JOIN track_auto_tags a ON a.track_id = t.id AND a.song_id = t.song_id
                   WHERE t.session_id = s.id
                     AND (tt.segments IS NULL
                          OR COALESCE(t.notes, '') != ''
                          OR (t.song_id IS NOT NULL AND a.track_id IS NULL)))
               ORDER BY s.id"""
        ).fetchall()
        return [r["id"] for r in rows]

    def sessions_awaiting_tagging(self) -> list[int]:
        """Freshly detected recordings with tracks that still have no transcript: their
        tagging run was interrupted (a restart) or never got to transcribe."""
        rows = self.conn.execute(
            """SELECT DISTINCT s.id FROM sessions s
               JOIN tracks t ON t.session_id = s.id
               LEFT JOIN track_transcripts tt
                 ON tt.track_id = t.id AND tt.audio_path = t.audio_path
               WHERE s.split_state = 'auto' AND tt.track_id IS NULL
               ORDER BY s.id"""
        ).fetchall()
        return [r["id"] for r in rows]

    def get_timed_transcripts(self, session_id: int) -> dict[int, dict]:
        """track_id -> {segments, levels} for a recording's tracks that have them."""
        rows = self.conn.execute(
            """SELECT t.id, tt.segments, tt.levels
               FROM tracks t
               JOIN track_transcripts tt ON tt.track_id = t.id AND tt.audio_path = t.audio_path
               WHERE t.session_id = ? AND tt.segments IS NOT NULL""",
            (session_id,),
        ).fetchall()
        return {
            r["id"]: {
                "segments": json.loads(r["segments"]),
                "levels": json.loads(r["levels"] or "[]"),
            }
            for r in rows
        }

    def get_transcript_model(self, track_id: int) -> str:
        row = self.conn.execute(
            "SELECT model FROM track_transcripts WHERE track_id = ?", (track_id,)
        ).fetchone()
        return row["model"] if row else ""

    def clear_auto_tag(self, track_id: int):
        """Forget an automatic tag (the track was re-cut, so it gets assessed afresh).
        A tag set by a person is left alone."""
        self.conn.execute(
            """UPDATE tracks SET song_id = NULL
               WHERE id = ? AND song_id =
                 (SELECT song_id FROM track_auto_tags WHERE track_id = ?)""",
            (track_id, track_id),
        )
        self.conn.execute("DELETE FROM track_auto_tags WHERE track_id = ?", (track_id,))
        self.conn.commit()

    def get_transcripts(self) -> list[sqlite3.Row]:
        """Current transcripts: track_id, song_id (tag), group_id, text, and auto
        (1 when the track's tag was set automatically, not by a person)."""
        return self.conn.execute(
            """SELECT t.id AS track_id, t.song_id, s.group_id, tt.text,
                      (a.song_id IS NOT NULL AND a.song_id = t.song_id) AS auto
               FROM track_transcripts tt
               JOIN tracks t ON t.id = tt.track_id AND t.audio_path = tt.audio_path
               JOIN sessions s ON s.id = t.session_id
               LEFT JOIN track_auto_tags a ON a.track_id = t.id"""
        ).fetchall()

    def get_song_sheets(self) -> list[tuple[int, str]]:
        rows = self.conn.execute("SELECT id, sheet FROM songs WHERE sheet != ''").fetchall()
        return [(r["id"], r["sheet"]) for r in rows]

    def get_group_song_links(self) -> list[tuple[int, int]]:
        rows = self.conn.execute("SELECT group_id, song_id FROM group_songs").fetchall()
        return [(r["group_id"], r["song_id"]) for r in rows]

    def has_active_jobs(self) -> bool:
        row = self.conn.execute("SELECT 1 FROM jobs WHERE status = 'processing' LIMIT 1").fetchone()
        return row is not None

    def auto_tag_track(self, track_id: int, song_id: int, score: float, source: str) -> bool:
        """Tag an untagged track with the song it was recognised as.

        False (and no change) when the track is tagged, or was auto-tagged with this
        same song before: someone removed that tag, so it isn't put back.
        """
        row = self.conn.execute(
            """SELECT t.song_id, a.song_id AS auto_song_id
               FROM tracks t LEFT JOIN track_auto_tags a ON a.track_id = t.id
               WHERE t.id = ?""",
            (track_id,),
        ).fetchone()
        if not row or row["song_id"] is not None or row["auto_song_id"] == song_id:
            return False
        self.conn.execute("UPDATE tracks SET song_id = ? WHERE id = ?", (song_id, track_id))
        self.conn.execute(
            """INSERT INTO track_auto_tags (track_id, song_id, score, source)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(track_id) DO UPDATE SET song_id = excluded.song_id,
                 score = excluded.score, source = excluded.source,
                 created_at = datetime('now')""",
            (track_id, song_id, score, source),
        )
        self.conn.commit()
        return True

    # --- Background activity (admin) ---

    def start_tagging_run(self, session_id: int | None = None) -> int:
        cur = self.conn.execute("INSERT INTO tagging_runs (session_id) VALUES (?)", (session_id,))
        self.conn.commit()
        return cur.lastrowid

    def finish_tagging_run(
        self, run_id: int, summary: dict, items: list[dict], error: str | None = None
    ) -> None:
        self.conn.execute(
            "UPDATE tagging_runs SET summary = ?, items = ?, error = ?,"
            " finished_at = datetime('now') WHERE id = ?",
            (json.dumps(summary), json.dumps(items), error, run_id),
        )
        self.conn.commit()

    def list_tagging_runs(self, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            """SELECT r.*, s.name AS session_name FROM tagging_runs r
               LEFT JOIN sessions s ON s.id = r.session_id
               ORDER BY r.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def describe_tracks(self, track_ids: list[int]) -> dict[int, dict]:
        """Recording, track number and song of each track, for activity logs."""
        out: dict[int, dict] = {}
        for i in range(0, len(track_ids), 500):
            chunk = track_ids[i : i + 500]
            rows = self.conn.execute(
                f"""SELECT t.id, t.track_number, t.session_id, s.name AS session_name,
                           t.song_id, so.name AS song_name
                    FROM tracks t JOIN sessions s ON s.id = t.session_id
                    LEFT JOIN songs so ON so.id = t.song_id
                    WHERE t.id IN ({",".join("?" * len(chunk))})""",
                chunk,
            ).fetchall()
            out.update({r["id"]: dict(r) for r in rows})
        return out

    def list_auto_tags_before(self, before: str | None, limit: int = 500) -> list[dict]:
        """Automatic tags set before ``before`` (all when None), newest first: what the
        runs did before they were logged. ``kept`` is false once the tag was changed."""
        rows = self.conn.execute(
            """SELECT a.track_id, a.score, a.source, a.created_at, t.track_number,
                      t.session_id, s.name AS session_name, a.song_id,
                      so.name AS song_name, t.song_id IS a.song_id AS kept
               FROM track_auto_tags a JOIN tracks t ON t.id = a.track_id
               JOIN sessions s ON s.id = t.session_id JOIN songs so ON so.id = a.song_id
               WHERE (? IS NULL OR a.created_at < ?)
               ORDER BY a.created_at DESC, a.track_id LIMIT ?""",
            (before, before, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_jobs(self, limit: int = 100) -> list[dict]:
        """Processing jobs (uploads, imports, re-splits, merges), newest first."""
        rows = self.conn.execute(
            """SELECT j.*, s.name AS session_name, g.name AS group_name,
                      (SELECT COUNT(*) FROM tracks t WHERE t.session_id = j.session_id)
                        AS track_count
               FROM jobs j LEFT JOIN sessions s ON s.id = j.session_id
               LEFT JOIN groups g ON g.id = j.group_id
               ORDER BY j.created_at DESC, j.rowid DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_auto_tagged_track_ids(self, session_id: int) -> set[int]:
        """Tracks of a recording that still carry the tag set automatically."""
        rows = self.conn.execute(
            """SELECT t.id FROM tracks t
               JOIN track_auto_tags a ON a.track_id = t.id AND a.song_id = t.song_id
               WHERE t.session_id = ?""",
            (session_id,),
        ).fetchall()
        return {r["id"] for r in rows}

    def get_identification_stats(self) -> dict:
        one = lambda sql: self.conn.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "tracks": one("SELECT COUNT(*) FROM tracks"),
            "untagged": one("SELECT COUNT(*) FROM tracks WHERE song_id IS NULL"),
            "pending_transcripts": len(self.tracks_needing_transcript()),
            "auto_tagged": one(
                "SELECT COUNT(*) FROM tracks t JOIN track_auto_tags a"
                " ON a.track_id = t.id AND a.song_id = t.song_id"
            ),
            "last_transcribed_at": one("SELECT MAX(created_at) FROM track_transcripts"),
        }

    def delete_track(self, track_id: int):
        """Delete a track by ID."""
        self.conn.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
        self.conn.commit()

    def update_track(self, track_id: int, **kwargs):
        """Update arbitrary columns on a track. Valid keys: track_number, start_sec,
        end_sec, duration_sec, audio_path, song_id, notes."""
        allowed = {
            "track_number",
            "start_sec",
            "end_sec",
            "duration_sec",
            "audio_path",
            "song_id",
            "notes",
        }
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if not updates:
            return
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [track_id]
        self.conn.execute(f"UPDATE tracks SET {set_clause} WHERE id = ?", values)
        self.conn.commit()

    # --- Share links ---

    @staticmethod
    def _expiry_sql(days: int | None) -> tuple[str, tuple]:
        """SQL expression (+ params) for an expiry `days` from now; NULL = never."""
        if days is None:
            return "NULL", ()
        return "datetime('now', ?)", (f"+{int(days)} days",)

    def get_share(self, kind: str, target_id: int, group_id: int | None = None) -> ShareLink | None:
        """The link for a target (expired or not). Song links are per band."""
        col = SHARE_KINDS[kind]
        sql = f"SELECT * FROM share_links WHERE {col} = ?"
        params: tuple = (target_id,)
        if kind == "song":
            sql += " AND group_id IS ?"
            params += (group_id,)
        row = self.conn.execute(sql, params).fetchone()
        return ShareLink(**row) if row else None

    def create_share(
        self,
        kind: str,
        target_id: int,
        group_id: int | None,
        created_by: int | None,
        expires_in_days: int | None = None,
    ) -> ShareLink:
        """Create a share link for a target, or return its current one if it hasn't
        expired. An expired link is replaced by a new one with a new token, so the
        old URL stays dead."""
        import secrets

        existing = self.get_share(kind, target_id, group_id)
        if existing and not share_expired(existing):
            return existing
        if existing:
            self.delete_share(existing.id)
        col = SHARE_KINDS[kind]
        expiry, expiry_params = self._expiry_sql(expires_in_days)
        for _ in range(2):  # retry once on a (practically impossible) token collision
            token = secrets.token_urlsafe(16)
            try:
                cur = self.conn.execute(
                    f"INSERT INTO share_links (token, kind, {col}, group_id, created_by,"
                    f" expires_at) VALUES (?, ?, ?, ?, ?, {expiry})",
                    (token, kind, target_id, group_id, created_by, *expiry_params),
                )
                self.conn.commit()
                return self.get_share_by_id(cur.lastrowid)
            except sqlite3.IntegrityError:
                self.conn.rollback()
                if self.get_share(kind, target_id, group_id):
                    return self.get_share(kind, target_id, group_id)
        raise RuntimeError("Could not create a share link")

    def get_share_by_id(self, share_id: int) -> ShareLink | None:
        row = self.conn.execute("SELECT * FROM share_links WHERE id = ?", (share_id,)).fetchone()
        return ShareLink(**row) if row else None

    def get_share_link_by_token(self, token: str) -> ShareLink | None:
        """The link with this token, expired or not (callers check `share_expired`)."""
        row = self.conn.execute("SELECT * FROM share_links WHERE token = ?", (token,)).fetchone()
        return ShareLink(**row) if row else None

    def set_share_expiry(self, share_id: int, expires_in_days: int | None):
        """Set a link to expire `expires_in_days` from now (None = never)."""
        expiry, params = self._expiry_sql(expires_in_days)
        self.conn.execute(
            f"UPDATE share_links SET expires_at = {expiry} WHERE id = ?", (*params, share_id)
        )
        self.conn.commit()

    def delete_share(self, share_id: int):
        self.conn.execute("DELETE FROM share_links WHERE id = ?", (share_id,))
        self.conn.commit()

    def list_shares(
        self, created_by: int | None = None, group_ids: list[int] | None = None
    ) -> list[dict]:
        """Share links made by `created_by` or belonging to one of `group_ids`
        (both None = every link), newest first, with what each one points at."""
        where, params = [], []
        if created_by is not None:
            where.append("l.created_by = ?")
            params.append(created_by)
        if group_ids:
            where.append(f"l.group_id IN ({','.join('?' * len(group_ids))})")
            params.extend(group_ids)
        if created_by is not None or group_ids is not None:
            clause = " WHERE " + (" OR ".join(where) if where else "0")
        else:
            clause = ""
        rows = self.conn.execute(
            f"""SELECT l.*, g.name AS group_name, u.name AS created_by_name,
                   CASE l.kind
                     WHEN 'track' THEN COALESCE(ts.name, 'Track ' || t.track_number)
                     WHEN 'session' THEN s.name
                     WHEN 'setlist' THEN sl.name
                     WHEN 'song' THEN so.name
                   END AS title,
                   CASE l.kind
                     WHEN 'track' THEN ss.name
                     WHEN 'session' THEN s.date
                     WHEN 'setlist' THEN sl.date
                     WHEN 'song' THEN so.artist
                   END AS subtitle,
                   CASE l.kind WHEN 'track' THEN t.session_id END AS track_session_id,
                   (l.expires_at IS NOT NULL AND l.expires_at <= datetime('now')) AS expired
                FROM share_links l
                LEFT JOIN groups g ON g.id = l.group_id
                LEFT JOIN users u ON u.id = l.created_by
                LEFT JOIN tracks t ON t.id = l.track_id
                LEFT JOIN songs ts ON ts.id = t.song_id
                LEFT JOIN sessions ss ON ss.id = t.session_id
                LEFT JOIN sessions s ON s.id = l.session_id
                LEFT JOIN setlists sl ON sl.id = l.setlist_id
                LEFT JOIN songs so ON so.id = l.song_id
                {clause}
                ORDER BY l.created_at DESC, l.id DESC""",
            params,
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["expired"] = bool(d["expired"])
            d["target_id"] = d[SHARE_KINDS[d["kind"]]]
            out.append(d)
        return out

    def create_share_link(
        self, track_id: int, created_by: int | None, expires_in_days: int | None = None
    ) -> ShareLink:
        """Share a track (its band is looked up from its recording)."""
        track = self.get_track(track_id)
        session = self.get_session(track.session_id) if track else None
        return self.create_share(
            "track", track_id, session.group_id if session else None, created_by, expires_in_days
        )

    # --- Invite tokens ---

    def create_invite_token(self, user_id: int, expires_hours: int = 168) -> str:
        """Create an invite token for a user. Returns the token string."""
        import secrets
        from datetime import datetime, timedelta, timezone

        token = secrets.token_urlsafe(32)
        expires_at = (datetime.now(timezone.utc) + timedelta(hours=expires_hours)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        self.conn.execute(
            "INSERT INTO invite_tokens (token, user_id, expires_at) VALUES (?, ?, ?)",
            (token, user_id, expires_at),
        )
        self.conn.commit()
        return token

    def get_invite_token(self, token: str) -> InviteToken | None:
        """Get an invite token record. Returns None if not found."""
        row = self.conn.execute("SELECT * FROM invite_tokens WHERE token = ?", (token,)).fetchone()
        return InviteToken(**row) if row else None

    def consume_invite_token(self, token: str):
        """Mark a token as used."""
        self.conn.execute(
            "UPDATE invite_tokens SET used_at = datetime('now') WHERE token = ?",
            (token,),
        )
        self.conn.commit()

    def delete_invite_tokens_for_user(self, user_id: int):
        """Delete all invite tokens for a user (used when resending invites)."""
        self.conn.execute("DELETE FROM invite_tokens WHERE user_id = ?", (user_id,))
        self.conn.commit()

    # --- Password reset tokens ---

    def create_password_reset_token(self, user_id: int, expires_hours: int = 1) -> str:
        """Create a password reset token for a user. Returns the token string."""
        import secrets
        from datetime import datetime, timedelta, timezone

        # Delete any existing tokens for this user
        self.conn.execute("DELETE FROM password_reset_tokens WHERE user_id = ?", (user_id,))
        token = secrets.token_urlsafe(32)
        expires_at = (datetime.now(timezone.utc) + timedelta(hours=expires_hours)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        self.conn.execute(
            "INSERT INTO password_reset_tokens (token, user_id, expires_at) VALUES (?, ?, ?)",
            (token, user_id, expires_at),
        )
        self.conn.commit()
        return token

    def get_password_reset_token(self, token: str) -> PasswordResetToken | None:
        """Get a password reset token record. Returns None if not found."""
        row = self.conn.execute(
            "SELECT * FROM password_reset_tokens WHERE token = ?", (token,)
        ).fetchone()
        return PasswordResetToken(**row) if row else None

    def consume_password_reset_token(self, token: str):
        """Mark a password reset token as used."""
        self.conn.execute(
            "UPDATE password_reset_tokens SET used_at = datetime('now') WHERE token = ?",
            (token,),
        )
        self.conn.commit()

    # --- Songs ---
    #
    # Songs are a shared catalog. `group_songs` records which groups play each
    # song (with per-group notes); a user sees a song if any of their groups is
    # linked to it. `songs.group_id` is the song's home group, which is always
    # linked too. Song names are unique per group (case-insensitive) across links.

    @staticmethod
    def _in(ids: list[int]) -> str:
        return ",".join("?" for _ in ids)

    def _link(self, song_id: int, group_id: int):
        self.conn.execute(
            "INSERT OR IGNORE INTO group_songs (group_id, song_id) VALUES (?, ?)",
            (group_id, song_id),
        )

    def find_song_in_groups(self, name: str, group_ids: list[int]) -> int | None:
        """Id of a song with this name (case-insensitive) played by any of
        `group_ids`, preferring the first group listed."""
        for gid in group_ids:
            row = self.conn.execute(
                """SELECT s.id FROM songs s JOIN group_songs gs ON gs.song_id = s.id
                   WHERE gs.group_id = ? AND s.name = ? COLLATE NOCASE
                   ORDER BY s.id LIMIT 1""",
                (gid, name.strip()),
            ).fetchone()
            if row:
                return row["id"]
        return None

    def _get_or_create_song(
        self,
        name: str,
        group_id: int,
        created_by: int | None = None,
        visible_group_ids: list[int] | None = None,
    ) -> int:
        """Return the song `group_id` plays with this name; else link a same-named
        song from `visible_group_ids`; else create a new song homed in `group_id`."""
        name = name.strip()
        existing = self.find_song_in_groups(name, [group_id])
        if existing:
            return existing
        others = [g for g in (visible_group_ids or []) if g != group_id]
        shared = self.find_song_in_groups(name, others) if others else None
        if shared:
            self._link(shared, group_id)
            self.conn.commit()
            return shared
        cur = self.conn.execute(
            "INSERT INTO songs (name, group_id, created_by) VALUES (?, ?, ?)",
            (name, group_id, created_by),
        )
        self._link(cur.lastrowid, group_id)
        self.conn.commit()
        return cur.lastrowid

    def song_exists_in_group(self, name: str, group_id: int) -> bool:
        return self.find_song_in_groups(name, [group_id]) is not None

    def _song_query(self, where: str, params: list, group_ids: list[int] | None) -> list:
        """Songs with take counts/dates limited to sessions in `group_ids` (all if None)."""
        take_filter = ""
        take_params: list = []
        if group_ids is not None:
            take_filter = (
                f" AND t.session_id IN (SELECT id FROM sessions WHERE group_id IN"
                f" ({self._in(group_ids)}))"
            )
            take_params = list(group_ids)
        sql = f"""SELECT s.id, s.group_id, s.name, s.artist, s.sheet, s.notes,
                      COUNT(t.id) as take_count,
                      MIN(ses.date) as first_date, MAX(ses.date) as last_date,
                      s.created_by, s.updated_by, s.updated_at,
                      s.background, s.background_sources, s.created_at, s.tab, s.tab_source,
                      s.score_path
               FROM songs s
               LEFT JOIN tracks t ON t.song_id = s.id{take_filter}
               LEFT JOIN sessions ses ON t.session_id = ses.id
               WHERE {where}
               GROUP BY s.id ORDER BY s.name"""
        return self.conn.execute(sql, take_params + params).fetchall()

    def list_songs(self, group_ids: list[int] | None = None) -> list[Song]:
        """Songs played by any of `group_ids` (all songs if None)."""
        if group_ids is not None and not group_ids:
            return []
        if group_ids is None:
            rows = self._song_query("1 = 1", [], None)
        else:
            rows = self._song_query(
                f"s.id IN (SELECT song_id FROM group_songs WHERE group_id IN"
                f" ({self._in(group_ids)}))",
                list(group_ids),
                group_ids,
            )
        return [Song(**row) for row in rows]

    def get_song(self, song_id: int, group_ids: list[int] | None = None) -> Song | None:
        """A song by id. Take counts/dates cover sessions in `group_ids` (all if None)."""
        rows = self._song_query("s.id = ?", [song_id], group_ids)
        return Song(**rows[0]) if rows else None

    def get_song_groups(self, song_id: int) -> list[dict]:
        """Groups that play a song: [{id, name, notes}], home group first."""
        rows = self.conn.execute(
            """SELECT g.id, g.name, gs.notes FROM group_songs gs
               JOIN groups g ON g.id = gs.group_id
               JOIN songs s ON s.id = gs.song_id
               WHERE gs.song_id = ?
               ORDER BY (g.id = s.group_id) DESC, g.name""",
            (song_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def link_song_to_group(self, song_id: int, group_id: int):
        """Mark that `group_id` also plays this song.

        Raises ValueError if that group already plays a different song with the
        same name (merge them instead)."""
        song = self.conn.execute("SELECT name FROM songs WHERE id = ?", (song_id,)).fetchone()
        if not song:
            raise ValueError("Song not found")
        other = self.find_song_in_groups(song["name"], [group_id])
        if other and other != song_id:
            raise ValueError(f"That group already has a song named '{song['name']}'")
        self._link(song_id, group_id)
        self.conn.commit()

    def unlink_song_from_group(self, song_id: int, group_id: int):
        """Stop listing a song for a group. Its recorded takes are kept.

        Raises ValueError if it's the song's only group (delete the song instead)."""
        groups = [g["id"] for g in self.get_song_groups(song_id)]
        if group_id not in groups:
            return
        if len(groups) == 1:
            raise ValueError("A song must belong to at least one group")
        self.conn.execute(
            "DELETE FROM group_songs WHERE song_id = ? AND group_id = ?", (song_id, group_id)
        )
        new_home = next(g for g in groups if g != group_id)
        self.conn.execute(
            "UPDATE songs SET group_id = ? WHERE id = ? AND group_id = ?",
            (new_home, song_id, group_id),
        )
        self.conn.commit()

    def set_group_song_notes(self, song_id: int, group_id: int, notes: str):
        self.conn.execute(
            "UPDATE group_songs SET notes = ? WHERE song_id = ? AND group_id = ?",
            (notes, song_id, group_id),
        )
        self.conn.commit()

    def update_song_details(
        self,
        song_id: int,
        sheet: str,
        notes: str,
        artist: str = "",
        updated_by: int | None = None,
    ):
        self.conn.execute(
            "UPDATE songs SET artist = ?, sheet = ?, notes = ?,"
            " updated_by = ?, updated_at = datetime('now')"
            " WHERE id = ?",
            (artist, sheet, notes, updated_by, song_id),
        )
        self.conn.commit()

    def set_song_tab(
        self,
        song_id: int,
        tab: str,
        updated_by: int | None = None,
        source: str | None = None,
    ):
        """Set a song's tab. `source` (where it came from) is left as it is when
        None, and always cleared with the tab."""
        if not tab.strip():
            source = ""
        self.conn.execute(
            """UPDATE songs SET tab = ?, tab_source = COALESCE(?, tab_source),
                      updated_by = ?, updated_at = datetime('now') WHERE id = ?""",
            (tab, source, updated_by, song_id),
        )
        self.conn.commit()

    # --- Tabs marked as bad ---

    @staticmethod
    def tab_source_key(source: str) -> str:
        """A tab source reduced to what identifies it: a URL without scheme,
        query or trailing slash; otherwise the text, lower-cased."""
        s = source.strip().lower()
        s = re.sub(r"^https?://(www\.)?", "", s)
        return re.sub(r"\s+", " ", s.split("?")[0].split("#")[0].rstrip("/"))

    def flag_song_tab(
        self, song_id: int, reason: str, remove: bool, flagged_by: int | None = None
    ) -> int:
        """Record a song's tab as bad; with `remove`, take it off the song.
        An open flag that left the tab in place is replaced."""
        with self.conn:
            self.conn.execute(
                "DELETE FROM tab_flags WHERE song_id = ? AND resolved_at IS NULL AND removed = 0",
                (song_id,),
            )
            cur = self.conn.execute(
                """INSERT INTO tab_flags (song_id, tab, source, reason, removed, flagged_by)
                   SELECT id, tab, tab_source, ?, ?, ? FROM songs WHERE id = ?""",
                (reason, int(remove), flagged_by, song_id),
            )
            if remove:
                self.conn.execute(
                    """UPDATE songs SET tab = '', tab_source = '', updated_by = ?,
                              updated_at = datetime('now') WHERE id = ?""",
                    (flagged_by, song_id),
                )
        return cur.lastrowid

    def list_tab_flags(self, include_resolved: bool = False) -> list[dict]:
        """Flagged tabs with their song, oldest first; open ones only by default."""
        rows = self.conn.execute(
            f"""SELECT f.id, f.song_id, s.name AS song_name, s.artist AS song_artist,
                       f.reason, f.removed, f.tab, f.source, f.created_at, f.resolved_at,
                       u.name AS flagged_by_name
                FROM tab_flags f
                JOIN songs s ON s.id = f.song_id
                LEFT JOIN users u ON u.id = f.flagged_by
                {"" if include_resolved else "WHERE f.resolved_at IS NULL"}
                ORDER BY f.id"""
        ).fetchall()
        return [{**dict(r), "removed": bool(r["removed"])} for r in rows]

    def get_tab_flag(self, flag_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM tab_flags WHERE id = ?", (flag_id,)).fetchone()
        return dict(row) if row else None

    def open_tab_flag(self, song_id: int) -> dict | None:
        """The newest flag on a song's tab that the routine hasn't handled yet."""
        row = self.conn.execute(
            """SELECT * FROM tab_flags WHERE song_id = ? AND resolved_at IS NULL
               ORDER BY id DESC LIMIT 1""",
            (song_id,),
        ).fetchone()
        return dict(row) if row else None

    def open_tab_flag_reasons(self) -> dict[int, str]:
        """song_id -> reason of its open flag, for every song that has one."""
        rows = self.conn.execute(
            "SELECT song_id, reason FROM tab_flags WHERE resolved_at IS NULL ORDER BY id"
        ).fetchall()
        return {r["song_id"]: r["reason"] for r in rows}

    def resolve_tab_flag(self, flag_id: int):
        self.conn.execute(
            """UPDATE tab_flags SET resolved_at = datetime('now')
               WHERE id = ? AND resolved_at IS NULL""",
            (flag_id,),
        )
        self.conn.commit()

    def resolve_tab_flags(self, song_id: int):
        """Close every open flag on a song's tab (someone replaced or fixed it by hand)."""
        self.conn.execute(
            """UPDATE tab_flags SET resolved_at = datetime('now')
               WHERE song_id = ? AND resolved_at IS NULL""",
            (song_id,),
        )
        self.conn.commit()

    def is_tab_source_flagged(self, song_id: int, source: str) -> bool:
        """Was a tab from this source taken off this song as bad?"""
        key = self.tab_source_key(source)
        if not key:
            return False
        rows = self.conn.execute(
            "SELECT source FROM tab_flags WHERE song_id = ? AND removed = 1 AND source != ''",
            (song_id,),
        ).fetchall()
        return any(self.tab_source_key(r["source"]) == key for r in rows)

    def set_song_score(self, song_id: int, score_path: str | None, updated_by: int | None = None):
        """Set (or clear, with None) the storage key of a song's notated score."""
        self.conn.execute(
            "UPDATE songs SET score_path = ?, updated_by = ?, updated_at = datetime('now')"
            " WHERE id = ?",
            (score_path, updated_by, song_id),
        )
        self.conn.commit()

    def score_paths(self) -> set[str]:
        """Storage keys of every song's notated score."""
        rows = self.conn.execute(
            "SELECT score_path FROM songs WHERE score_path IS NOT NULL"
        ).fetchall()
        return {row["score_path"] for row in rows}

    def set_song_background(self, song_id: int, text: str, sources_json: str):
        """Set (or clear, with empty text) a song's "About" background."""
        self.conn.execute(
            "UPDATE songs SET background = ?, background_sources = ? WHERE id = ?",
            (text, sources_json if text else "", song_id),
        )
        self.conn.commit()

    def update_song_group(self, song_id: int, new_group_id: int):
        """Move a song's home to `new_group_id` (linking it there and unlinking the
        old home group).

        Raises ValueError if the target group already has a song with the same name.
        """
        song = self.conn.execute(
            "SELECT name, group_id FROM songs WHERE id = ?", (song_id,)
        ).fetchone()
        if not song:
            raise ValueError("Song not found")
        if song["group_id"] == new_group_id:
            return
        other = self.find_song_in_groups(song["name"], [new_group_id])
        if other and other != song_id:
            raise ValueError(f"A song named '{song['name']}' already exists in that group")
        old_group = song["group_id"]
        self._link(song_id, new_group_id)
        self.conn.execute("UPDATE songs SET group_id = ? WHERE id = ?", (new_group_id, song_id))
        self.conn.execute(
            "DELETE FROM group_songs WHERE song_id = ? AND group_id = ?", (song_id, old_group)
        )
        self.conn.commit()

    def get_tracks_for_song(self, song_id: int, group_ids: list[int] | None = None) -> list[dict]:
        """Tracks tagged with a song (in sessions of `group_ids`, or all): studio
        recordings first, then newest first."""
        group_filter = ""
        params: list = [song_id]
        if group_ids is not None:
            if not group_ids:
                return []
            group_filter = f" AND ses.group_id IN ({self._in(group_ids)})"
            params += list(group_ids)
        rows = self.conn.execute(
            f"""SELECT t.id, t.session_id, t.track_number,
                      t.start_sec, t.end_sec, t.duration_sec,
                      t.audio_path, t.notes,
                      ses.date as session_date, ses.source_file,
                      ses.name as session_name, ses.kind as session_kind
               FROM tracks t
               JOIN sessions ses ON t.session_id = ses.id
               WHERE t.song_id = ?{group_filter}
               ORDER BY (ses.kind = 'studio') DESC, ses.date DESC, t.track_number""",
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def delete_song(self, song_id: int):
        """Delete a song. Tracks referencing it will have song_id set to NULL."""
        self.conn.execute("DELETE FROM songs WHERE id = ?", (song_id,))
        self.conn.commit()

    def rename_song(self, song_id: int, new_name: str, updated_by: int | None = None):
        """Rename a song. Raises ValueError if a group that plays it already has
        another song with that name."""
        groups = [g["id"] for g in self.get_song_groups(song_id)]
        if (
            not groups
            and not self.conn.execute("SELECT 1 FROM songs WHERE id = ?", (song_id,)).fetchone()
        ):
            raise ValueError(f"Song {song_id} not found")
        for gid in groups:
            other = self.find_song_in_groups(new_name, [gid])
            if other and other != song_id:
                raise ValueError(f"Song '{new_name}' already exists")
        self.conn.execute(
            "UPDATE songs SET name = ?, updated_by = ?, updated_at = datetime('now') WHERE id = ?",
            (new_name, updated_by, song_id),
        )
        self.conn.commit()

    def merge_songs(self, keep_id: int, merge_id: int):
        """Fold song `merge_id` into `keep_id`: takes, setlist entries and group
        links move over; the kept song's artist/chart/notes/score win unless empty.
        `merge_id` is deleted."""
        if keep_id == merge_id:
            raise ValueError("Cannot merge a song into itself")
        keep = self.conn.execute("SELECT * FROM songs WHERE id = ?", (keep_id,)).fetchone()
        merge = self.conn.execute("SELECT * FROM songs WHERE id = ?", (merge_id,)).fetchone()
        if not keep or not merge:
            raise ValueError("Song not found")
        with self.conn:
            self.conn.execute(
                "UPDATE tracks SET song_id = ? WHERE song_id = ?", (keep_id, merge_id)
            )
            self.conn.execute(
                "UPDATE setlist_songs SET song_id = ? WHERE song_id = ?", (keep_id, merge_id)
            )
            self.conn.execute(
                "UPDATE song_links SET song_id = ? WHERE song_id = ?", (keep_id, merge_id)
            )
            self.conn.execute(
                "UPDATE video_flags SET song_id = ? WHERE song_id = ?", (keep_id, merge_id)
            )
            self.conn.execute(
                "UPDATE tab_flags SET song_id = ? WHERE song_id = ?", (keep_id, merge_id)
            )
            # Song share links follow the song (a band's link to the kept song wins)
            self.conn.execute(
                "UPDATE OR IGNORE share_links SET song_id = ? WHERE song_id = ?",
                (keep_id, merge_id),
            )
            # The kept song's own misses stay; ones for a kind it now has go.
            self.conn.execute(
                "UPDATE OR IGNORE video_misses SET song_id = ? WHERE song_id = ?",
                (keep_id, merge_id),
            )
            self.conn.execute(
                """DELETE FROM video_misses WHERE song_id = ? AND kind IN
                     (SELECT kind FROM song_links WHERE song_id = ?)""",
                (keep_id, keep_id),
            )
            self.conn.execute(
                """INSERT INTO song_activity (user_id, song_id, last_opened_at, last_performed_at)
                   SELECT user_id, ?, last_opened_at, last_performed_at
                   FROM song_activity WHERE song_id = ?
                   ON CONFLICT(user_id, song_id) DO UPDATE SET
                     last_opened_at = MAX(COALESCE(last_opened_at, ''),
                                          COALESCE(excluded.last_opened_at, '')),
                     last_performed_at = MAX(COALESCE(last_performed_at, ''),
                                             COALESCE(excluded.last_performed_at, ''))""",
                (keep_id, merge_id),
            )
            for link in self.conn.execute(
                "SELECT group_id, notes FROM group_songs WHERE song_id = ?", (merge_id,)
            ).fetchall():
                # The merged song's notes were band-specific: carry them to that band
                notes = link["notes"] or merge["notes"]
                self.conn.execute(
                    "INSERT OR IGNORE INTO group_songs (group_id, song_id, notes) VALUES (?, ?, ?)",
                    (link["group_id"], keep_id, notes),
                )
                if notes:
                    self.conn.execute(
                        "UPDATE group_songs SET notes = ? WHERE group_id = ? AND song_id = ?"
                        " AND notes = ''",
                        (notes, link["group_id"], keep_id),
                    )
            self.conn.execute(
                """UPDATE songs SET
                       artist = CASE WHEN artist = '' THEN ? ELSE artist END,
                       sheet = CASE WHEN sheet = '' THEN ? ELSE sheet END,
                       tab_source = CASE WHEN tab = '' THEN ? ELSE tab_source END,
                       tab = CASE WHEN tab = '' THEN ? ELSE tab END,
                       score_path = COALESCE(score_path, ?),
                       background_sources = CASE WHEN background = ''
                                            THEN ? ELSE background_sources END,
                       background = CASE WHEN background = '' THEN ? ELSE background END,
                       updated_at = datetime('now')
                   WHERE id = ?""",
                (
                    merge["artist"],
                    merge["sheet"],
                    merge["tab_source"],
                    merge["tab"],
                    merge["score_path"],
                    merge["background_sources"],
                    merge["background"],
                    keep_id,
                ),
            )
            self.conn.execute("DELETE FROM songs WHERE id = ?", (merge_id,))

    # --- Song links (reference videos) ---

    def add_song_link(
        self, song_id: int, kind: str, url: str, title: str = "", created_by: int | None = None
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO song_links (song_id, kind, url, title, created_by) VALUES (?, ?, ?, ?, ?)",
            (song_id, kind, url, title, created_by),
        )
        self.conn.execute(
            "DELETE FROM video_misses WHERE song_id = ? AND kind = ?", (song_id, kind)
        )
        self.conn.commit()
        return cur.lastrowid

    def list_song_links(self, song_id: int) -> list[dict]:
        rows = self.conn.execute(
            """SELECT id, song_id, kind, url, title, created_by, created_at
               FROM song_links WHERE song_id = ?
               ORDER BY CASE kind WHEN 'lesson' THEN 0 WHEN 'backing_track' THEN 1 ELSE 2 END,
                        id""",
            (song_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_song_link(self, link_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM song_links WHERE id = ?", (link_id,)).fetchone()
        return dict(row) if row else None

    def delete_song_link(self, link_id: int):
        self.conn.execute("DELETE FROM song_links WHERE id = ?", (link_id,))
        self.conn.commit()

    # --- Videos marked as bad ---

    def flag_song_link(
        self, link_id: int, video_key: str, reason: str, flagged_by: int | None = None
    ) -> int:
        """Move a link out of song_links into video_flags, for the curation
        routine to replace."""
        with self.conn:
            cur = self.conn.execute(
                """INSERT INTO video_flags
                     (song_id, kind, url, title, video_key, reason, flagged_by)
                   SELECT song_id, kind, url, title, ?, ?, ? FROM song_links WHERE id = ?""",
                (video_key, reason, flagged_by, link_id),
            )
            self.conn.execute("DELETE FROM song_links WHERE id = ?", (link_id,))
        return cur.lastrowid

    def list_video_flags(self, include_resolved: bool = False) -> list[dict]:
        """Flagged videos with their song, oldest first; open ones only by default."""
        rows = self.conn.execute(
            f"""SELECT f.id, f.song_id, s.name AS song_name, s.artist AS song_artist,
                       f.kind, f.url, f.title, f.reason, f.created_at, f.resolved_at,
                       u.name AS flagged_by_name
                FROM video_flags f
                JOIN songs s ON s.id = f.song_id
                LEFT JOIN users u ON u.id = f.flagged_by
                {"" if include_resolved else "WHERE f.resolved_at IS NULL"}
                ORDER BY f.id"""
        ).fetchall()
        return [dict(r) for r in rows]

    def get_video_flag(self, flag_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM video_flags WHERE id = ?", (flag_id,)).fetchone()
        return dict(row) if row else None

    def resolve_video_flag(self, flag_id: int):
        self.conn.execute(
            """UPDATE video_flags SET resolved_at = datetime('now')
               WHERE id = ? AND resolved_at IS NULL""",
            (flag_id,),
        )
        self.conn.commit()

    def is_video_flagged(self, song_id: int, video_key: str) -> bool:
        return bool(
            self.conn.execute(
                "SELECT 1 FROM video_flags WHERE song_id = ? AND video_key = ? LIMIT 1",
                (song_id, video_key),
            ).fetchone()
        )

    def clear_video_flags(self, song_id: int, video_key: str):
        self.conn.execute(
            "DELETE FROM video_flags WHERE song_id = ? AND video_key = ?", (song_id, video_key)
        )
        self.conn.commit()

    # --- Videos the curation routine couldn't find ---

    VIDEO_MISS_DAYS = 30

    def set_video_miss(self, song_id: int, kind: str, reason: str = "not_found"):
        self.conn.execute(
            """INSERT INTO video_misses (song_id, kind, reason) VALUES (?, ?, ?)
               ON CONFLICT(song_id, kind) DO UPDATE SET
                 reason = excluded.reason, created_at = datetime('now')""",
            (song_id, kind, reason),
        )
        self.conn.commit()

    def list_video_misses(self) -> list[dict]:
        """The (song, kind) pairs not worth searching for right now: every
        'not_applicable' one and 'not_found' ones from the last VIDEO_MISS_DAYS."""
        rows = self.conn.execute(
            """SELECT song_id, kind, reason, created_at FROM video_misses
               WHERE reason = 'not_applicable' OR created_at >= datetime('now', ?)
               ORDER BY song_id, kind""",
            (f"-{self.VIDEO_MISS_DAYS} days",),
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_video_miss(self, song_id: int, kind: str):
        self.conn.execute(
            "DELETE FROM video_misses WHERE song_id = ? AND kind = ?", (song_id, kind)
        )
        self.conn.commit()

    # --- Per-user song activity ---

    _ACTIVITY_COLUMNS = {"opened": "last_opened_at", "performed": "last_performed_at"}

    def record_song_activity(self, user_id: int, song_id: int, event: str):
        """Stamp `event` ("opened" or "performed") for this user and song as now."""
        col = self._ACTIVITY_COLUMNS[event]
        self.conn.execute(
            f"""INSERT INTO song_activity (user_id, song_id, {col})
                VALUES (?, ?, datetime('now'))
                ON CONFLICT(user_id, song_id) DO UPDATE SET {col} = datetime('now')""",
            (user_id, song_id),
        )
        self.conn.commit()

    def get_song_activity(self, user_id: int) -> dict[int, dict]:
        """{song_id: {last_opened_at, last_performed_at}} for one user."""
        rows = self.conn.execute(
            "SELECT song_id, last_opened_at, last_performed_at FROM song_activity"
            " WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        return {
            r["song_id"]: {
                "last_opened_at": r["last_opened_at"] or None,
                "last_performed_at": r["last_performed_at"] or None,
            }
            for r in rows
        }

    # --- Jobs ---

    def create_job(
        self, job_id: str, group_id: int, job_type: str = "upload", session_id: int | None = None
    ) -> Job:
        self.conn.execute(
            "INSERT INTO jobs (id, type, group_id, session_id) VALUES (?, ?, ?, ?)",
            (job_id, job_type, group_id, session_id),
        )
        self.conn.commit()
        return self.get_job(job_id)

    def get_job(self, job_id: str) -> Job | None:
        row = self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            return None
        return Job(**row)

    def update_job_progress(self, job_id: str, progress: str, detail: dict | None = None):
        """Set the job's progress text and, optionally, structured progress.

        `detail` is merged into what earlier steps stored (so e.g. the detected
        segments stay while tracks are exported); a key set to None is removed.
        The first call with a detail stamps `started_at` (epoch seconds), which
        is when the work itself began rather than when the job row was created.
        """
        if detail is None:
            self.conn.execute(
                "UPDATE jobs SET status = 'processing', progress = ?,"
                " updated_at = datetime('now') WHERE id = ?",
                (progress, job_id),
            )
            self.conn.commit()
            return
        row = self.conn.execute("SELECT detail FROM jobs WHERE id = ?", (job_id,)).fetchone()
        try:
            merged = json.loads(row["detail"]) if row and row["detail"] else {}
        except ValueError:
            merged = {}
        merged.setdefault("started_at", time.time())
        for key, value in detail.items():
            if value is None:
                merged.pop(key, None)
            else:
                merged[key] = value
        self.conn.execute(
            "UPDATE jobs SET status = 'processing', progress = ?, detail = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (progress, json.dumps(merged), job_id),
        )
        self.conn.commit()

    def complete_job(self, job_id: str, session_id: int):
        self.conn.execute(
            "UPDATE jobs SET status = 'completed', session_id = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (session_id, job_id),
        )
        self.conn.commit()

    def fail_interrupted_jobs(self, stale_pending_hours: int = 2) -> int:
        """Fail jobs a previous server process left unfinished.

        'processing' jobs can't still be running after a restart. 'pending' jobs are
        only failed once stale: a presigned upload stays pending while the browser
        uploads straight to storage, which a restart doesn't interrupt.
        """
        cur = self.conn.execute(
            "UPDATE jobs SET status = 'failed',"
            " error = 'Interrupted by a server restart. Re-split the recording to try again.',"
            " updated_at = datetime('now')"
            " WHERE status = 'processing'"
            " OR (status = 'pending' AND created_at < datetime('now', ?))",
            (f"-{stale_pending_hours} hours",),
        )
        self.conn.commit()
        return cur.rowcount

    def fail_job(self, job_id: str, error: str):
        self.conn.execute(
            "UPDATE jobs SET status = 'failed', error = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (error, job_id),
        )
        self.conn.commit()

    def update_job_status(self, job_id: str, status: str):
        self.conn.execute(
            "UPDATE jobs SET status = ?, updated_at = datetime('now') WHERE id = ?",
            (status, job_id),
        )
        self.conn.commit()

    # --- Setlists ---

    def create_setlist(
        self,
        name: str,
        group_id: int,
        date: str | None = None,
        notes: str = "",
        created_by: int | None = None,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO setlists (name, group_id, date, notes, created_by) VALUES (?, ?, ?, ?, ?)",
            (name, group_id, date, notes, created_by),
        )
        self.conn.commit()
        return cur.lastrowid

    def get_setlist(self, setlist_id: int) -> Setlist | None:
        row = self.conn.execute(
            """SELECT sl.*,
                      COUNT(ss.id) as song_count
               FROM setlists sl
               LEFT JOIN setlist_songs ss ON ss.setlist_id = sl.id
               WHERE sl.id = ?
               GROUP BY sl.id""",
            (setlist_id,),
        ).fetchone()
        if not row:
            return None
        return Setlist(**row)

    def setlist_exists_in_group(self, name: str, group_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM setlists WHERE name = ? AND group_id = ?",
            (name, group_id),
        ).fetchone()
        return row is not None

    def list_setlists(self, group_ids: list[int] | None = None) -> list[Setlist]:
        if group_ids is not None and not group_ids:
            return []
        base = """SELECT sl.*,
                      COUNT(ss.id) as song_count
               FROM setlists sl
               LEFT JOIN setlist_songs ss ON ss.setlist_id = sl.id"""
        if group_ids is not None:
            placeholders = ",".join("?" for _ in group_ids)
            base += f" WHERE sl.group_id IN ({placeholders})"
            base += " GROUP BY sl.id ORDER BY sl.date DESC, sl.name"
            rows = self.conn.execute(base, group_ids).fetchall()
        else:
            base += " GROUP BY sl.id ORDER BY sl.date DESC, sl.name"
            rows = self.conn.execute(base).fetchall()
        return [Setlist(**row) for row in rows]

    def update_setlist_name(self, setlist_id: int, name: str, updated_by: int | None = None):
        """Rename a setlist. Raises ValueError if name already exists in the same group."""
        sl = self.conn.execute(
            "SELECT group_id FROM setlists WHERE id = ?", (setlist_id,)
        ).fetchone()
        if not sl:
            raise ValueError(f"Setlist {setlist_id} not found")
        existing = self.conn.execute(
            "SELECT id FROM setlists WHERE name = ? AND group_id = ? AND id != ?",
            (name, sl["group_id"], setlist_id),
        ).fetchone()
        if existing:
            raise ValueError(f"Setlist '{name}' already exists")
        self.conn.execute(
            "UPDATE setlists SET name = ?, updated_by = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (name, updated_by, setlist_id),
        )
        self.conn.commit()

    def update_setlist_date(self, setlist_id: int, date: str | None, updated_by: int | None = None):
        self.conn.execute(
            "UPDATE setlists SET date = ?, updated_by = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (date, updated_by, setlist_id),
        )
        self.conn.commit()

    def update_setlist_notes(self, setlist_id: int, notes: str, updated_by: int | None = None):
        self.conn.execute(
            "UPDATE setlists SET notes = ?, updated_by = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (notes, updated_by, setlist_id),
        )
        self.conn.commit()

    def delete_setlist(self, setlist_id: int):
        """Delete a setlist. CASCADE handles the join table."""
        self.conn.execute("DELETE FROM setlists WHERE id = ?", (setlist_id,))
        self.conn.commit()

    def get_setlist_songs(self, setlist_id: int) -> list[SetlistSong]:
        rows = self.conn.execute(
            """SELECT ss.position, ss.song_id, s.name as song_name,
                      s.artist, s.sheet, ss.added_by
               FROM setlist_songs ss
               JOIN songs s ON ss.song_id = s.id
               WHERE ss.setlist_id = ?
               ORDER BY ss.position""",
            (setlist_id,),
        ).fetchall()
        return [SetlistSong(**row) for row in rows]

    def set_setlist_songs(
        self, setlist_id: int, song_ids: list[int], updated_by: int | None = None
    ):
        """Replace the full song list with sequential positions (idempotent).

        Preserves added_by for songs that remain in the list.
        """
        # Capture existing added_by values
        existing = {
            row["song_id"]: row["added_by"]
            for row in self.conn.execute(
                "SELECT song_id, added_by FROM setlist_songs WHERE setlist_id = ?",
                (setlist_id,),
            ).fetchall()
        }
        self.conn.execute("DELETE FROM setlist_songs WHERE setlist_id = ?", (setlist_id,))
        for i, song_id in enumerate(song_ids, start=1):
            added_by = existing.get(song_id, updated_by)
            self.conn.execute(
                "INSERT INTO setlist_songs (setlist_id, song_id, position, added_by)"
                " VALUES (?, ?, ?, ?)",
                (setlist_id, song_id, i, added_by),
            )
        self.conn.commit()

    def add_song_to_setlist(
        self,
        setlist_id: int,
        song_id: int,
        position: int | None = None,
        added_by: int | None = None,
    ):
        """Add a song at a given position (or append to the end)."""
        with self.conn:
            last = self.conn.execute(
                "SELECT COALESCE(MAX(position), 0) AS max_pos"
                " FROM setlist_songs WHERE setlist_id = ?",
                (setlist_id,),
            ).fetchone()["max_pos"]
            position = last + 1 if position is None else min(max(position, 1), last + 1)
            if position <= last:
                # Shift the songs at or after this position down by one. Going
                # through negative numbers keeps UNIQUE(setlist_id, position)
                # satisfied row by row, whatever order SQLite updates them in.
                self.conn.execute(
                    "UPDATE setlist_songs SET position = -(position + 1)"
                    " WHERE setlist_id = ? AND position >= ?",
                    (setlist_id, position),
                )
                self.conn.execute(
                    "UPDATE setlist_songs SET position = -position"
                    " WHERE setlist_id = ? AND position < 0",
                    (setlist_id,),
                )
            self.conn.execute(
                "INSERT INTO setlist_songs"
                " (setlist_id, song_id, position, added_by)"
                " VALUES (?, ?, ?, ?)",
                (setlist_id, song_id, position, added_by),
            )

    def remove_song_from_setlist(self, setlist_id: int, position: int):
        """Remove the song at a given position and renumber remaining songs."""
        self.conn.execute(
            "DELETE FROM setlist_songs WHERE setlist_id = ? AND position = ?",
            (setlist_id, position),
        )
        # Renumber: close the gap
        self.conn.execute(
            "UPDATE setlist_songs SET position = position - 1"
            " WHERE setlist_id = ? AND position > ?",
            (setlist_id, position),
        )
        self.conn.commit()


def _wrap_public_methods(cls) -> None:
    for name, attr in list(vars(cls).items()):
        if name.startswith("_") or name == "close" or not callable(attr):
            continue
        if isinstance(attr, (staticmethod, classmethod, property)):
            continue
        setattr(cls, name, _rollback_on_error(attr))


_wrap_public_methods(Database)
