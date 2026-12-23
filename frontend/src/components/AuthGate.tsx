// Route guards: signed-out users go to /login; signed-in users go to /home.
// After sign-in, the account is created once (POST /api/me) and the user picks a
// starting style before seeing anything else.

import { useAuth } from "@clerk/react";
import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useApi } from "../api";
import { StylePicker } from "../pages/StylePicker";

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="center" role="status" aria-live="polite">
      <span className="muted">{label}…</span>
    </div>
  );
}

export function RequireAuth() {
  const { isLoaded, isSignedIn } = useAuth();
  const location = useLocation();
  if (!isLoaded) return <Loading />;
  if (!isSignedIn) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <Onboarded />;
}

export function RedirectIfSignedIn({ children }: { children: ReactNode }) {
  const { isLoaded, isSignedIn } = useAuth();
  if (!isLoaded) return <Loading />;
  if (isSignedIn) return <Navigate to="/home" replace />;
  return <>{children}</>;
}

function Onboarded() {
  const api = useApi();
  const me = useQuery({
    queryKey: ["me"],
    queryFn: () => api<{ created: boolean; onboarded: boolean; style: string | null }>("/api/me", { method: "POST" }),
    staleTime: Infinity,
  });
  if (me.isPending) return <Loading label="Setting up your trader" />;
  if (me.isError)
    return (
      <div className="center error" role="alert">
        Could not load your account. Please refresh the page.
      </div>
    );
  if (!me.data.onboarded) return <StylePicker />;
  return <Outlet />;
}
