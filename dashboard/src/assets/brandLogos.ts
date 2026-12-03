import logoDark from "./logo-horizontal-dark.png";
import logoWhite from "./logo-horizontal-white.png";

/**
 * MeshPop wordmarks.
 *
 * Imported from `src/assets` (not `public/`) on purpose: Vite emits them with a
 * content hash, so a rebuilt logo can never be shadowed by an old browser /
 * service-worker cache of `logo_horizontal_*.png`.
 */
export const BRAND_LOGO_DARK = logoDark;
export const BRAND_LOGO_WHITE = logoWhite;

export function brandLogo(isDark: boolean): string {
  return isDark ? BRAND_LOGO_WHITE : BRAND_LOGO_DARK;
}
