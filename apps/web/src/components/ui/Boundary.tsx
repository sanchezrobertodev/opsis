"use client";

import { Component, type ReactNode } from "react";

/** Draws `fallback` in place of a part that couldn't be drawn (its file is missing or damaged), so the rest goes on. Key
 * it by the file, so another one gets its own try. */
export class Boundary extends Component<{ fallback: ReactNode; onCatch?: () => void; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch() {
    this.props.onCatch?.();
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}
