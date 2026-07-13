import { useEffect, useState } from "react";
import { api } from "../api/client";

export interface ConversationSummary {
  conversation_id: string;
  title?: string | null;
  updated_at?: string | null;
}

// A short relative date ("Today", "Yesterday", "Jun 4") for a sidebar row.
function fmtWhen(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  if (sameDay) return "Today";
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (d.toDateString() === yesterday.toDateString()) return "Yesterday";
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export default function ChatSidebar({
  activeId,
  refreshKey,
  open,
  onClose,
  onSelect,
  onNewChat,
  onOpenMemory,
}: {
  activeId: string | null;
  refreshKey: number; // bump to force a re-fetch (e.g. after a new conversation is created)
  open: boolean;
  onClose: () => void;
  onSelect: (id: string) => void;
  onNewChat: () => void;
  onOpenMemory: () => void;
}) {
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);

  function refresh() {
    api
      .get<{ conversations: ConversationSummary[] }>("/api/chat/conversations")
      .then((data) => setConversations(data.conversations || []))
      .catch(() => {
        /* best-effort: an empty sidebar is better than a crash */
      });
  }

  useEffect(refresh, [refreshKey]);

  function removeConversation(id: string, e: React.MouseEvent) {
    e.stopPropagation();
    setConversations((prev) => prev.filter((c) => c.conversation_id !== id));
    api
      .del(`/api/chat/conversations/${id}`)
      .catch(() => {
        /* best-effort: row already dropped from the UI */
      });
    if (id === activeId) onNewChat();
  }

  return (
    <>
      {open && <div className="sidebar-overlay" onClick={onClose} />}
      <aside className={`chat-sidebar ${open ? "open" : ""}`}>
        <button type="button" className="sidebar-new-btn" onClick={onNewChat}>
          + New chat
        </button>
        <div className="sidebar-list">
          {conversations.length === 0 && <div className="sidebar-empty muted">No chats yet</div>}
          {conversations.map((c) => (
            <button
              key={c.conversation_id}
              type="button"
              className={`sidebar-item ${c.conversation_id === activeId ? "active" : ""}`}
              onClick={() => onSelect(c.conversation_id)}
            >
              <span className="sidebar-item-title">{c.title || "New chat"}</span>
              <span className="sidebar-item-when">{fmtWhen(c.updated_at)}</span>
              <span
                role="button"
                aria-label="Delete chat"
                className="sidebar-item-del"
                onClick={(e) => removeConversation(c.conversation_id, e)}
              >
                🗑
              </span>
            </button>
          ))}
        </div>
        <div className="sidebar-footer">
          <button type="button" className="sidebar-memory-btn" onClick={onOpenMemory}>
            🧠 What I remember
          </button>
        </div>
      </aside>
    </>
  );
}
