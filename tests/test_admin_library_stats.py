"""GET /api/admin/library-stats: high-level stats on the whole song catalog."""

from jam_session_processor import api
from jam_session_processor.auth import hash_password
from tests.test_api import client  # noqa: F401

H = {"x-api-key": "test-api-key"}


def test_library_stats(client):  # noqa: F811
    db = api._db
    g1 = db.create_group("Band A")
    g2 = db.create_group("Band B")
    chart = db._get_or_create_song("Chart", g1)
    lyrics = db._get_or_create_song("Lyrics", g1)
    prog = db._get_or_create_song("Prog", g2)
    db.link_song_to_group(chart, g2)
    db.conn.execute(
        "UPDATE songs SET artist = 'X', sheet = ?, tab = 'e|--3--|' WHERE id = ?",
        ("[Verse]\nG       C\nHello there world", chart),
    )
    db.conn.execute(
        "UPDATE songs SET artist = 'X', sheet = 'Just some words', created_at = '2000-01-01'"
        " WHERE id = ?",
        (lyrics,),
    )
    db.conn.execute(
        "UPDATE songs SET sheet = 'Verse: E | G | A | E', created_at = '2000-01-01' WHERE id = ?",
        (prog,),
    )
    db.conn.commit()
    db.add_song_link(chart, "other", "https://youtu.be/abc")
    db.add_song_link(chart, "lesson", "https://youtu.be/def")
    sid = db.create_session("rec.m4a", g1)
    t1 = db.create_track(sid, 1, 0, 60, "a.m4a")
    t2 = db.create_track(sid, 2, 60, 120, "b.m4a")
    db.create_track(sid, 3, 120, 180, "c.m4a")
    db.conn.execute("UPDATE tracks SET song_id = ? WHERE id IN (?, ?)", (chart, t1, t2))
    db.conn.commit()

    resp = client.get("/api/admin/library-stats", headers=H)
    assert resp.status_code == 200
    s = resp.json()
    assert s["songs"] == 3
    assert s["artists"] == 1 and s["no_artist"] == 1
    assert s["added"] == {"30d": 1, "365d": 1}
    c = s["content"]
    assert (c["chart"], c["chords"], c["lyrics"], c["lyrics_only"]) == (3, 2, 2, 1)
    assert c["chords_only"] == 1
    assert (c["tab"], c["original"], c["lesson"], c["nothing"]) == (1, 1, 1, 0)
    r = s["recordings"]
    assert (r["recorded_songs"], r["unrecorded_songs"], r["takes"]) == (1, 2, 2)
    assert s["no_artist"] == 1
    assert (r["tracks"], r["untagged_tracks"]) == (3, 1)
    assert s["videos"] == {"original": 1, "lesson": 1, "backing_track": 0}
    assert s["most_recorded"] == [{"id": chart, "name": "Chart", "artist": "X", "takes": 2}]
    assert s["top_artists"] == [{"artist": "X", "songs": 2}]
    bands = {b["name"]: b for b in s["bands"]}
    assert bands["Band A"]["songs"] == 2 and bands["Band A"]["recorded"] == 1
    assert bands["Band B"]["songs"] == 2 and bands["Band B"]["chart"] == 2


def test_library_stats_requires_superadmin(client):  # noqa: F811
    db = api._db
    gid = db.create_group("Band")
    uid = db.create_user("me@x.com", hash_password("password"), name="Me", role="admin")
    db.assign_user_to_group(uid, gid)
    client.post("/api/auth/login", json={"email": "me@x.com", "password": "password"})
    assert client.get("/api/admin/library-stats").status_code == 403
