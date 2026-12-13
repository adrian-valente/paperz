/**
 * The paper pages' toast state: `useToast` owns the timer (held while the toast is hovered or
 * focused) and returns the element to render, so it survives an in-place page switch (the
 * reference page becoming the paper page). The `Toast` card itself lives in `paper-toast.tsx`.
 */

import { createElement, useEffect, useState, type ReactNode } from "react";

import { ToastCard } from "@/components/papers/paper-toast";

/** How long a toast stays, and the longer hold when it carries a link. */
export const TOAST_MS = 2400;
export const LINK_TOAST_MS = 6000;

interface ToastState {
  content: ReactNode;
  ms: number;
}

/** A toast with a timer (held while hovered or focused); `element` renders when one is up. */
export function useToast() {
  const [toast, setToast] = useState<ToastState | null>(null);
  const [held, setHeld] = useState(false);

  useEffect(() => {
    if (toast === null || held) return;
    const timer = setTimeout(() => setToast(null), toast.ms);
    return () => clearTimeout(timer);
  }, [toast, held]);

  const show = (content: ReactNode, ms = TOAST_MS) => setToast({ content, ms });
  const element =
    toast !== null ? createElement(ToastCard, { message: toast.content, onHold: setHeld }) : null;
  return { show, element };
}

export type PaperToast = ReturnType<typeof useToast>;
