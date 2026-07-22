"""Microsoft To Do connector: read (Tasks.Read) and write (Tasks.ReadWrite).

Read task lists and their tasks; create a task or mark one complete. Both writes
go through preview + explicit approval. When a list is not named, actions target
the account's default To Do list (``wellKnownListName == 'defaultList'``).
"""
from __future__ import annotations

from app.integrations.core.base_connector import READ, WRITE
from app.integrations.core.permission_policy import IntegrationError
from app.integrations.microsoft.graph_client import clamp_top
from app.integrations.microsoft.outlook_calendar_connector import MicrosoftConnector


def _normalize_list(lst: dict) -> dict:
    return {
        "id": lst.get("id"),
        "name": lst.get("displayName"),
        "is_default": lst.get("wellKnownListName") == "defaultList",
        "provider": "microsoft",
    }


def _normalize_task(task: dict) -> dict:
    due = (task.get("dueDateTime") or {}).get("dateTime")
    return {
        "id": task.get("id"),
        "title": task.get("title"),
        "status": task.get("status"),
        "is_completed": task.get("status") == "completed",
        "due": due,
        "provider": "microsoft",
    }


class MicrosoftTodoConnector(MicrosoftConnector):
    key = "microsoft_todo"
    label = "Microsoft To Do"
    service_key = "microsoft_todo"

    CAPABILITIES = [
        {"name": "list_task_lists", "mode": READ,
         "description": "List Microsoft To Do task lists.",
         "params": {}},
        {"name": "list_tasks", "mode": READ,
         "description": "List tasks in a To Do list (defaults to your main list).",
         "params": {"list_id": "string (optional)", "max_results": "int <= 50"}},
        {"name": "create_task", "mode": WRITE,
         "description": "Create a Microsoft To Do task. Requires explicit approval.",
         "params": {"title": "string", "body": "string", "due": "ISO 8601 date (optional)",
                    "list_id": "string (optional)"}},
        {"name": "complete_task", "mode": WRITE,
         "description": "Mark a Microsoft To Do task complete. Requires explicit approval.",
         "params": {"task_id": "string", "list_id": "string (optional)"}},
        {"name": "update_task", "mode": WRITE,
         "description": "Update a Microsoft To Do task's title/notes. Requires explicit approval.",
         "params": {"task_id": "string", "title": "string", "notes": "string",
                    "list_id": "string (optional)"}},
        {"name": "delete_task", "mode": WRITE,
         "description": "Delete a Microsoft To Do task. Requires explicit approval.",
         "params": {"task_id": "string", "list_id": "string (optional)"}},
    ]

    # Background knowledge sync. To Do has no single delta feed (it's two-level:
    # lists, then tasks per list), so this is a custom snapshot fetch — dedup via
    # KnowledgeItem.content_hash makes re-fetching each tick idempotent.
    SYNC_SOURCES = [
        {
            "resource": "tasks",
            "item_type": "task",
            "cursor_type": "custom",
            "normalize": "sync_normalize_task",
            "requires_scope": ["Tasks.Read"],
        },
    ]

    def sync_normalize_task(self, raw: dict) -> dict | None:
        from app.integrations.microsoft import sync_normalizers
        return sync_normalizers.normalize_task(raw)

    def sync_fetch_page(self, cfg: dict, cursor):
        """Return (items, next_cursor, cursor_kind, done). One snapshot pass over
        every list's tasks; each task is tagged with its ``_list_id`` for the
        normalizer."""
        client = self._graph()
        lists = client.get("/me/todo/lists", params={"$top": 50}).get("value", [])
        items = []
        for lst in lists:
            list_id = lst.get("id")
            if not list_id:
                continue
            tasks = client.get(f"/me/todo/lists/{list_id}/tasks", params={"$top": 50}).get("value", [])
            for task in tasks:
                tagged = dict(task)
                tagged["_list_id"] = list_id
                items.append(tagged)
        return items, None, "timestamp", True

    def _resolve_list_id(self, list_id: str | None) -> str:
        if list_id:
            return list_id
        lists = self._graph().get("/me/todo/lists", params={"$top": 50}).get("value", [])
        if not lists:
            raise IntegrationError("No Microsoft To Do lists were found for this account.")
        default = next((l for l in lists if l.get("wellKnownListName") == "defaultList"), None)
        return (default or lists[0]).get("id")

    # --- read ---
    def read_list_task_lists(self, params: dict) -> dict:
        data = self._graph().get("/me/todo/lists", params={"$top": 50})
        lists = [_normalize_list(l) for l in data.get("value", [])]
        return {"lists": lists, "count": len(lists)}

    def read_list_tasks(self, params: dict) -> dict:
        list_id = self._resolve_list_id(params.get("list_id"))
        data = self._graph().get(
            f"/me/todo/lists/{list_id}/tasks",
            params={"$top": clamp_top(params.get("max_results"), ceiling=50)},
        )
        tasks = [_normalize_task(t) for t in data.get("value", [])]
        return {"list_id": list_id, "tasks": tasks, "count": len(tasks)}

    # --- write: create ---
    def preview_create_task(self, params: dict) -> dict:
        return {
            "summary": "Create a Microsoft To Do task",
            "title": params.get("title"),
            "body": params.get("body"),
            "due": params.get("due"),
            "list_id": params.get("list_id") or "(your default list)",
            "warning": "Approving this will add a real task to your Microsoft To Do.",
        }

    def execute_create_task(self, params: dict) -> dict:
        title = (params.get("title") or "").strip()
        if not title:
            raise IntegrationError("'title' is required to create a task.")
        list_id = self._resolve_list_id(params.get("list_id"))
        body: dict = {"title": title}
        if params.get("body"):
            body["body"] = {"content": params["body"], "contentType": "text"}
        if params.get("due"):
            body["dueDateTime"] = {"dateTime": params["due"], "timeZone": "UTC"}
        created = self._graph().post(f"/me/todo/lists/{list_id}/tasks", json=body)
        result = _normalize_task(created)
        result["list_id"] = list_id
        result["_audit"] = {"status": "created", "task_id": result["id"], "list_id": list_id}
        return result

    # --- write: complete ---
    def preview_complete_task(self, params: dict) -> dict:
        return {
            "summary": "Mark a Microsoft To Do task complete",
            "task_id": params.get("task_id"),
            "list_id": params.get("list_id") or "(your default list)",
            "warning": "Approving this will mark the task complete in your Microsoft To Do.",
        }

    def execute_complete_task(self, params: dict) -> dict:
        task_id = params.get("task_id")
        if not task_id:
            raise IntegrationError("'task_id' is required.")
        list_id = self._resolve_list_id(params.get("list_id"))
        updated = self._graph().patch(
            f"/me/todo/lists/{list_id}/tasks/{task_id}", json={"status": "completed"},
        )
        result = _normalize_task(updated)
        result["list_id"] = list_id
        result["_audit"] = {"status": "completed", "task_id": task_id, "list_id": list_id}
        return result

    # --- write: update ---
    # `notes` mirrors the Google Tasks param name so one compiled payload drives
    # both providers' twin (Graph calls it the task `body`).
    def preview_update_task(self, params: dict) -> dict:
        return {
            "summary": "Update a Microsoft To Do task",
            "task_id": params.get("task_id"),
            "title": params.get("title"),
            "notes": params.get("notes") if params.get("notes") is not None else params.get("body"),
            "warning": "Approving this will change the task in your Microsoft To Do.",
        }

    def execute_update_task(self, params: dict) -> dict:
        task_id = params.get("task_id")
        if not task_id:
            raise IntegrationError("'task_id' is required.")
        body: dict = {}
        if params.get("title") is not None:
            body["title"] = params["title"]
        notes = params.get("notes") if params.get("notes") is not None else params.get("body")
        if notes is not None:
            body["body"] = {"content": notes, "contentType": "text"}
        if params.get("due") is not None:
            body["dueDateTime"] = {"dateTime": params["due"], "timeZone": "UTC"}
        if not body:
            raise IntegrationError("Nothing to update.")
        list_id = self._resolve_list_id(params.get("list_id"))
        updated = self._graph().patch(f"/me/todo/lists/{list_id}/tasks/{task_id}", json=body)
        result = _normalize_task(updated)
        result["list_id"] = list_id
        result["_audit"] = {"status": "updated", "task_id": task_id, "list_id": list_id}
        return result

    # --- write: delete ---
    def preview_delete_task(self, params: dict) -> dict:
        return {
            "summary": "Delete a Microsoft To Do task",
            "task_id": params.get("task_id"),
            "list_id": params.get("list_id") or "(your default list)",
            "warning": "Approving this permanently deletes the task from your Microsoft To Do.",
        }

    def execute_delete_task(self, params: dict) -> dict:
        task_id = params.get("task_id")
        if not task_id:
            raise IntegrationError("'task_id' is required.")
        list_id = self._resolve_list_id(params.get("list_id"))
        self._graph().delete(f"/me/todo/lists/{list_id}/tasks/{task_id}")
        return {
            "status": "deleted", "task_id": task_id, "list_id": list_id,
            "_audit": {"status": "deleted", "task_id": task_id, "list_id": list_id},
        }
