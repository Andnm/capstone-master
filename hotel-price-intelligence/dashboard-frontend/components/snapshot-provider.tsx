"use client";
// React context that exposes the serving snapshot identity
import { createContext, useContext } from "react";
import { getDashboardConfig } from "@/lib/api";
import { useApi, type ApiState } from "@/lib/use-api";
import type { DashboardConfig } from "@/types";

type SnapshotState = ApiState<DashboardConfig> & { reload: () => void };
const SnapshotContext = createContext<SnapshotState | null>(null);

export function SnapshotProvider({ children }: { children: React.ReactNode }) {
  const state = useApi<DashboardConfig>("config", (signal) => getDashboardConfig(signal));
  return <SnapshotContext.Provider value={state}>{children}</SnapshotContext.Provider>;
}

export function useSnapshot(): SnapshotState {
  const value = useContext(SnapshotContext);
  if (!value) throw new Error("useSnapshot phải nằm trong SnapshotProvider");
  return value;
}
