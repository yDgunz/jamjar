import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import { Link } from "react-router";
import { api } from "../api";
import type { LibraryStats as Stats } from "../api";

function Stat({ label, value, sub }: { label: string; value: number | string; sub?: string }) {
  return (
    <div className="rounded-lg border border-gray-800 bg-gray-900 px-3 py-2.5">
      <div className="text-xs text-gray-500">{label}</div>
      <div className="mt-0.5 text-lg font-semibold tabular-nums text-white">{value}</div>
      {sub && <div className="text-xs text-gray-500">{sub}</div>}
    </div>
  );
}

function pct(n: number, total: number): string {
  return total ? `${Math.round((n / total) * 100)}%` : "0%";
}

/** One row of "what the songs have": a label, a bar of the share of songs, the count. */
function Coverage({ label, n, total, note }: { label: string; n: number; total: number; note?: string }) {
  return (
    <div className="grid grid-cols-[7.5rem_1fr_auto] items-center gap-3 py-1.5 sm:grid-cols-[10rem_1fr_auto]">
      <div className="min-w-0">
        <div className="truncate text-sm text-gray-200">{label}</div>
        {note && <div className="truncate text-xs text-gray-500">{note}</div>}
      </div>
      <div className="h-2 rounded-full bg-gray-800">
        <div className="h-2 rounded-full bg-accent-500" style={{ width: pct(n, total) }} />
      </div>
      <div className="w-20 text-right text-sm tabular-nums text-gray-300">
        {n} <span className="text-xs text-gray-500">{pct(n, total)}</span>
      </div>
    </div>
  );
}

function Heading({ children }: { children: ReactNode }) {
  return <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-gray-500">{children}</h3>;
}

