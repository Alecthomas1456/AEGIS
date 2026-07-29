import { Overlay, type OverlayProps } from "./Overlay";

export type ModalProps = Omit<OverlayProps, "placement">;

/** Centred dialog. Escape closes, backdrop click closes, focus is trapped. */
export function Modal(props: ModalProps) {
  return <Overlay {...props} placement="center" />;
}

export default Modal;
