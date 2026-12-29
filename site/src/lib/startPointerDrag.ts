import type { PointerEvent } from "react";

export function startPointerDrag(event: PointerEvent<Element>) {
  try {
    event.currentTarget.setPointerCapture?.(event.pointerId);
  } catch (error) {
    // The pointer may already be inactive by the time the handler runs.
    if (error instanceof DOMException && error.name === "NotFoundError") return null;
    throw error;
  }
  return { x: event.clientX, y: event.clientY };
}
