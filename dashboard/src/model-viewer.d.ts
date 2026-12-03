/**
 * `@google/model-viewer` ships a web component, so TypeScript needs the tag
 * declared before it can appear in JSX.
 */
import type * as React from "react";

type ModelViewerAttributes = React.HTMLAttributes<HTMLElement> & {
  src?: string;
  alt?: string;
  poster?: string;
  "auto-rotate"?: boolean | "";
  "auto-rotate-delay"?: string | number;
  "camera-controls"?: boolean | "";
  "touch-action"?: string;
  ar?: boolean | "";
  "ar-modes"?: string;
  "shadow-intensity"?: string | number;
  "shadow-softness"?: string | number;
  exposure?: string | number;
  "environment-image"?: string;
  "skybox-image"?: string;
  "camera-orbit"?: string;
  "min-camera-orbit"?: string;
  "max-camera-orbit"?: string;
  "field-of-view"?: string;
  "interaction-prompt"?: string;
  loading?: string;
  reveal?: string;
};

declare module "react" {
  namespace JSX {
    interface IntrinsicElements {
      "model-viewer": React.DetailedHTMLProps<
        ModelViewerAttributes,
        HTMLElement
      >;
    }
  }
}
