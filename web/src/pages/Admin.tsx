import { useEffect, useState } from "react";
import { api, isSuperAdmin } from "../api";
import type { AdminUser, AdminGroup, Role, UsageStats, ServerHealth } from "../api";
import BackgroundActivity from "../components/BackgroundActivity";
import CurationHistory from "../components/CurationHistory";
import LibraryStats from "../components/LibraryStats";
import StorageUsage from "../components/StorageUsage";
import FetchError from "../components/FetchError";
import FormModal from "../components/FormModal";
import Modal, { Toast } from "../components/Modal";
import { AdminSkeleton } from "../components/PageLoadingSkeleton";
import { useAuth } from "../context/AuthContext";

const ROLES: Role[] = ["readonly", "editor", "admin", "superadmin"];

// What each role can do. Each role includes everything the ones before it can do,
// and all of them only apply to the bands the user belongs to.
const ROLE_INFO: Record<Role, { label: string; summary: string; can: string }> = {
  readonly: {
    label: "Read-only",
    summary: "Can look and listen, but not change anything.",
    can: "Browse and play recordings, open songs, charts and setlists, use Perform mode, and share links.",
  },
  editor: {
    label: "Editor",
    summary: "Can edit songs and setlists and tag recordings.",
    can: "Tag takes with songs; add songs and edit charts, tabs, sheet music, videos and notes; create and edit setlists; rename, date and annotate recordings.",
  },
  admin: {
    label: "Admin",
    summary: "Can also upload, re-cut and delete.",
    can: "Upload and import recordings; split, merge and trim tracks; delete recordings, songs and setlists; merge songs and move things between bands; manage the band's share links.",
  },
  superadmin: {
    label: "Superadmin",
    summary: "Can also manage users and this admin console.",
    can: "Add, edit and remove users and groups, reset passwords, and see usage, the song catalog, the curation log, storage and server health.",
  },
};

function RoleHelp({ role }: { role: Role }) {
  const idx = ROLES.indexOf(role);
  return (
    <p className="mt-1.5 text-xs text-gray-400">
      {ROLE_INFO[role].can}
      {idx > 0 && <span className="text-gray-500"> Plus everything {ROLE_INFO[ROLES[idx - 1]].label} can do.</span>}
    </p>
  );
}

type Tab = "users" | "groups" | "usage" | "catalog" | "library" | "activity" | "storage" | "health";

const EVENT_LABELS: Record<string, string> = {
  login: "Logins",
  upload: "Uploads",
  tag: "Tags",
  song_edit: "Song edits",
  setlist_create: "Setlists created",
  setlist_edit: "Setlist edits",
};
const EVENT_TYPES = Object.keys(EVENT_LABELS);

function relativeTime(iso: string | null): string {
  if (!iso) return "Never";
  const d = new Date(iso + "Z");
  const diff = Date.now() - d.getTime();
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return "Just now";
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  if (days < 30) return `${days}d ago`;
  return d.toLocaleDateString();
}

function eventLabel(type: string): string {
  return EVENT_LABELS[type] ?? type;
}

function formatDay(iso: string): string {
  const d = new Date(iso.length > 10 ? iso.replace(" ", "T") + "Z" : iso + "T00:00:00");
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });
}

function formatHours(totalSeconds: number): string {
  const mins = Math.round(totalSeconds / 60);
  if (mins < 60) return `${mins}m`;
  return `${Math.floor(mins / 60)}h ${mins % 60}m`;
}

function GroupStat({ label, value, note }: { label: string; value: number | string; note?: string }) {
  return (
    <div>
      <dt className="text-xs text-gray-500">{label}</dt>
      <dd className="text-base font-medium tabular-nums text-white">{value}</dd>
      {note && <dd className="text-xs text-gray-500">{note}</dd>}
    </div>
  );
}

