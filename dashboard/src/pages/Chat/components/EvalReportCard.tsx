import { useTranslation } from "react-i18next";
import cx from "classnames";
import type { EvalReportData, EvalCheck, EvalAttempt } from "../../../utils/toolMediaBlocks";
import styles from "./EvalReportCard.module.less";

type StatusTone = "pass" | "warn" | "fail" | "neutral";

function statusTone(status: string): StatusTone {
  switch (status) {
    case "success":
      return "pass";
    case "retry":
      return "warn";
    case "failed":
      return "fail";
    default:
      return "neutral";
  }
}

function statusLabel(status: string, t: (k: string, d: string) => string): string {
  switch (status) {
    case "success":
      return t("evalReport.statusSuccess", "通过");
    case "retry":
      return t("evalReport.statusRetry", "建议重试");
    case "failed":
      return t("evalReport.statusFailed", "失败");
    default:
      return t("evalReport.statusUnverified", "未接地");
  }
}

function CheckBadge({ check }: { check: EvalCheck }) {
  const dot = check.status === "pass" ? "✓" : check.status === "warn" ? "!" : "✕";
  return (
    <span className={cx(styles.checkBadge, styles[`tone_${check.status}`])}>
      <span className={styles.checkDot} aria-hidden>
        {dot}
      </span>
      {check.dimension}
    </span>
  );
}

function AttemptNode({ attempt, t }: { attempt: EvalAttempt; t: ReturnType<typeof useTranslation>["t"] }) {
  const tone = statusTone(attempt.status);
  const confidence = Math.round((attempt.confidence || 0) * 100);
  return (
    <div className={styles.attemptNode}>
      <div className={styles.attemptHead}>
        <span className={styles.attemptIndex}>#{attempt.index}</span>
        <span className={cx(styles.statusBadge, styles[`tone_${tone}`])}>
          {statusLabel(attempt.status, t)}
        </span>
        <span className={styles.attemptConfidence}>{t("evalReport.confidence", "置信度")} {confidence}%</span>
        {attempt.category_label && attempt.category !== "none" && (
          <span className={styles.categoryChip}>{attempt.category_label}</span>
        )}
      </div>
      {attempt.issues.length > 0 && (
        <ul className={styles.issueList}>
          {attempt.issues.map((issue, idx) => (
            <li key={idx}>{issue}</li>
          ))}
        </ul>
      )}
      {attempt.action && <div className={styles.actionTag}>{attempt.action}</div>}
    </div>
  );
}

export function EvalReportCard({ data }: { data: EvalReportData }) {
  const { t } = useTranslation();
  const final = data.final;
  const finalTone = statusTone(final.status);
  const confidence = Math.round((final.confidence || 0) * 100);
  const checks = final.checks;

  return (
    <div className={styles.card}>
      <div className={styles.header}>
        <div className={styles.headerLeft}>
          <span className={styles.title}>{t("evalReport.title", "质量评估")}</span>
          <span className={cx(styles.statusBadge, styles[`tone_${finalTone}`])}>
            {statusLabel(final.status, t)}
          </span>
          {final.category_label && final.category !== "none" && (
            <span className={styles.categoryChip}>{final.category_label}</span>
          )}
        </div>
        <div className={styles.confidenceWrap}>
          <span className={styles.confidenceLabel}>{t("evalReport.confidence", "置信度")}</span>
          <div className={styles.confidenceBar}>
            <div className={styles.confidenceFill} style={{ width: `${confidence}%` }} />
          </div>
          <span className={styles.confidenceValue}>{confidence}%</span>
        </div>
      </div>

      {checks.length > 0 && (
        <div className={styles.checks}>
          {checks.map((check) => (
            <CheckBadge key={check.dimension} check={check} />
          ))}
        </div>
      )}

      {checks.some((c) => c.note) && (
        <ul className={styles.checkNotes}>
          {checks.filter((c) => c.note).map((c) => (
            <li key={c.dimension}>
              <span className={styles.checkNoteDim}>{c.dimension}：</span>
              {c.note}
            </li>
          ))}
        </ul>
      )}

      {final.issues.length > 0 && (
        <ul className={styles.issueList}>
          {final.issues.map((issue, idx) => (
            <li key={idx}>{issue}</li>
          ))}
        </ul>
      )}

      {data.attempts.length > 1 && (
        <div className={styles.timeline}>
          <div className={styles.timelineLabel}>
            {t("evalReport.attempts", "自愈轮次")}（{data.attempts.length}）
          </div>
          {data.attempts.map((attempt) => (
            <AttemptNode key={attempt.index} attempt={attempt} t={t} />
          ))}
        </div>
      )}
    </div>
  );
}
