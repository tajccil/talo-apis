import { useEffect, useState } from "react";
import { api } from "../api/client";

// A stable, durable fact the assistant remembers long-term (see
// backend/app/models/user_memory.py) — surfaced here so "the AI just
// remembers me" isn't a black box: the user can see and remove what's been
// inferred about them.
export interface UserMemory {
  memory_id: string;
  category: string;
  content: string;
  confidence_score?: number;
  source?: "extracted" | "manual";
}

export default function MemoryPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [memories, setMemories] = useState<UserMemory[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setLoading(true);
    setError(null);
    api
      .get<{ memories: UserMemory[] }>("/api/chat/memory")
      .then((data) => setMemories(data.memories || []))
      .catch((err: any) => setError(err?.payload?.message || "Couldn't load your memory."))
      .finally(() => setLoading(false));
  }, [open]);

  function remove(id: string) {
    setMemories((prev) => prev.filter((m) => m.memory_id !== id));
    api.del(`/api/chat/memory/${id}`).catch(() => {
      /* best-effort: the row is already gone from the UI */
    });
  }

  if (!open) return null;

  return (
    <>
      <div className="sidebar-overlay" onClick={onClose} />
      <aside className="memory-panel" role="dialog" aria-label="What I remember about you">
        <div className="memory-panel-header">
          <span>🧠 What I remember</span>
          <button type="button" className="icon-btn" aria-label="Close" onClick={onClose}>✕</button>
        </div>
        <div className="memory-panel-body">
          {loading && <div className="muted small">Loading…</div>}
          {error && <div className="tone-err small">{error}</div>}
          {!loading && !error && memories.length === 0 && (
            <div className="muted small">Nothing remembered yet — as you chat, stable facts (like preferences or connected services) will show up here.</div>
          )}
          {memories.map((m) => (
            <div key={m.memory_id} className="memory-row">
              <div>
                <span className="memory-category">{m.category.replace(/_/g, " ")}</span>
                <span className="memory-content">{m.content}</span>
              </div>
              <button
                type="button"
                className="memory-del"
                aria-label={`Forget: ${m.content}`}
                onClick={() => remove(m.memory_id)}
              >
                🗑
              </button>
            </div>
          ))}
        </div>
      </aside>
    </>
  );
}
