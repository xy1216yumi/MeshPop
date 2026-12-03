import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Box, Download, Film, TriangleAlert } from "lucide-react";
import { requestBlob } from "../../api/request";
import { isDataUrl, needsAuthBlobFetch } from "../../utils/toolMediaBlocks";
import { AuthFileDownloadLink } from "../AuthFileDownloadLink";
import styles from "./MediaPreview.module.less";

export type MediaPreviewKind = "model" | "video";

const MODEL_EXTENSIONS = new Set(["glb", "gltf"]);
const VIDEO_EXTENSIONS = new Set(["mp4", "webm", "ogv", "m4v", "mov"]);

function decodeLoose(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

/**
 * Octop download links hide the filename inside `?path=` / `?source=`, so the
 * pathname alone often has no extension. Check the query keys first.
 */
function extensionOf(href: string): string {
  try {
    const parsed = new URL(href, "http://octop.local");
    for (const key of ["path", "source", "file", "filename"]) {
      const raw = parsed.searchParams.get(key);
      if (!raw) continue;
      const clean = decodeLoose(raw).split(/[?#]/)[0];
      const ext = clean.split(".").pop()?.toLowerCase() ?? "";
      if (ext && ext.length <= 5) return ext;
    }
    return parsed.pathname.split(".").pop()?.toLowerCase() ?? "";
  } catch {
    const clean = href.split(/[?#]/)[0];
    return clean.split(".").pop()?.toLowerCase() ?? "";
  }
}

/** Return the preview kind when the href points at a renderable 3D / video file. */
export function classifyMediaHref(
  href: string | undefined | null,
): MediaPreviewKind | null {
  if (!href) return null;
  const trimmed = href.trim();
  if (!trimmed || trimmed.startsWith("#")) return null;
  if (/^(mailto|tel|javascript|data):/i.test(trimmed)) return null;
  const ext = extensionOf(trimmed);
  if (MODEL_EXTENSIONS.has(ext)) return "model";
  if (VIDEO_EXTENSIONS.has(ext)) return "video";
  return null;
}

function filenameOf(href: string): string {
  try {
    const parsed = new URL(href, "http://octop.local");
    for (const key of ["path", "source", "file", "filename"]) {
      const raw = parsed.searchParams.get(key);
      if (!raw) continue;
      const name = decodeLoose(raw).split(/[?#]/)[0].split(/[\\/]/).pop();
      if (name) return name;
    }
    const last = decodeLoose(parsed.pathname).split("/").pop();
    if (last) return last;
  } catch {
    /* fall through */
  }
  return href.split(/[\\/]/).pop() || href;
}

function apiPathForBlobFetch(fetchUrl: string): string {
  if (fetchUrl.startsWith("http")) {
    const parsed = new URL(fetchUrl);
    return parsed.pathname.replace(/^\/api/, "") + parsed.search;
  }
  return fetchUrl.replace(/^\/api/, "");
}

/**
 * Remote assets (agent-generated ``http://host/static/x.glb``) are usually
 * served without CORS headers, and `<model-viewer>` fetches through XHR, so a
 * direct URL fails in the browser. Route cross-origin media through the
 * same-origin backend proxy instead.
 */
function remoteProxyUrl(href: string): string | null {
  if (!/^(https?:)?\/\//i.test(href)) return null;
  try {
    const parsed = new URL(href, window.location.href);
    if (!/^https?:/.test(parsed.protocol)) return null;
    if (parsed.origin === window.location.origin) return null;
    return `/api/media/proxy?url=${encodeURIComponent(parsed.toString())}`;
  } catch {
    return null;
  }
}

interface MediaPreviewProps {
  href: string;
  kind: MediaPreviewKind;
  /** Alt text from the surrounding link label. */
  label?: string;
}

/**
 * Inline 3D / video preview inside a chat markdown link.
 *
 * JWT-protected workspace URLs cannot be used directly by `<video>` or
 * `<model-viewer>` (they only send cookies, not the Authorization header),
 * so those are fetched with `requestBlob` and exposed as an object URL.
 */
export default function MediaPreview({ href, kind, label }: MediaPreviewProps) {
  const { t } = useTranslation();
  const remoteProxy = remoteProxyUrl(href);
  const fetchHref = remoteProxy ?? href;
  const needsFetch =
    remoteProxy !== null || isDataUrl(href) || needsAuthBlobFetch(href);
  const [src, setSrc] = useState(() => (needsFetch ? "" : href));
  const [state, setState] = useState<"loading" | "ready" | "error">(
    needsFetch ? "loading" : "ready",
  );
  const [engineFailed, setEngineFailed] = useState(false);

  useEffect(() => {
    if (!needsFetch) {
      setSrc(href);
      setState("ready");
      return;
    }
    let cancelled = false;
    let objectUrl = "";
    setState("loading");
    requestBlob(apiPathForBlobFetch(fetchHref), { cache: "no-store" })
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setSrc(objectUrl);
        setState("ready");
      })
      .catch(() => {
        if (cancelled) return;
        setSrc("");
        setState("error");
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [href, fetchHref, needsFetch]);

  // model-viewer registers itself on import; load it only when a model shows up.
  useEffect(() => {
    if (kind !== "model") return;
    let cancelled = false;
    void import("@google/model-viewer").catch(() => {
      if (!cancelled) setEngineFailed(true);
    });
    return () => {
      cancelled = true;
    };
  }, [kind]);

  const filename = filenameOf(href);
  const downloadLabel = t("chat.downloadFile", "下载");

  const downloadButton = needsFetch ? (
    <AuthFileDownloadLink
      url={fetchHref}
      filename={filename}
      className={styles.download}
    >
      {downloadLabel}
    </AuthFileDownloadLink>
  ) : (
    <a
      className={styles.download}
      href={href}
      download={filename}
      target="_blank"
      rel="noreferrer"
    >
      {downloadLabel}
    </a>
  );

  const body =
    state === "loading" ? (
      <div className={styles.placeholder}>
        {t("chat.mediaLoading", "正在加载文件…")}
      </div>
    ) : state === "error" ? (
      <div className={styles.placeholder}>
        <TriangleAlert size={16} strokeWidth={1.8} />
        <span>{t("chat.mediaLoadFailed", "文件加载失败，请下载后查看")}</span>
      </div>
    ) : kind === "model" ? (
      engineFailed ? (
        <div className={styles.placeholder}>
          <TriangleAlert size={16} strokeWidth={1.8} />
          <span>
            {t("chat.modelViewerUnavailable", "3D 预览组件未能加载")}
          </span>
        </div>
      ) : (
        <model-viewer
          ref={(node) => {
            // React writes `className` onto unknown custom elements as a
            // literal `classname` attribute, which the browser ignores, so the
            // viewer would collapse to its default 300x150 box. Set the CSS
            // module class directly on the element instead.
            if (node) node.setAttribute("class", styles.viewer);
          }}
          src={src}
          alt={label || filename}
          camera-controls
          auto-rotate
          auto-rotate-delay="1200"
          interaction-prompt="none"
          shadow-intensity="0.9"
          exposure="1"
          reveal="auto"
        />
      )
    ) : (
      <video
        className={styles.video}
        src={src}
        controls
        playsInline
        preload="metadata"
      />
    );

  return (
    <div className={styles.preview}>
      <div className={styles.header}>
        <span className={styles.kindIcon} aria-hidden>
          {kind === "model" ? (
            <Box size={14} strokeWidth={1.8} />
          ) : (
            <Film size={14} strokeWidth={1.8} />
          )}
        </span>
        <span className={styles.filename} title={filename}>
          {filename}
        </span>
        {kind === "model" ? (
          <span className={styles.hint}>
            {t("chat.modelDragHint", "拖动旋转 · 滚轮缩放")}
          </span>
        ) : null}
        <span className={styles.downloadWrap}>
          <Download size={13} strokeWidth={1.8} aria-hidden />
          {downloadButton}
        </span>
      </div>
      {body}
    </div>
  );
}
