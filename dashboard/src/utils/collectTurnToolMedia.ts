import type { ChatMessage } from "../pages/Chat/hooks/useChat";
import type { AssistantTurnSplit } from "../pages/Chat/utils/messageContent";
import {
  collectToolMediaFromToolData,
  type EvalReportData,
  type ToolMediaItem,
} from "./toolMediaBlocks";

export type TurnToolMedia = {
  images: ToolMediaItem[];
  videos: ToolMediaItem[];
  files: Array<{ url: string; filename?: string }>;
  evalReports: EvalReportData[];
};

export function collectTurnToolMedia(
  split: AssistantTurnSplit,
  agentId?: string | null,
): TurnToolMedia {
  const images: ToolMediaItem[] = [];
  const videos: ToolMediaItem[] = [];
  const files: Array<{ url: string; filename?: string }> = [];
  const evalReports: EvalReportData[] = [];

  for (const msg of split?.tools ?? []) {
    const owner = msg.speakerAgentId?.trim() || agentId;
    const batch = collectToolMediaFromToolData(
      msg.toolData,
      owner,
      msg.attachments,
    );
    images.push(...batch.images);
    videos.push(...batch.videos);
    files.push(...batch.files);
    if (batch.evalReport) evalReports.push(batch.evalReport);
  }

  return { images, videos, files, evalReports };
}

export function collectMessageToolMedia(
  message: ChatMessage,
  agentId?: string | null,
): TurnToolMedia {
  const batch = collectToolMediaFromToolData(
    message.toolData,
    agentId,
    message.attachments,
  );
  return {
    images: batch.images,
    videos: batch.videos,
    files: batch.files,
    evalReports: batch.evalReport ? [batch.evalReport] : [],
  };
}
