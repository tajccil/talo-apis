import { useState } from "react";
import { api } from "../api/client";

export interface Connection {
  service: string;
  label: string;
  description?: string;
  provider: string;
  requires_oauth: boolean;
  connected: boolean;
  status: string;
  granted_scopes: string[];
  last_synced_at?: string | null;
}

const PROVIDER_LABEL: Record<string, string> = {
  google: "Google",
  microsoft: "Microsoft",
};

export default function ConnectionCard({ conn, onChange }: { conn: Connection; onChange: () => void }) {
  const [busy, setBusy] = useState(false);

  async function connect() {
    setBusy(true);
    try {
      const data = await api.post<{ requires_oauth: boolean; authorization_url?: string }>(
        `/api/connections/${conn.service}/connect`,
        { return_to: window.location.origin }
      );
      if (data.authorization_url) {
        window.location.href = data.authorization_url; // incremental consent
      } else {
        onChange();
      }
    } finally {
      setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    try {
      await api.post(`/api/connections/${conn.service}/disconnect`);
      onChange();
    } finally {
      setBusy(false);
    }
  }

  const pill = conn.connected
    ? conn.status === "expired"
      ? <span className="pill exp">● Expired</span>
      : <span className="pill ok">● Connected</span>
    : <span className="pill no">○ Not connected</span>;

  return (
    <div className="card">
      <div className="row spread">
        <h3>{conn.label}</h3>
        {pill}
      </div>
      <div className="muted" style={{ fontSize: 12, textTransform: "uppercase", letterSpacing: 0.5 }}>
        {PROVIDER_LABEL[conn.provider] || conn.provider}
      </div>
      <div className="muted" style={{ fontSize: 13 }}>{conn.description}</div>

      {conn.connected && conn.granted_scopes.length > 0 && (
        <div className="scopes">
          <b>Permissions:</b> {conn.granted_scopes.map((s) => s.split("/").pop()).join(", ")}
        </div>
      )}
      {conn.last_synced_at && (
        <div className="muted" style={{ fontSize: 12 }}>
          Last updated: {new Date(conn.last_synced_at).toLocaleString()}
        </div>
      )}

      <div className="row" style={{ marginTop: "auto" }}>
        {!conn.requires_oauth ? (
          <span className="muted" style={{ fontSize: 13 }}>
            {conn.connected ? "Available (server API key)" : "Not configured on server"}
          </span>
        ) : conn.connected ? (
          <>
            <button className="btn" disabled={busy} onClick={connect}>Reconnect</button>
            <button className="btn danger" disabled={busy} onClick={disconnect}>Disconnect</button>
          </>
        ) : (
          <button className="btn primary" disabled={busy} onClick={connect}>Connect</button>
        )}
      </div>
    </div>
  );
}
