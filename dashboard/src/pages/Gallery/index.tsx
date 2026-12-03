import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router-dom";
import { Button, Modal, Segmented, Spin, Tag, Tooltip } from "antd";
import {
  Boxes,
  Download,
  ExternalLink,
  Image as ImageIcon,
  Link2,
  Play,
  RefreshCw,
  RotateCcw,
} from "lucide-react";
import { useAgent } from "../../context/AgentContext";
import { requestBlob } from "../../api/request";
import { agentMediaPreviewUrl } from "../../utils/toolMediaBlocks";
import AuthImage from "../../components/AuthImage";
import {
  type ArtifactKind,
  type GalleryItem,
  formatBytes,
  itemTimestamp,
  loadGallery,
} from "./galleryData";
import styles from "./index.module.less";

type FilterValue = "all" | ArtifactKind;

const MASCOT = "/pwa-512.png";

function useBlobUrl(url: string | null): string {
  const [src, setSrc] = useState("");
  useEffect(() => {
    if (!url) {
      setSrc("");
      return;
    }
    let cancelled = false;
    let objectUrl = "";
    setSrc("");
    requestBlob(url.replace(/^\/api/, ""), { cache: "no-store" })
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setSrc(objectUrl);
      })
      .catch(() => {
        if (!cancelled) setSrc("");
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [url]);
  return src;
}

function mediaUrl(item: GalleryItem): string | null {
  if (item.url) return item.url;
  if (!item.agentId || !item.path) return null;
  return agentMediaPreviewUrl(item.agentId, item.path);
}

function triggerDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function kindIcon(kind: ArtifactKind, size = 16) {
  if (kind === "model") return <Boxes size={size} strokeWidth={1.8} />;
  if (kind === "video") return <Play size={size} strokeWidth={1.8} />;
  return <ImageIcon size={size} strokeWidth={1.8} />;
}

function formatDate(timestamp: number | null, locale: string): string {
  const ms = itemTimestamp(timestamp);
  if (!ms) return "";
  try {
    return new Intl.DateTimeFormat(locale, {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    }).format(new Date(ms));
  } catch {
    return "";
  }
}

function ModelPreview() {
  const { t } = useTranslation();
  return (
    <div className={styles.modelPreview}>
      <Boxes size={56} strokeWidth={1.4} />
      <p>{t("gallery.modelHint")}</p>
    </div>
  );
}

export default function GalleryPage() {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const { agents, loading: agentsLoading } = useAgent();
  const [items, setItems] = useState<GalleryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<FilterValue>("all");
  const [active, setActive] = useState<GalleryItem | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [videoError, setVideoError] = useState(false);

  const refresh = useCallback(async () => {
    if (agents.length === 0) {
      setItems([]);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const next = await loadGallery(agents);
      setItems(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setItems([]);
    } finally {
      setLoading(false);
    }
  }, [agents]);

  useEffect(() => {
    if (agentsLoading) return;
    void refresh();
  }, [agentsLoading, refresh]);

  useEffect(() => {
    setVideoError(false);
  }, [active?.id]);

  const counts = useMemo(() => {
    const base: Record<FilterValue, number> = {
      all: items.length,
      model: 0,
      video: 0,
      image: 0,
    };
    for (const item of items) base[item.kind] += 1;
    return base;
  }, [items]);

  const visibleItems = useMemo(
    () => (filter === "all" ? items : items.filter((i) => i.kind === filter)),
    [filter, items],
  );

  const activeMediaUrl = active ? mediaUrl(active) : null;
  const videoBlobSrc = useBlobUrl(
    active && active.kind === "video" && !active.url ? activeMediaUrl : null,
  );
  const activeVideoSrc = active?.url ?? videoBlobSrc;

  const handleDownload = useCallback(
    async (item: GalleryItem) => {
      const url = mediaUrl(item);
      if (!url) return;
      if (item.url) {
        window.open(item.url, "_blank", "noopener,noreferrer");
        return;
      }
      setBusyId(item.id);
      try {
        const blob = await requestBlob(url.replace(/^\/api/, ""), {
          cache: "no-store",
        });
        triggerDownload(blob, item.name);
      } finally {
        setBusyId(null);
      }
    },
    [],
  );

  const handleCopy = useCallback(async (item: GalleryItem) => {
    const url = mediaUrl(item);
    if (!url) return;
    const absolute = item.url ?? `${window.location.origin}${url}`;
    try {
      await navigator.clipboard.writeText(absolute);
    } catch {
      /* clipboard unavailable */
    }
  }, []);

  const openThread = useCallback(
    (item: GalleryItem) => {
      if (!item.agentId || !item.threadId) return;
      navigate(
        `/chat/${encodeURIComponent(item.agentId)}/${encodeURIComponent(
          item.threadId,
        )}`,
      );
    },
    [navigate],
  );

  const renderCard = (item: GalleryItem) => {
    const url = mediaUrl(item);
    const isLocal = !item.url;
    return (
      <div className={styles.card} key={item.id}>
        <button
          type="button"
          className={styles.thumb}
          onClick={() => setActive(item)}
          aria-label={item.name}
        >
          {item.kind === "image" && url ? (
            <AuthImage url={url} alt={item.name} className={styles.thumbImage} />
          ) : (
            <div className={styles.thumbFallback}>
              {kindIcon(item.kind, 34)}
              <span className={styles.thumbKind}>
                {t(`gallery.kind.${item.kind}`)}
              </span>
            </div>
          )}
          <span className={styles.kindBadge}>
            {kindIcon(item.kind, 12)}
            {t(`gallery.kind.${item.kind}`)}
          </span>
        </button>
        <div className={styles.cardBody}>
          <div className={styles.cardTitle} title={item.name}>
            {item.name}
          </div>
          <div className={styles.cardMeta}>
            {item.size ? <span>{formatBytes(item.size)}</span> : null}
            <span>{formatDate(item.timestamp, i18n.language)}</span>
          </div>
          {item.threadTitle ? (
            <div className={styles.cardSource} title={item.threadTitle}>
              {t("gallery.fromThread", { title: item.threadTitle })}
            </div>
          ) : null}
        </div>
        <div className={styles.cardActions}>
          {isLocal ? (
            <Tooltip title={t("gallery.download")}>
              <Button
                size="small"
                type="text"
                icon={<Download size={14} />}
                loading={busyId === item.id}
                onClick={() => void handleDownload(item)}
              />
            </Tooltip>
          ) : (
            <Tooltip title={t("gallery.open")}>
              <Button
                size="small"
                type="text"
                icon={<ExternalLink size={14} />}
                onClick={() => void handleDownload(item)}
              />
            </Tooltip>
          )}
          <Tooltip title={t("gallery.copyLink")}>
            <Button
              size="small"
              type="text"
              icon={<Link2 size={14} />}
              onClick={() => void handleCopy(item)}
            />
          </Tooltip>
          {item.threadId ? (
            <Tooltip title={t("gallery.openThread")}>
              <Button
                size="small"
                type="text"
                icon={<RotateCcw size={14} />}
                onClick={() => openThread(item)}
              />
            </Tooltip>
          ) : null}
        </div>
      </div>
    );
  };

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <div className={styles.headerText}>
          <h1 className={styles.title}>{t("gallery.title")}</h1>
          <p className={styles.subtitle}>{t("gallery.subtitle")}</p>
        </div>
        <div className={styles.headerActions}>
          <span className={styles.total}>
            {t("gallery.count", { count: counts.all })}
          </span>
          <Button
            icon={<RefreshCw size={14} />}
            loading={loading}
            onClick={() => void refresh()}
          >
            {t("gallery.refresh")}
          </Button>
        </div>
      </header>

      <div className={styles.toolbar}>
        <Segmented<FilterValue>
          value={filter}
          onChange={(value) => setFilter(value)}
          options={[
            {
              value: "all",
              label: `${t("gallery.filterAll")} ${counts.all}`,
            },
            {
              value: "model",
              label: `${t("gallery.filterModel")} ${counts.model}`,
            },
            {
              value: "video",
              label: `${t("gallery.filterVideo")} ${counts.video}`,
            },
            {
              value: "image",
              label: `${t("gallery.filterImage")} ${counts.image}`,
            },
          ]}
        />
      </div>

      {loading ? (
        <div className={styles.stateBox}>
          <Spin />
          <span>{t("gallery.loading")}</span>
        </div>
      ) : error ? (
        <div className={styles.stateBox}>
          <span>{t("gallery.loadFailed")}</span>
          <Button size="small" onClick={() => void refresh()}>
            {t("gallery.retry")}
          </Button>
        </div>
      ) : visibleItems.length === 0 ? (
        <div className={styles.empty}>
          <img src={MASCOT} alt="" className={styles.emptyMark} />
          <p className={styles.emptyTitle}>{t("gallery.emptyTitle")}</p>
          <p className={styles.emptyHint}>
            {filter === "all"
              ? t("gallery.emptyHint")
              : t("gallery.emptyFilterHint")}
          </p>
          <Link to="/chat">
            <Button type="primary">{t("gallery.goChat")}</Button>
          </Link>
        </div>
      ) : (
        <div className={styles.grid}>{visibleItems.map(renderCard)}</div>
      )}

      <Modal
        open={Boolean(active)}
        onCancel={() => setActive(null)}
        footer={null}
        width={720}
        destroyOnClose
        title={
          active ? (
            <span className={styles.modalTitle}>
              {kindIcon(active.kind, 14)}
              <span className={styles.modalName} title={active.name}>
                {active.name}
              </span>
              <Tag className={styles.modalTag}>
                {t(`gallery.kind.${active.kind}`)}
              </Tag>
            </span>
          ) : null
        }
      >
        {active ? (
          <div className={styles.previewBody}>
            {active.kind === "image" && activeMediaUrl ? (
              <AuthImage
                url={activeMediaUrl}
                alt={active.name}
                className={styles.previewImage}
              />
            ) : active.kind === "video" && activeVideoSrc ? (
              <video
                className={styles.previewVideo}
                src={activeVideoSrc}
                controls
                autoPlay
                playsInline
                onError={() => setVideoError(true)}
              />
            ) : active.kind === "video" && videoError ? (
              <div className={styles.stateBox}>
                <span>{t("gallery.videoUnavailable")}</span>
                {activeMediaUrl ? (
                  <Button
                    size="small"
                    onClick={() =>
                      window.open(activeMediaUrl, "_blank", "noopener,noreferrer")
                    }
                  >
                    {t("gallery.open")}
                  </Button>
                ) : null}
              </div>
            ) : active.kind === "video" ? (
              <div className={styles.stateBox}>
                <Spin />
                <span>{t("gallery.loadingMedia")}</span>
              </div>
            ) : (
              <ModelPreview />
            )}
            <div className={styles.previewMeta}>
              {active.path ? <code>{active.path}</code> : null}
              <span>
                {[
                  active.agentName,
                  formatBytes(active.size),
                  formatDate(active.timestamp, i18n.language),
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
            </div>
            <div className={styles.previewActions}>
              <Button
                type="primary"
                icon={<Download size={14} />}
                loading={busyId === active.id}
                onClick={() => void handleDownload(active)}
              >
                {active.url ? t("gallery.open") : t("gallery.download")}
              </Button>
              <Button
                icon={<Link2 size={14} />}
                onClick={() => void handleCopy(active)}
              >
                {t("gallery.copyLink")}
              </Button>
              {active.threadId ? (
                <Button
                  icon={<RotateCcw size={14} />}
                  onClick={() => openThread(active)}
                >
                  {t("gallery.openThread")}
                </Button>
              ) : null}
            </div>
          </div>
        ) : null}
      </Modal>
    </div>
  );
}
