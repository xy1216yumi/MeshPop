import { describe, expect, it } from "vitest";
import {
  artifactKind,
  dedupeItems,
  extensionOf,
  fileNameOf,
  formatBytes,
  itemTimestamp,
  remoteAssetsInText,
  sortItems,
  type GalleryItem,
} from "./galleryData";

function item(overrides: Partial<GalleryItem>): GalleryItem {
  return {
    id: "a\u0000x.glb",
    kind: "model",
    name: "x.glb",
    path: "outbound/x.glb",
    url: null,
    agentId: "a",
    agentName: "3D 专家",
    threadId: null,
    threadTitle: null,
    size: null,
    timestamp: null,
    origin: "workspace",
    ...overrides,
  };
}

describe("galleryData", () => {
  it("classifies files by extension", () => {
    expect(artifactKind("model.glb")).toBe("model");
    expect(artifactKind("preview.MP4")).toBe("video");
    expect(artifactKind("photo.jpeg")).toBe("image");
    expect(artifactKind("notes.md")).toBeNull();
    expect(artifactKind("no-extension")).toBeNull();
  });

  it("extracts extensions and file names from workspace paths", () => {
    expect(extensionOf("inbound/scan.png")).toBe(".png");
    expect(extensionOf("C:\\work\\out\\model.GLB")).toBe(".glb");
    expect(extensionOf("/outbound/3d/render.mp4?token=1")).toBe(".mp4");
    expect(extensionOf("outbound/a.b")).toBe(".b");
    expect(fileNameOf("outbound/3d/my%20model.glb")).toBe("my model.glb");
  });

  it("formats sizes for the card meta", () => {
    expect(formatBytes(900)).toBe("900 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(5 * 1024 * 1024)).toBe("5.0 MB");
    expect(formatBytes(null)).toBe("");
  });

  it("normalizes second and millisecond timestamps", () => {
    expect(itemTimestamp(1_760_000_000)).toBe(1_760_000_000_000);
    expect(itemTimestamp(1_760_000_000_000)).toBe(1_760_000_000_000);
    expect(itemTimestamp(null)).toBeNull();
    expect(itemTimestamp(0)).toBeNull();
  });

  it("dedupes by agent + path and keeps richer metadata", () => {
    const workspaceItem = item({ size: 1024, timestamp: 1000 });
    const chatItem = item({
      origin: "chat",
      threadId: "t1",
      threadTitle: "第一只小恐龙",
    });
    const merged = dedupeItems([workspaceItem, chatItem]);
    expect(merged).toHaveLength(1);
    expect(merged[0].size).toBe(1024);
    expect(merged[0].threadTitle).toBe("第一只小恐龙");
  });

  it("finds remote 3D assets in tool output text", () => {
    const text = JSON.stringify({
      model_url: "http://gateway.example.com:10049/static/sample-9c488012.glb",
      video_url: "http://gateway.example.com:10049/static/sample-preview.mp4",
      message: "done, see https://example.com/help for details",
    });
    const assets = remoteAssetsInText(text);
    expect(assets.map((asset) => asset.kind)).toEqual(["model", "video"]);
    expect(assets[0].url).toBe("http://gateway.example.com:10049/static/sample-9c488012.glb");
  });

  it("ignores markdown-wrapped links that only look like media", () => {
    const text =
      "模型：http://gateway.example.com:10049/static/a.glb · [预览视频](http://gateway.example.com:10049/static/a.mp4)";
    const assets = remoteAssetsInText(text);
    expect(assets.map((asset) => asset.url)).toEqual([
      "http://gateway.example.com:10049/static/a.glb",
      "http://gateway.example.com:10049/static/a.mp4",
    ]);
  });

  it("sorts newest first and falls back to name order", () => {
    const older = item({ id: "a\u0000old.glb", name: "old.glb", timestamp: 100 });
    const newer = item({ id: "a\u0000new.glb", name: "new.glb", timestamp: 200 });
    const undatedA = item({ id: "a\u0000a.glb", name: "a.glb" });
    const undatedB = item({ id: "a\u0000b.glb", name: "b.glb" });
    const sorted = sortItems([older, undatedB, newer, undatedA]);
    expect(sorted.map((i) => i.name)).toEqual([
      "new.glb",
      "old.glb",
      "a.glb",
      "b.glb",
    ]);
  });
});
