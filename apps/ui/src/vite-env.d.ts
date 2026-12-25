/// <reference types="vite/client" />

import "react";

declare module "react" {
  interface HTMLAttributes<T> {
    popover?: "auto" | "manual" | undefined;
    onToggle?: ReactEventHandler<T> | undefined;
  }
}
