import { Navigate, Route, Routes } from "react-router-dom";
import { RedirectIfSignedIn, RequireAuth } from "./components/AuthGate";
import { Layout } from "./components/Layout";
import { Home } from "./pages/Home";
import { Landing, Login, Signup } from "./pages/Public";
import { Schedule } from "./pages/Schedule";
import { Settings } from "./pages/Settings";
import { Strategy } from "./pages/Strategy";

export function AppRoutes() {
  return (
    <Routes>
      <Route
        path="/"
        element={
          <RedirectIfSignedIn>
            <Landing />
          </RedirectIfSignedIn>
        }
      />
      <Route
        path="/login/*"
        element={
          <RedirectIfSignedIn>
            <Login />
          </RedirectIfSignedIn>
        }
      />
      <Route
        path="/signup/*"
        element={
          <RedirectIfSignedIn>
            <Signup />
          </RedirectIfSignedIn>
        }
      />
      <Route element={<RequireAuth />}>
        <Route element={<Layout />}>
          <Route path="/home" element={<Home />} />
          <Route path="/strategy" element={<Strategy />} />
          <Route path="/schedule" element={<Schedule />} />
          <Route path="/settings" element={<Settings />} />
        </Route>
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
