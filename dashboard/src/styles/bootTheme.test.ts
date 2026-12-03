import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { THEME_STORAGE_KEY } from "./themePalettes";

const INDEX_HTML = readFileSync(resolve(__dirname, "../../index.html"), "utf8");
const MIGRATION_KEY = "octop:theme-brand-v2";

function bootThemeScript(): string {
  const match = INDEX_HTML.match(
    /<script id="octop-boot-theme">([\s\S]*?)<\/script>/,
  );
  if (!match) {
    throw new Error("octop-boot-theme script missing from index.html");
  }
  return match[1];
}

function stubMatchMedia(systemDark: boolean): void {
  window.matchMedia = ((query: string) => ({
    matches: query.includes("prefers-color-scheme: dark") ? systemDark : false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as typeof window.matchMedia;
}

describe("index.html boot theme", () => {
  const originalMatchMedia = window.matchMedia;

  beforeEach(() => {
    localStorage.removeItem(THEME_STORAGE_KEY);
    localStorage.removeItem("octop:ui-palette");
    localStorage.removeItem(MIGRATION_KEY);
    localStorage.removeItem("octop:theme-brand-v1");
    document.documentElement.removeAttribute("data-theme");
    document.documentElement.removeAttribute("data-palette");
    stubMatchMedia(true);
  });

  afterEach(() => {
    window.matchMedia = originalMatchMedia;
    localStorage.removeItem(THEME_STORAGE_KEY);
    localStorage.removeItem("octop:ui-palette");
    localStorage.removeItem(MIGRATION_KEY);
    localStorage.removeItem("octop:theme-brand-v1");
    document.documentElement.removeAttribute("data-theme");
    document.documentElement.removeAttribute("data-palette");
  });

  it("styles the splash from data-theme, not OS color scheme", () => {
    expect(INDEX_HTML).toContain('html[data-theme="dark"] #octop-boot');
    expect(INDEX_HTML).not.toMatch(
      /@media \(prefers-color-scheme: dark\)[\s\S]*#octop-boot/,
    );
  });

  it("uses the white vertical mark in dark mode", () => {
    expect(INDEX_HTML).toContain('src="%BASE_URL%logo_vertical_white.svg"');
    expect(INDEX_HTML).toContain(
      'html[data-theme="dark"] .octop-boot-logo--dark',
    );
  });

  it("points the tab icon at the brand-named favicon", () => {
    // Same-name `favico.svg` keeps serving the cached Octop mark after a
    // rebrand, so the link must reference the renamed file.
    expect(INDEX_HTML).toContain('href="%BASE_URL%favico-meshpop.svg"');
  });

  it("migrates the old light + rose factory default to light + cyber-teal", () => {
    localStorage.setItem(
      THEME_STORAGE_KEY,
      JSON.stringify({ preference: "light", palette: "rose" }),
    );
    eval(bootThemeScript());
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(document.documentElement.getAttribute("data-palette")).toBe("teal");
    expect(localStorage.getItem(MIGRATION_KEY)).toBe("1");
    expect(JSON.parse(localStorage.getItem(THEME_STORAGE_KEY) || "{}")).toEqual({
      preference: "light",
      palette: "teal",
    });
  });

  it("migrates the previous dark + teal brand default to light", () => {
    localStorage.setItem(
      THEME_STORAGE_KEY,
      JSON.stringify({ preference: "dark", palette: "teal" }),
    );
    eval(bootThemeScript());
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(JSON.parse(localStorage.getItem(THEME_STORAGE_KEY) || "{}")).toEqual({
      preference: "light",
      palette: "teal",
    });
  });

  it("keeps a light preference that is not the old rose default", () => {
    localStorage.setItem(
      THEME_STORAGE_KEY,
      JSON.stringify({ preference: "light", palette: "indigo" }),
    );
    eval(bootThemeScript());
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(document.documentElement.getAttribute("data-palette")).toBe("indigo");
  });

  it("honors a stored dark preference when the palette is not the brand default", () => {
    stubMatchMedia(false);
    localStorage.setItem(
      THEME_STORAGE_KEY,
      JSON.stringify({ preference: "dark", palette: "indigo" }),
    );
    eval(bootThemeScript());
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  });

  it("defaults to light + cyber-teal when nothing is stored", () => {
    stubMatchMedia(true);
    eval(bootThemeScript());
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(document.documentElement.getAttribute("data-palette")).toBe("teal");
  });

  it("follows the OS when the stored preference is system", () => {
    localStorage.setItem(
      THEME_STORAGE_KEY,
      JSON.stringify({ preference: "system", palette: "teal" }),
    );
    eval(bootThemeScript());
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");

    document.documentElement.removeAttribute("data-theme");
    stubMatchMedia(false);
    eval(bootThemeScript());
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  });

  it("migrates a legacy plain theme string", () => {
    localStorage.setItem(THEME_STORAGE_KEY, "light");
    eval(bootThemeScript());
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  });
});
