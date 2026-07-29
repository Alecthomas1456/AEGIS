import { Overlay, type OverlayProps } from "./Overlay";

export interface SheetProps extends Omit<OverlayProps, "placement"> {
  /** Which edge the sheet slides from. Defaults to the right. */
  side?: "right" | "bottom";
}

/** Edge-anchored panel for detail views and inspectors. */
export function Sheet({ side = "right", ...rest }: SheetProps) {
  return <Overlay {...rest} placement={side} />;
}

export default Sheet;
