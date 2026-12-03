import { request } from "../../api/request";
import {
  normalizeThreadArtifacts,
  octopThreadsApi,
} from "../../api/modules/octopThreads";

export type ArtifactKind = "model" | "video" | "image";

export interface GalleryItem {
  /** Stable key: ``agentId\0path`` or ``agentId\0url``. */
  id: string;
  kind: ArtifactKind;
  name: string;
  /** Workspace-relative path (present for local artifacts). */
  path: string | null;
  /** Absolute http(s) URL (present for remote artifacts returned by tools). */
  url: string | null;
  agentId: string | null;
  agentName: string | null;
  threadId: string | null;
  threadTitle: string | null;
  size: number | null;
  /** Seconds (server side) or ms — normalized by {@link itemTimestamp}. */
  timestamp: number | null;
  origin: "workspace" | "chat";
}

const MODEL_EXTS = [".glb", ".gltf", ".fbx", ".obj", ".stl", ".ply"];
const VIDEO_EXTS = [".mp4", ".webm", ".mov", ".m4v"];
const IMAGE_EXTS = [".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"];

/** Extensions scanned in the workspace; keeps the glob fan-out minimal. */
const WORKSPACE_PATTERNS = [
  "**/*.glb",
  "**/*.gltf",
  "**/*.mp4",
  "**/*.webm",
  "**/*.png",
  "**/*.jpg",
  "**/*.jpeg",
  "**/*.webp",
  "**/*.gif",
];

/** Directories that never hold user-facing work. */
const IGNORED_PATH_SEGMENTS = [".octop/", "node_modules/", "_builtin_skills/"];

/** How many recent threads are scanned for tool-returned remote assets. */
const REMOTE_HISTORY_THREADS = 12;
const REMOTE_HISTORY_MESSAGES = 30;

const REMOTE_URL_RE = /https?:\/\/[^\s"'<>`()[\]{}]+/g;
const REMOTE_URL_TAIL_RE = /[.,;:)\]}]+$/;
/** The final path segment must itself end with a media extension. */
const MEDIA_SEGMENT_RE =
  /^\S+\.(glb|gltf|fbx|obj|stl|ply|mp4|webm|mov|m4v|png|jpg|jpeg|webp|gif|bmp)$/i;

export function extensionOf(name: string): string {
  const trimmed = name.trim().toLowerCase();
  const query = trimmed.split("?")[0];
  const slash = Math.max(query.lastIndexOf("/"), query.lastIndexOf("\\"));
  const dot = query.lastIndexOf(".");
  if (dot <= slash) return "";
  return query.slice(dot);
}

export function artifactKind(name: string): ArtifactKind | null {
  const ext = extensionOf(name);
  if (MODEL_EXTS.includes(ext)) return "model";
  if (VIDEO_EXTS.includes(ext)) return "video";
  if (IMAGE_EXTS.includes(ext)) return "image";
  return null;
}

export function fileNameOf(path: string): string {
  const normalized = path.replace(/\\/g, "/");
  const clean = normalized.split("?")[0].split("#")[0];
  const parts = clean.split("/").filter(Boolean);
  return parts.length > 0 ? decodeURIComponent(parts[parts.length - 1]) : path;
}

export function formatBytes(size: number | null): string {
  if (size == null || size < 0 || !Number.isFinite(size)) return "";
  if (size < 1024) return `${size} B`;
  const units = ["KB", "MB", "GB"];
  let value = size / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value >= 10 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
}

/** Server timestamps arrive as seconds (workspace) or ms (threads). */
export function itemTimestamp(ts: number | null): number | null {
  if (ts == null || !Number.isFinite(ts) || ts <= 0) return null;
  return ts < 1e12 ? ts * 1000 : ts;
}