/** The whole song catalog at a glance: how many songs, and how many have charts, tabs, recordings, videos. */
export default function LibraryStats() {
  const [data, setData] = useState<Stats | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    api.adminGetLibraryStats().then(setData).catch((e) => setError(e.message));
  }, []);

  if (error) return <p className="text-sm text-red-400">{error}</p>;
  if (!data) return <p className="text-sm text-gray-500">Loading...</p>;

  const { songs: total, content: c, recordings: r } = data;
  const flags = data.open_flags.videos + data.open_flags.tabs;

  return (
    <div className="space-y-8">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label="Songs" value={total} sub={`${data.added["30d"]} added in the last 30 days`} />
        <Stat
          label="Artists"
          value={data.artists}
          sub={data.no_artist ? `${data.no_artist} songs with no artist` : "every song has one"}
        />
        <Stat label="Recorded" value={r.recorded_songs} sub={`${pct(r.recorded_songs, total)} of songs`} />
        <Stat label="Takes" value={r.takes} sub={`${r.untagged_tracks} untagged tracks`} />
      </div>

      <section>
        <Heading>What the songs have</Heading>
        <div className="rounded-lg border border-gray-800 px-3 py-1.5">
          <Coverage label="Chart" n={c.chart} total={total} note="any chords or lyrics" />
          <Coverage label="Chords" n={c.chords} total={total} />
          <Coverage
            label="Lyrics"
            n={c.lyrics}
            total={total}
            note={c.lyrics_only ? `${c.lyrics_only} with no chords` : undefined}
          />
          <Coverage label="Guitar tab" n={c.tab} total={total} />
          <Coverage label="Sheet music" n={c.score} total={total} />
          <Coverage label="About history" n={c.background} total={total} />
          <Coverage label="Original video" n={c.original} total={total} />
          <Coverage label="How-to video" n={c.lesson} total={total} />
          <Coverage label="Backing track" n={c.backing_track} total={total} />
          <Coverage label="Recorded" n={r.recorded_songs} total={total} note="at least one take" />
          <Coverage label="Nothing yet" n={c.nothing} total={total} note="no chart, tab or score" />
        </div>
        <p className="mt-2 text-xs text-gray-500">
          {data.videos.original + data.videos.lesson + data.videos.backing_track} videos in all (
          {data.videos.original} original, {data.videos.lesson} how-to, {data.videos.backing_track} backing)
          {flags > 0 && (
            <>
              {" · "}
              <span className="text-yellow-400">
                {[
                  data.open_flags.videos && `${data.open_flags.videos} bad videos`,
                  data.open_flags.tabs && `${data.open_flags.tabs} bad tabs`,
                ]
                  .filter(Boolean)
                  .join(" and ")}{" "}
                waiting for the library routine
              </span>
            </>
          )}
        </p>
      </section>

      <section>
        <Heading>Recordings</Heading>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Stat label="Tracks" value={r.tracks} />
          <Stat label="Tagged with a song" value={r.takes} sub={pct(r.takes, r.tracks)} />
          <Stat label="Tagged automatically" value={r.auto_tagged_tracks} />
          <Stat
            label="Takes per recorded song"
            value={r.recorded_songs ? (r.takes / r.recorded_songs).toFixed(1) : "—"}
            sub={`${r.unrecorded_songs} songs never recorded`}
          />
        </div>
      </section>

      <div className="grid gap-8 sm:grid-cols-2">
        <section>
          <Heading>Most recorded</Heading>
          {data.most_recorded.length === 0 ? (
            <p className="text-sm text-gray-500">No takes yet.</p>
          ) : (
            <ol className="divide-y divide-gray-800/50 rounded-lg border border-gray-800">
              {data.most_recorded.map((s) => (
                <li key={s.id} className="flex items-baseline justify-between gap-3 px-3 py-2">
                  <Link to={`/songs/${s.id}`} className="min-w-0 truncate text-sm text-gray-200 hover:text-white">
                    {s.name}
                    {s.artist && <span className="text-gray-500"> · {s.artist}</span>}
                  </Link>
                  <span className="shrink-0 text-xs tabular-nums text-gray-400">{s.takes} takes</span>
                </li>
              ))}
            </ol>
          )}
        </section>
        <section>
          <Heading>Top artists</Heading>
          {data.top_artists.length === 0 ? (
            <p className="text-sm text-gray-500">No artists yet.</p>
          ) : (
            <ol className="divide-y divide-gray-800/50 rounded-lg border border-gray-800">
              {data.top_artists.map((a) => (
                <li key={a.artist} className="flex items-baseline justify-between gap-3 px-3 py-2">
                  <Link
                    to={`/songs?artist=${encodeURIComponent(a.artist)}`}
                    className="min-w-0 truncate text-sm text-gray-200 hover:text-white"
                  >
                    {a.artist}
                  </Link>
                  <span className="shrink-0 text-xs tabular-nums text-gray-400">{a.songs} songs</span>
                </li>
              ))}
            </ol>
          )}
        </section>
      </div>

      {data.bands.length > 0 && (
        <section>
          <Heading>By band</Heading>
          <div className="overflow-x-auto rounded-lg border border-gray-800">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-gray-800 bg-gray-900 text-left text-xs text-gray-400">
                  <th className="px-3 py-2 font-medium">Band</th>
                  <th className="px-3 py-2 text-right font-medium">Songs</th>
                  <th className="px-3 py-2 text-right font-medium">Chart</th>
                  <th className="px-3 py-2 text-right font-medium">Tab</th>
                  <th className="px-3 py-2 text-right font-medium">Recorded</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-800/50">
                {data.bands.map((b) => (
                  <tr key={b.id}>
                    <td className="px-3 py-2 text-white">{b.name}</td>
                    <td className="px-3 py-2 text-right tabular-nums text-gray-300">{b.songs}</td>
                    <td className="px-3 py-2 text-right tabular-nums text-gray-300">{b.chart}</td>
                    <td className="px-3 py-2 text-right tabular-nums text-gray-300">{b.tab}</td>
                    <td className="px-3 py-2 text-right tabular-nums text-gray-300">{b.recorded}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-xs text-gray-500">
            Songs are shared, so a song several bands play counts for each; "recorded" means a take by any band.
          </p>
        </section>
      )}
    </div>
  );
}
