import { useEffect } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { useAuth } from "./auth/useAuth";
import { startTracking, stopTracking } from "./geolocation";
import Landing from "./pages/Landing";
import Dashboard from "./pages/Dashboard";
import AutomationChat from "./pages/AutomationChat";
import ApiExplorer from "./pages/ApiExplorer";

function Protected({ children }: { children: JSX.Element }) {
  const { user, loading } = useAuth();
  if (loading) return <div className="center muted">Loading…</div>;
  if (!user) return <Navigate to="/" replace />;
  return children;
}

export default function App() {
  const { user, loading } = useAuth();

  // Live-location tracking runs whenever someone is signed in, on every page,
  // so the assistant always has a current position. Stops on sign-out.
  useEffect(() => {
    if (!user) return;
    startTracking();
    return () => stopTracking();
  }, [user]);

  return (
    <Routes>
      <Route
        path="/"
        element={loading ? <div className="center muted">Loading…</div> : user ? <Navigate to="/dashboard" replace /> : <Landing />}
      />
      <Route
        path="/dashboard"
        element={
          <Protected>
            <Dashboard />
          </Protected>
        }
      />
      <Route
        path="/automation"
        element={
          <Protected>
            <AutomationChat />
          </Protected>
        }
      />
      {/* Reference/dev console for every backend endpoint. Public on purpose so
          the auth routes (register/login) can be exercised without a session. */}
      <Route path="/explorer" element={<ApiExplorer />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