function formatDuration(totalSeconds: number): string {
  const days = Math.floor(totalSeconds / 86400);
  const hours = Math.floor((totalSeconds % 86400) / 3600);
  const mins = Math.floor((totalSeconds % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h ${mins}m`;
  if (hours > 0) return `${hours}h ${mins}m`;
  return `${mins}m`;
}

function HealthBar({ percent }: { percent: number }) {
  const color = percent > 90 ? "bg-red-500" : percent > 75 ? "bg-yellow-500" : "bg-green-500";
  return (
    <div className="h-2 w-full rounded-full bg-gray-800">
      <div className={`h-2 rounded-full ${color}`} style={{ width: `${Math.min(percent, 100)}%` }} />
    </div>
  );
}

function HealthBadge({ percent }: { percent: number }) {
  const color = percent > 90 ? "text-red-400" : percent > 75 ? "text-yellow-400" : "text-green-400";
  return <span className={`text-sm font-medium ${color}`}>{percent}%</span>;
}

function HealthItem({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline gap-2">
      <span className="w-24 shrink-0 text-xs text-gray-500">{label}</span>
      <span className="min-w-0 break-words text-sm text-gray-200">{value}</span>
    </div>
  );
}

export default function Admin() {
  const { user: currentUser } = useAuth();

  if (!isSuperAdmin(currentUser)) {
    return (
      <div>
        <h1 className="mb-4 text-lg font-bold">Admin</h1>
        <p className="text-gray-400">You do not have permission to access this page.</p>
      </div>
    );
  }

  // The hooks (and the admin API calls their effects make) live in AdminPanel,
  // which is only mounted for superadmins.
  return <AdminPanel />;
}

function AdminPanel() {
  const [tab, setTab] = useState<Tab>("users");
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [groups, setGroups] = useState<AdminGroup[]>([]);
  const [loading, setLoading] = useState(true);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [toast, setToast] = useState<{ message: string; variant: "error" | "success" } | null>(null);

  // Usage stats
  const [stats, setStats] = useState<UsageStats | null>(null);
  const [statsError, setStatsError] = useState("");

  // Server health
  const [health, setHealth] = useState<ServerHealth | null>(null);
  const [healthLoading, setHealthLoading] = useState(false);
  const [healthError, setHealthError] = useState("");

  // Add user modal
  const [addUserOpen, setAddUserOpen] = useState(false);
  const [newEmail, setNewEmail] = useState("");
  const [newName, setNewName] = useState("");
  const [newRole, setNewRole] = useState<Role>("editor");
  const [newGroupIds, setNewGroupIds] = useState<number[]>([]);
  const [addingUser, setAddingUser] = useState(false);

  // Edit user modal
  const [editUser, setEditUser] = useState<AdminUser | null>(null);
  const [editName, setEditName] = useState("");
  const [editRole, setEditRole] = useState<Role>("editor");
  const [editSaving, setEditSaving] = useState(false);

  // Reset password modal
  const [resetPwUser, setResetPwUser] = useState<AdminUser | null>(null);
  const [resetPwValue, setResetPwValue] = useState("");

  // Add group modal
  const [addGroupOpen, setAddGroupOpen] = useState(false);
  const [newGroupName, setNewGroupName] = useState("");
  const [addingGroup, setAddingGroup] = useState(false);

  // Delete confirmation
  const [deleteModal, setDeleteModal] = useState<{
    type: "user" | "group";
    id: number;
    name: string;
  } | null>(null);

  const refresh = async () => {
    const [u, g] = await Promise.all([api.adminListUsers(), api.adminListGroups()]);
    setUsers(u);
    setGroups(g);
  };

  const loadStats = () => {
    api.adminGetUsageStats().then(setStats).catch((e) => setStatsError(e.message));
  };

  const loadHealth = () => {
    setHealthLoading(true);
    setHealthError("");
    api.adminGetServerHealth()
      .then(setHealth)
      .catch((e) => setHealthError(e.message))
      .finally(() => setHealthLoading(false));
  };

  const loadAll = () => {
    setLoading(true);
    setFetchError(null);
    refresh()
      .then(() => setLoading(false))
      .catch((err) => {
        setFetchError(err instanceof Error ? err.message : String(err));
        setLoading(false);
      });
    loadStats();
  };

  useEffect(() => { loadAll(); }, []);

  // Load health data when tab is selected
  useEffect(() => {
    if (tab === "health" && !health && !healthLoading) loadHealth();
  }, [tab]);

  // --- Add user ---
  const openAddUser = () => {
    setNewEmail("");
    setNewName("");
    setNewRole("editor");
    setNewGroupIds([]);
    setAddUserOpen(true);
  };

  const handleAddUser = async () => {
    if (!newEmail) return;
    setAddingUser(true);
    try {
      await api.adminCreateUser(newEmail, newName, newRole, newGroupIds);
      setAddUserOpen(false);
      await refresh();
      setToast({ message: "User created", variant: "success" });
    } catch (err: any) {
      setToast({ message: err.message, variant: "error" });
    } finally {
      setAddingUser(false);
    }
  };

  // --- Edit user ---
  const openEditUser = (user: AdminUser) => {
    setEditUser(user);
    setEditName(user.name);
    setEditRole(user.role as Role);
  };

  const handleSaveUser = async () => {
    if (!editUser) return;
    setEditSaving(true);
    try {
      if (editName !== editUser.name) {
        await api.adminUpdateName(editUser.id, editName);
      }
      if (editRole !== editUser.role) {
        await api.adminUpdateRole(editUser.id, editRole);
      }
      setEditUser(null);
      await refresh();
      setToast({ message: "User updated", variant: "success" });
    } catch (err: any) {
      setToast({ message: err.message, variant: "error" });
    } finally {
      setEditSaving(false);
    }
  };

  const handleResetPassword = async () => {
    if (!resetPwUser || !resetPwValue) return;
    try {
      await api.adminResetPassword(resetPwUser.id, resetPwValue);
      setResetPwUser(null);
      setResetPwValue("");
      setToast({ message: "Password reset", variant: "success" });
    } catch (err: any) {
      setToast({ message: err.message, variant: "error" });
    }
  };

  const handleInvite = async (user: AdminUser) => {
    try {
      const result = await api.adminResendInvite(user.id);
      setToast({
        message: result.email_sent ? "Invite sent" : "Invite created (SMTP not configured)",
        variant: "success",
      });
    } catch (err: any) {
      setToast({ message: err.message, variant: "error" });
    }
  };

  const handleAssignGroup = async (userId: number, groupId: number) => {
    try {
      await api.adminAssignGroup(userId, groupId);
      await refresh();
      // Update the edit modal user in place
      setEditUser((prev) => {
        if (!prev || prev.id !== userId) return prev;
        const g = groups.find((g) => g.id === groupId);
        if (!g) return prev;
        return { ...prev, groups: [...prev.groups, { id: g.id, name: g.name }] };
      });
    } catch (err: any) {
      setToast({ message: err.message, variant: "error" });
    }
  };

  const handleRemoveGroup = async (userId: number, groupId: number) => {
    try {
      await api.adminRemoveGroup(userId, groupId);
      await refresh();
      setEditUser((prev) => {
        if (!prev || prev.id !== userId) return prev;
        return { ...prev, groups: prev.groups.filter((g) => g.id !== groupId) };
      });
    } catch (err: any) {
      setToast({ message: err.message, variant: "error" });
    }
  };

  // --- Add group ---
  const openAddGroup = () => {
    setNewGroupName("");
    setAddGroupOpen(true);
  };

  const handleAddGroup = async () => {
    if (!newGroupName) return;
    setAddingGroup(true);
    try {
      await api.adminCreateGroup(newGroupName);
      setAddGroupOpen(false);
      await refresh();
      setToast({ message: "Group created", variant: "success" });
    } catch (err: any) {
      setToast({ message: err.message, variant: "error" });
    } finally {
      setAddingGroup(false);
    }
  };

  // --- Delete ---
  const handleDelete = async () => {
    if (!deleteModal) return;
    try {
      if (deleteModal.type === "user") {
        await api.adminDeleteUser(deleteModal.id);
      } else {
        await api.adminDeleteGroup(deleteModal.id);
      }
      setDeleteModal(null);
      await refresh();
      setToast({ message: `${deleteModal.type === "user" ? "User" : "Group"} deleted`, variant: "success" });
    } catch (err: any) {
      setToast({ message: err.message, variant: "error" });
    }
  };

  if (loading) return <AdminSkeleton title="Admin" />;
  if (fetchError) return <FetchError error={fetchError} onRetry={loadAll} />;

  const TABS: { key: Tab; label: string }[] = [
    { key: "users", label: "Users" },
    { key: "groups", label: "Groups" },
    { key: "usage", label: "Usage" },
    { key: "catalog", label: "Catalog" },
    { key: "library", label: "Curation log" },
    { key: "activity", label: "Activity" },
    { key: "storage", label: "Storage" },
    { key: "health", label: "Server" },
  ];

  return (
    <div className="space-y-6">
      {/* Tabs */}
      <div className="no-scrollbar -mx-4 flex gap-1 overflow-x-auto border-b border-gray-800 px-4 sm:mx-0 sm:px-0">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={(e) => {
              setTab(t.key);
              e.currentTarget.scrollIntoView({ inline: "center", block: "nearest", behavior: "smooth" });
            }}
            className={`cursor-pointer whitespace-nowrap px-3 py-2.5 text-sm font-medium transition -mb-px sm:px-4 ${
              tab === t.key
                ? "border-b-2 border-accent-500 text-accent-400"
                : "text-gray-400 hover:text-gray-200"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {/* === Users Tab === */}
      {tab === "users" && (
        <section>
          <div className="mb-3 flex justify-end">
            <button
              onClick={openAddUser}
              className="rounded bg-accent-600 px-3 py-1.5 text-sm font-medium text-white transition hover:bg-accent-500"
            >
              Add User
            </button>
          </div>
          {/* Phones: one card per user */}
          <div className="divide-y divide-gray-800/50 rounded-lg border border-gray-800 sm:hidden">
            {users.map((user) => (
              <div key={user.id} className="px-3 py-3">
                <div className="flex items-baseline justify-between gap-3">
                  <span className="min-w-0 truncate text-sm font-medium text-white">{user.name || user.email}</span>
                  <span className="shrink-0 text-xs text-gray-400">{ROLE_INFO[user.role as Role]?.label ?? user.role}</span>
                </div>
                {user.name && <div className="truncate text-xs text-gray-500">{user.email}</div>}
                <div className="mt-1.5 flex flex-wrap gap-1 text-xs text-gray-300">
                  {user.groups.length === 0 && <span className="text-gray-600">No groups</span>}
                  {user.groups.map((g) => (
                    <span key={g.id} className="rounded-full bg-gray-800 px-2 py-0.5">{g.name}</span>
                  ))}
                </div>
                <div className="-mx-2 mt-2 flex items-center gap-1">
                  <button
                    onClick={() => openEditUser(user)}
                    className="rounded px-2 py-1.5 text-xs text-gray-300 transition hover:bg-gray-800"
                  >
                    Edit
                  </button>
                  <button
                    onClick={() => handleInvite(user)}
                    className="rounded px-2 py-1.5 text-xs text-gray-300 transition hover:bg-gray-800"
                  >
                    Invite
                  </button>
                  <button
                    onClick={() => { setResetPwUser(user); setResetPwValue(""); }}
                    className="rounded px-2 py-1.5 text-xs text-gray-300 transition hover:bg-gray-800"
                  >
                    Reset password
                  </button>
                  <button
                    onClick={() => setDeleteModal({ type: "user", id: user.id, name: user.email })}
                    className="ml-auto rounded px-2 py-1.5 text-xs text-red-400 transition hover:bg-red-950"
                  >
                    Delete
                  </button>
                </div>
              </div>
            ))}
            {users.length === 0 && (
              <p className="px-3 py-4 text-center text-sm text-gray-500">No users yet.</p>
            )}
          </div>

          <div className="hidden overflow-x-auto rounded-lg border border-gray-800 sm:block">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-gray-800 bg-gray-900 text-left text-xs text-gray-400">
                  <th className="px-3 py-2 font-medium">Username</th>
                  <th className="px-3 py-2 font-medium">Name</th>
                  <th className="px-3 py-2 font-medium">Role</th>
                  <th className="px-3 py-2 font-medium">Groups</th>
                  <th className="px-3 py-2 font-medium text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-800/50">
                {users.map((user) => (
                  <tr key={user.id} className="hover:bg-gray-900/50">
                    <td className="px-3 py-2 text-white">{user.email}</td>
                    <td className="px-3 py-2 text-gray-300">{user.name || <span className="text-gray-600">—</span>}</td>
                    <td className="px-3 py-2 text-gray-300">{ROLE_INFO[user.role as Role]?.label ?? user.role}</td>
                    <td className="whitespace-nowrap px-3 py-2 text-xs text-gray-300">
                      {user.groups.length === 0 && <span className="text-gray-600">None</span>}
                      {user.groups.length >= 1 && (
                        <span className="rounded-full bg-gray-800 px-2 py-0.5">{user.groups[0].name}</span>
                      )}
                      {user.groups.length > 1 && (
                        <span className="ml-1 whitespace-nowrap text-gray-500">+{user.groups.length - 1} more</span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-right">
                      <div className="flex items-center justify-end gap-2">
                        <button
                          onClick={() => openEditUser(user)}
                          className="rounded px-2 py-1 text-xs text-gray-400 transition hover:bg-gray-800 hover:text-gray-200"
                        >
                          Edit
                        </button>
                        <button
                          onClick={() => handleInvite(user)}
                          className="rounded px-2 py-1 text-xs text-gray-400 transition hover:bg-gray-800 hover:text-gray-200"
                        >
                          Invite
                        </button>
                        <button
                          onClick={() => { setResetPwUser(user); setResetPwValue(""); }}
                          className="whitespace-nowrap rounded px-2 py-1 text-xs text-gray-400 transition hover:bg-gray-800 hover:text-gray-200"
                        >
                          Reset pw
                        </button>
                        <button
                          onClick={() => setDeleteModal({ type: "user", id: user.id, name: user.email })}
                          className="rounded px-2 py-1 text-xs text-red-400 transition hover:bg-red-950 hover:text-red-300"
                        >
                          Delete
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {users.length === 0 && (
              <p className="px-3 py-4 text-center text-sm text-gray-500">No users yet.</p>
            )}
          </div>

          <div className="mt-6">
            <h2 className="text-sm font-semibold text-gray-300">What each role can do</h2>
            <p className="mt-1 text-xs text-gray-500">
              Each role includes everything the one before it can do. Roles only apply to the groups a user is in.
            </p>
            <dl className="mt-3 grid gap-3 sm:grid-cols-2">
              {ROLES.map((r) => (
                <div key={r} className="rounded-lg border border-gray-800 p-3">
                  <dt className="text-sm font-medium text-white">{ROLE_INFO[r].label}</dt>
                  <dd className="mt-1 text-xs text-gray-300">{ROLE_INFO[r].summary}</dd>
                  <dd className="mt-1 text-xs text-gray-400">{ROLE_INFO[r].can}</dd>
                </div>
              ))}
            </dl>
          </div>
        </section>
      )}

      {/* === Groups Tab === */}
      {tab === "groups" && (
        <section>
          <div className="mb-3 flex justify-end">
            <button
              onClick={openAddGroup}
              className="rounded bg-accent-600 px-3 py-1.5 text-sm font-medium text-white transition hover:bg-accent-500"
            >
              Add Group
            </button>
          </div>
          <div className="space-y-3">
            {groups.map((group) => {
              const taggedPct = group.track_count
                ? Math.round((group.tagged_track_count / group.track_count) * 100)
                : null;
              return (
                <div key={group.id} className="rounded-lg border border-gray-800 p-3 sm:p-4">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <h3 className="truncate text-sm font-medium text-white">{group.name}</h3>
                      <p className="mt-0.5 text-xs text-gray-500">
                        {group.created_at ? `Created ${formatDay(group.created_at)}` : ""}
                        {group.created_at && " · "}
                        {group.last_session_date
                          ? `Last recording ${formatDay(group.last_session_date)}`
                          : "No recordings yet"}
                      </p>
                    </div>
                    <button
                      onClick={() => setDeleteModal({ type: "group", id: group.id, name: group.name })}
                      className="shrink-0 rounded px-2 py-1 text-xs text-red-400 transition hover:bg-red-950 hover:text-red-300"
                    >
                      Delete
                    </button>
                  </div>
                  <dl className="mt-3 grid grid-cols-3 gap-x-3 gap-y-3 sm:grid-cols-6">
                    <GroupStat label="Members" value={group.member_count} />
                    <GroupStat label="Songs" value={group.song_count} />
                    <GroupStat label="Setlists" value={group.setlist_count} />
                    <GroupStat label="Recordings" value={group.session_count} />
                    <GroupStat label="Recorded" value={formatHours(group.recorded_sec)} />
                    <GroupStat
                      label="Tracks"
                      value={group.track_count}
                      note={taggedPct === null ? undefined : `${taggedPct}% tagged`}
                    />
                  </dl>
                  <p className="mt-3 text-xs text-gray-400">
                    {group.members.length === 0
                      ? <span className="text-gray-600">No members</span>
                      : group.members.join(", ")}
                  </p>
                </div>
              );
            })}
            {groups.length === 0 && (
              <p className="rounded-lg border border-gray-800 px-3 py-4 text-center text-sm text-gray-500">No groups yet.</p>
            )}
          </div>
        </section>
      )}

      {/* === Usage Tab === */}
      {tab === "usage" && (
        <section className="space-y-6">
          {statsError && <p className="text-sm text-red-400">{statsError}</p>}
          {!stats && !statsError && <p className="text-sm text-gray-500">Loading...</p>}
          {stats && (
            <>
              {/* Phones: one row per user, only the counts that aren't zero */}
              <div className="divide-y divide-gray-800/50 rounded-lg border border-gray-800 sm:hidden">
                {stats.users.map((u) => {
                  const counts = EVENT_TYPES.filter((t) => u.event_counts[t]);
                  return (
                    <div key={u.id} className="px-3 py-2.5">
                      <div className="flex items-baseline justify-between gap-3">
                        <span className="min-w-0 truncate text-sm font-medium text-white">{u.name || u.email}</span>
                        <span className="shrink-0 text-xs text-gray-500">{relativeTime(u.last_active_at)}</span>
                      </div>
                      <div className="mt-0.5 text-xs text-gray-400">
                        {counts.length === 0
                          ? <span className="text-gray-600">No activity</span>
                          : counts.map((t) => `${u.event_counts[t]} ${eventLabel(t).toLowerCase()}`).join(" · ")}
                      </div>
                    </div>
                  );
                })}
              </div>

              <div className="hidden overflow-x-auto rounded-lg border border-gray-800 sm:block">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-gray-800 bg-gray-900 text-left text-xs text-gray-400">
                      <th className="px-3 py-2 font-medium">User</th>
                      <th className="px-3 py-2 font-medium">Last active</th>
                      {EVENT_TYPES.map((t) => (
                        <th key={t} className="px-3 py-2 text-center font-medium">{eventLabel(t)}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-gray-800/50">
                    {stats.users.map((u) => (
                      <tr key={u.id} className="hover:bg-gray-900/50">
                        <td className="px-3 py-2 text-white">{u.name || u.email}</td>
                        <td className="px-3 py-2 text-gray-400">{relativeTime(u.last_active_at)}</td>
                        {EVENT_TYPES.map((t) => (
                          <td key={t} className="px-3 py-2 text-center text-gray-300">
                            {u.event_counts[t] || 0}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

            </>
          )}
        </section>
      )}

      {/* === Song catalog stats Tab === */}
      {tab === "catalog" && (
        <section>
          <LibraryStats />
        </section>
      )}

      {/* === Library curation Tab === */}
      {tab === "library" && (
        <section>
          <p className="mb-3 text-xs text-gray-500">
            What the daily library routine added: new songs, how-to and backing-track videos, and About histories.
          </p>
          <CurationHistory />
        </section>
      )}

      {/* === Background activity Tab === */}
      {tab === "activity" && (
        <section>
          <p className="mb-3 text-xs text-gray-500">
            What the server did in the background: recordings split into tracks, and the automatic song-tagging runs.
          </p>
          <BackgroundActivity />
        </section>
      )}

      {/* === File storage Tab === */}
      {tab === "storage" && (
        <section>
          <StorageUsage />
        </section>
      )}

      {/* === Server Health Tab === */}
      {tab === "health" && (
        <section className="space-y-6">
          <div className="flex items-center justify-between gap-3">
            <p className="text-xs text-gray-500">
              {health ? `${health.system.hostname} · up ${formatDuration(health.app.uptime_seconds)}` : ""}
            </p>
            <button
              onClick={loadHealth}
              disabled={healthLoading}
              className="shrink-0 rounded bg-gray-800 px-3 py-1.5 text-xs font-medium text-gray-300 transition hover:bg-gray-700 disabled:opacity-50"
            >
              {healthLoading ? "Refreshing..." : "Refresh"}
            </button>
          </div>
          {healthError && <p className="text-sm text-red-400">{healthError}</p>}
          {healthLoading && !health && <p className="text-sm text-gray-500">Loading...</p>}
          {health && (
            <>
              {/* System Info */}
              <div className="rounded-lg border border-gray-800 p-4">
                <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-gray-500">System</h3>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <HealthItem label="Hostname" value={health.system.hostname} />
                  <HealthItem label="Platform" value={health.system.platform} />
                  <HealthItem label="Python" value={health.system.python_version} />
                  <HealthItem label="Server Time" value={health.system.time} />
                  <HealthItem label="System Uptime" value={formatDuration(health.uptime.seconds)} />
                  <HealthItem label="App Uptime" value={formatDuration(health.app.uptime_seconds)} />
                </div>
              </div>

              {/* Memory */}
              <div className="rounded-lg border border-gray-800 p-4">
                <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-gray-500">Memory</h3>
                <div className="mb-2 flex flex-wrap items-baseline gap-x-2">
                  <span className="text-lg font-semibold text-white">{health.memory.used_mb} MB</span>
                  <span className="text-sm text-gray-400">/ {health.memory.total_mb} MB</span>
                  <HealthBadge percent={health.memory.percent} />
                </div>
                <HealthBar percent={health.memory.percent} />
              </div>

              {/* Disk */}
              {health.disk.length > 0 && (
                <div className="rounded-lg border border-gray-800 p-4">
                  <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-gray-500">Disk</h3>
                  <div className="space-y-3">
                    {health.disk.map((d) => (
                      <div key={d.mount}>
                        <div className="mb-1 flex flex-wrap items-baseline gap-x-2">
                          <span className="min-w-0 break-all text-sm font-medium text-white">{d.mount}</span>
                          <span className="text-sm text-gray-400">{d.used_gb} GB / {d.total_gb} GB</span>
                          <HealthBadge percent={d.percent} />
                        </div>
                        <HealthBar percent={d.percent} />
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Database */}
              <div className="rounded-lg border border-gray-800 p-4">
                <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-gray-500">Database</h3>
                <div className="mb-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <HealthItem label="Size" value={`${health.database.size_mb} MB`} />
                  <HealthItem label="Storage" value={health.storage.backend === "r2" ? "Cloudflare R2" : "Local filesystem"} />
                </div>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  {Object.entries(health.database.counts).map(([table, count]) => (
                    <div key={table} className="rounded bg-gray-900 px-3 py-2 text-center">
                      <div className="text-lg font-semibold text-white">{count}</div>
                      <div className="text-xs text-gray-500">{table}</div>
                    </div>
                  ))}
                </div>
              </div>

              {/* App Config */}
              <div className="rounded-lg border border-gray-800 p-4">
                <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-gray-500">App Config</h3>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <HealthItem label="Port" value={String(health.app.port)} />
                  <HealthItem label="Data Dir" value={health.app.data_dir} />
                </div>
              </div>
            </>
          )}
        </section>
      )}

      {/* Add user modal */}
      <FormModal
        open={addUserOpen}
        title="Add User"
        confirmLabel="Add User"
        confirmLoading={addingUser}
        onConfirm={handleAddUser}
        onCancel={() => setAddUserOpen(false)}
      >
        <input
          type="text"
          placeholder="Username"
          value={newEmail}
          onChange={(e) => setNewEmail(e.target.value)}
          required
          autoFocus
          className="w-full rounded border border-gray-700 bg-gray-800 px-3 py-1.5 text-base sm:text-sm text-white placeholder-gray-500 focus:border-accent-500 focus:outline-none"
        />
        <input
          type="text"
          placeholder="Name"
          value={newName}
          onChange={(e) => setNewName(e.target.value)}
          className="w-full rounded border border-gray-700 bg-gray-800 px-3 py-1.5 text-base sm:text-sm text-white placeholder-gray-500 focus:border-accent-500 focus:outline-none"
        />
        <div>
          <label className="block text-xs font-medium text-gray-400 mb-1">Role</label>
          <select
            value={newRole}
            onChange={(e) => setNewRole(e.target.value as Role)}
            className="w-full rounded border border-gray-700 bg-gray-800 px-3 py-1.5 text-base sm:text-sm text-white focus:border-accent-500 focus:outline-none"
          >
            {ROLES.map((r) => (
              <option key={r} value={r}>{ROLE_INFO[r].label}</option>
            ))}
          </select>
          <RoleHelp role={newRole} />
        </div>
        <div>
          <label className="block text-xs font-medium text-gray-400 mb-1">Groups</label>
          <div className="flex flex-wrap items-center gap-1.5">
            {newGroupIds.map((gid) => {
              const g = groups.find((g) => g.id === gid);
              return g ? (
                <span
                  key={g.id}
                  className="inline-flex items-center gap-1 rounded-full bg-gray-800 px-2.5 py-0.5 text-xs text-gray-300"
                >
                  {g.name}
                  <button
                    type="button"
                    onClick={() => setNewGroupIds((prev) => prev.filter((id) => id !== gid))}
                    className="ml-0.5 text-gray-500 hover:text-red-400"
                  >
                    &times;
                  </button>
                </span>
              ) : null;
            })}
            {groups.filter((g) => !newGroupIds.includes(g.id)).length > 0 && (
              <select
                value=""
                onChange={(e) => {
                  if (e.target.value) setNewGroupIds((prev) => [...prev, Number(e.target.value)]);
                }}
                className="rounded border border-gray-700 bg-gray-800 px-2 py-0.5 text-xs text-gray-400 focus:border-accent-500 focus:outline-none"
              >
                <option value="">+ Group</option>
                {groups
                  .filter((g) => !newGroupIds.includes(g.id))
                  .map((g) => (
                    <option key={g.id} value={g.id}>{g.name}</option>
                  ))}
              </select>
            )}
          </div>
        </div>
      </FormModal>

      {/* Edit user modal */}
      <FormModal
        open={editUser !== null}
        title={`Edit ${editUser?.email ?? ""}`}
        confirmLabel="Save"
        confirmLoading={editSaving}
        onConfirm={handleSaveUser}
        onCancel={() => setEditUser(null)}
      >
        <div>
          <label className="block text-xs font-medium text-gray-400 mb-1">Name</label>
          <input
            type="text"
            placeholder="Display name"
            value={editName}
            onChange={(e) => setEditName(e.target.value)}
            autoFocus
            className="w-full rounded border border-gray-700 bg-gray-800 px-3 py-1.5 text-base sm:text-sm text-white placeholder-gray-500 focus:border-accent-500 focus:outline-none"
          />
        </div>
        <div>
          <label className="block text-xs font-medium text-gray-400 mb-1">Role</label>
          <select
            value={editRole}
            onChange={(e) => setEditRole(e.target.value as Role)}
            className="w-full rounded border border-gray-700 bg-gray-800 px-3 py-1.5 text-base sm:text-sm text-white focus:border-accent-500 focus:outline-none"
          >
            {ROLES.map((r) => (
              <option key={r} value={r}>{ROLE_INFO[r].label}</option>
            ))}
          </select>
          <RoleHelp role={editRole} />
        </div>
        <div>
          <label className="block text-xs font-medium text-gray-400 mb-1">Groups</label>
          <div className="flex flex-wrap items-center gap-1.5">
            {editUser?.groups.map((g) => (
              <span
                key={g.id}
                className="inline-flex items-center gap-1 rounded-full bg-gray-800 px-2.5 py-0.5 text-xs text-gray-300"
              >
                {g.name}
                <button
                  type="button"
                  onClick={() => handleRemoveGroup(editUser.id, g.id)}
                  className="ml-0.5 text-gray-500 hover:text-red-400"
                >
                  &times;
                </button>
              </span>
            ))}
            {editUser && groups.filter((g) => !editUser.groups.some((ug) => ug.id === g.id)).length > 0 && (
              <select
                value=""
                onChange={(e) => {
                  if (e.target.value) handleAssignGroup(editUser.id, Number(e.target.value));
                }}
                className="rounded border border-gray-700 bg-gray-800 px-2 py-0.5 text-xs text-gray-400 focus:border-accent-500 focus:outline-none"
              >
                <option value="">+ Group</option>
                {groups
                  .filter((g) => !editUser.groups.some((ug) => ug.id === g.id))
                  .map((g) => (
                    <option key={g.id} value={g.id}>{g.name}</option>
                  ))}
              </select>
            )}
            {editUser?.groups.length === 0 && groups.filter((g) => !editUser.groups.some((ug) => ug.id === g.id)).length === 0 && (
              <span className="text-xs text-gray-500">No groups available</span>
            )}
          </div>
        </div>
      </FormModal>

      {/* Reset password modal */}
      <FormModal
        open={resetPwUser !== null}
        title={`Reset password — ${resetPwUser?.email ?? ""}`}
        confirmLabel="Reset Password"
        onConfirm={handleResetPassword}
        onCancel={() => setResetPwUser(null)}
      >
        <input
          type="password"
          placeholder="New password"
          value={resetPwValue}
          onChange={(e) => setResetPwValue(e.target.value)}
          required
          autoFocus
          className="w-full rounded border border-gray-700 bg-gray-800 px-3 py-1.5 text-base sm:text-sm text-white placeholder-gray-500 focus:border-accent-500 focus:outline-none"
        />
      </FormModal>

      {/* Add group modal */}
      <FormModal
        open={addGroupOpen}
        title="Add Group"
        confirmLabel="Add Group"
        confirmLoading={addingGroup}
        onConfirm={handleAddGroup}
        onCancel={() => setAddGroupOpen(false)}
      >
        <input
          type="text"
          placeholder="Group name"
          value={newGroupName}
          onChange={(e) => setNewGroupName(e.target.value)}
          required
          autoFocus
          className="w-full rounded border border-gray-700 bg-gray-800 px-3 py-1.5 text-base sm:text-sm text-white placeholder-gray-500 focus:border-accent-500 focus:outline-none"
        />
      </FormModal>

      {/* Delete confirmation modal */}
      <Modal
        open={deleteModal !== null}
        title={`Delete ${deleteModal?.type ?? ""}`}
        message={
          deleteModal?.type === "group"
            ? `Delete "${deleteModal.name}"? This will permanently delete all recordings, songs, and tracks in this group.`
            : `Delete user "${deleteModal?.name ?? ""}"?`
        }
        confirmLabel="Delete"
        variant="danger"
        onConfirm={handleDelete}
        onCancel={() => setDeleteModal(null)}
      />

      {toast && (
        <Toast
          message={toast.message}
          variant={toast.variant}
          onClose={() => setToast(null)}
        />
      )}
    </div>
  );
}
