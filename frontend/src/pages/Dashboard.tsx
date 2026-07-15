import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/useAuth";
import ConnectionCard, { Connection } from "../components/ConnectionCard";
import LiveLocationBadge from "../components/LiveLocationBadge";

export default function Dashboard() {
  const { user, logout } = useAuth();
  const [connections, setConnections] = useState<Connection[]>([]);
  const [loading, setLoading] = useState(true);

  const params = new URLSearchParams(window.location.search);
  const connected = params.get("connected");
  const connectError = params.get("connect_error");

  async function load() {
    setLoading(true);
    try {
      const data = await api.get<{ connections: Connection[] }>("/api/connections");
      setConnections(data.connections);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, []);

  return (
    <>
      <div className="topbar">
        <div className="wrap row spread">
          <div className="brand">Google Automation Hub</div>
          <div className="row">
            <LiveLocationBadge />
            <Link className="navlink" to="/explorer">API Explorer</Link>
            <Link className="navlink" to="/automation">Automation</Link>
            {user?.avatar_url && <img className="avatar" src={user.avatar_url} alt="" />}
            <span className="muted email hide-sm">{user?.email}</span>
            <button className="btn" onClick={logout}>Sign out</button>
          </div>
        </div>
      </div>

      <div className="wrap">
        {connected && <div className="banner ok">Connected {connected}. You can now use it in Automation.</div>}
        {connectError && <div className="banner err">Could not connect ({connectError}). Please try again.</div>}

        <div className="row spread" style={{ marginBottom: 16, flexWrap: "wrap", rowGap: 8 }}>
          <h2 style={{ margin: 0 }}>Your connections</h2>
          <Link className="btn primary" to="/automation">Open Automation Chat →</Link>
        </div>

        {loading ? (
          <div className="muted">Loading connections…</div>
        ) : (
          <div className="grid">
            {connections.map((conn) => (
              <ConnectionCard key={conn.service} conn={conn} onChange={load} />
            ))}
          </div>
        )}

        <p className="muted" style={{ marginTop: 24 }}>
          Each service requests only its own permissions from its provider. Disconnecting removes
          the stored authorization for that service.
        </p>
      </div>
    </>
  );
}