/** http(s) URLs inside tool output that point at a model / video / image. */
export function remoteAssetsInText(
  text: string,
): Array<{ url: string; kind: ArtifactKind }> {
  const found: Array<{ url: string; kind: ArtifactKind }> = [];
  const seen = new Set<string>();
  const matches = text.match(REMOTE_URL_RE) ?? [];
  for (const match of matches) {
    const url = match.replace(REMOTE_URL_TAIL_RE, "");
    if (seen.has(url)) continue;
    const lastSegment = (url.split(/[?#]/)[0].split("/").pop() ?? "");
    if (!MEDIA_SEGMENT_RE.test(lastSegment)) continue;
    const kind = artifactKind(lastSegment);
    if (!kind) continue;
    seen.add(url);
    found.push({ url, kind });
  }
  return found;
}

function isIgnoredPath(path: string): boolean {
  const lower = path.replace(/\\/g, "/").toLowerCase();
  if (lower.startsWith(".")) return true;
  return IGNORED_PATH_SEGMENTS.some((segment) => lower.includes(segment));
}

interface WorkspaceFileRow {
  path?: string | null;
  is_dir?: boolean | null;
  size?: number | null;
  modified_at?: number | null;
}

/** Workspace-relative media that the agent produced or the user uploaded. */
export async function listWorkspaceMedia(
  agentId: string,
  agentName: string,
): Promise<GalleryItem[]> {
  const results = await Promise.allSettled(
    WORKSPACE_PATTERNS.map((pattern) => {
      const params = new URLSearchParams({
        pattern,
        path: "/",
        from_workspace: "true",
      });
      return request<WorkspaceFileRow[]>(
        `/agents/${encodeURIComponent(agentId)}/workspace/glob?${params.toString()}`,
      );
    }),
  );

  const items: GalleryItem[] = [];
  for (const result of results) {
    if (result.status !== "fulfilled") continue;
    for (const row of result.value ?? []) {
      const rawPath = (row.path ?? "").trim();
      if (!rawPath || row.is_dir) continue;
      if (isIgnoredPath(rawPath)) continue;
      const kind = artifactKind(rawPath);
      if (!kind) continue;
      const path = rawPath.replace(/^\/+/, "");
      items.push({
        id: `${agentId}\u0000${path.toLowerCase()}`,
        kind,
        name: fileNameOf(path),
        path,
        url: null,
        agentId,
        agentName,
        threadId: null,
        threadTitle: null,
        size: row.size ?? null,
        timestamp: row.modified_at ?? null,
        origin: "workspace",
      });
    }
  }
  return items;
}

/** Artifacts referenced by chat threads, plus remote links tool output returned. */
export async function listThreadArtifacts(
  agentId: string,
  agentName: string,
): Promise<GalleryItem[]> {
  const threads = await octopThreadsApi.list(agentId, 50);
  const items: GalleryItem[] = [];
  for (const thread of threads) {
    const refs = normalizeThreadArtifacts(
      thread.artifacts,
      agentId,
      thread.artifact_refs,
    );
    for (const ref of refs) {
      const path = ref.path.trim().replace(/^\/+/, "");
      const kind = artifactKind(path);
      if (!kind) continue;
      items.push({
        id: `${ref.agent_id ?? agentId}\u0000${path.toLowerCase()}`,
        kind,
        name: fileNameOf(path),
        path,
        url: null,
        agentId: ref.agent_id ?? agentId,
        agentName,
        threadId: thread.thread_id,
        threadTitle: thread.title,
        size: null,
        timestamp: thread.last_active,
        origin: "chat",
      });
    }
  }
  const remote = await listRemoteThreadAssets(agentId, agentName, threads).catch(
    () => [],
  );
  return [...items, ...remote];
}

/**
 * Remote assets the 3D plugin returned (``model_url`` / ``video_url``) live in
 * tool output rather than in ``artifact_refs``; scan recent thread history text.
 */
async function listRemoteThreadAssets(
  agentId: string,
  agentName: string,
  threads: Awaited<ReturnType<typeof octopThreadsApi.list>>,
): Promise<GalleryItem[]> {
  const recent = threads.slice(0, REMOTE_HISTORY_THREADS);
  if (recent.length === 0) return [];
  const histories = await Promise.allSettled(
    recent.map((thread) =>
      octopThreadsApi.history(agentId, thread.thread_id, {
        limit: REMOTE_HISTORY_MESSAGES,
      }),
    ),
  );
  const items: GalleryItem[] = [];
  histories.forEach((result, index) => {
    if (result.status !== "fulfilled") return;
    const thread = recent[index];
    for (const message of result.value?.messages ?? []) {
      const raw =
        typeof message.content === "string"
          ? message.content
          : JSON.stringify(message.content ?? "");
      for (const asset of remoteAssetsInText(raw)) {
        items.push({
          id: `${agentId}\u0000${asset.url}`,
          kind: asset.kind,
          name: fileNameOf(asset.url),
          path: null,
          url: asset.url,
          agentId,
          agentName,
          threadId: thread.thread_id,
          threadTitle: thread.title,
          size: null,
          timestamp: message.timestamp ?? thread.last_active,
          origin: "chat",
        });
      }
    }
  });
  return items;
}

export function dedupeItems(items: GalleryItem[]): GalleryItem[] {
  const seen = new Map<string, GalleryItem>();
  for (const item of items) {
    const existing = seen.get(item.id);
    if (!existing) {
      seen.set(item.id, item);
      continue;
    }
    // Prefer the copy that carries more metadata (size, thread title).
    seen.set(item.id, {
      ...existing,
      size: existing.size ?? item.size,
      timestamp: existing.timestamp ?? item.timestamp,
      threadId: existing.threadId ?? item.threadId,
      threadTitle: existing.threadTitle ?? item.threadTitle,
    });
  }
  return [...seen.values()];
}

export function sortItems(items: GalleryItem[]): GalleryItem[] {
  return [...items].sort((a, b) => {
    const at = itemTimestamp(a.timestamp) ?? 0;
    const bt = itemTimestamp(b.timestamp) ?? 0;
    if (bt !== at) return bt - at;
    return a.name.localeCompare(b.name);
  });
}

/** Aggregate every agent's media into one gallery list. */
export async function loadGallery(
  agents: Array<{ agent_id: string; name: string; state?: string }>,
): Promise<GalleryItem[]> {
  const tasks: Array<Promise<GalleryItem[]>> = [];
  for (const agent of agents) {
    tasks.push(listThreadArtifacts(agent.agent_id, agent.name).catch(() => []));
    if (agent.state === "running") {
      tasks.push(listWorkspaceMedia(agent.agent_id, agent.name).catch(() => []));
    }
  }
  const batches = await Promise.all(tasks);
  return sortItems(dedupeItems(batches.flat()));
}
