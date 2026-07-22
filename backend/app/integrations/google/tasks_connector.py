"""Google Tasks connector. Reads are safe; create/complete/update/delete are
writes requiring preview + approval.
"""
from __future__ import annotations

from app.integrations.core.base_connector import READ, WRITE, GoogleConnector
from app.integrations.core.permission_policy import IntegrationError


class TasksConnector(GoogleConnector):
    key = "tasks"
    label = "Google Tasks"
    service_key = "tasks"
    google_api = "tasks"
    google_api_version = "v1"

    CAPABILITIES = [
        {"name": "list_task_lists", "mode": READ, "description": "List task lists.", "params": {}},
        {"name": "list_tasks", "mode": READ, "description": "List tasks in a list.",
         "params": {"task_list_id": "string=@default", "show_completed": "bool"}},
        {"name": "create_task", "mode": WRITE, "description": "Create a task. Requires approval.",
         "params": {"task_list_id": "string=@default", "title": "string", "notes": "string", "due": "RFC3339"}},
        {"name": "complete_task", "mode": WRITE, "description": "Mark a task complete. Requires approval.",
         "params": {"task_list_id": "string=@default", "task_id": "string"}},
        {"name": "update_task", "mode": WRITE, "description": "Update a task. Requires approval.",
         "params": {"task_list_id": "string=@default", "task_id": "string", "title": "string",
                    "notes": "string", "due": "RFC3339"}},
        {"name": "delete_task", "mode": WRITE, "description": "Delete a task. Requires approval.",
         "params": {"task_list_id": "string=@default", "task_id": "string"}},
    ]

    # --- reads ---
    def read_list_task_lists(self, params: dict) -> dict:
        resp = self._service().tasklists().list(maxResults=100).execute()
        lists = [{"id": t["id"], "title": t.get("title")} for t in resp.get("items", [])]
        return {"task_lists": lists, "count": len(lists)}

    def read_list_tasks(self, params: dict) -> dict:
        resp = self._service().tasks().list(
            tasklist=params.get("task_list_id", "@default"),
            showCompleted=bool(params.get("show_completed", False)),
            showHidden=False,
            maxResults=100,
        ).execute()
        tasks = [{"id": t["id"], "title": t.get("title"), "status": t.get("status"),
                  "due": t.get("due"), "notes": t.get("notes")} for t in resp.get("items", [])]
        return {"tasks": tasks, "count": len(tasks)}

    # --- previews ---
    def preview_create_task(self, params: dict) -> dict:
        if not params.get("title"):
            raise IntegrationError("'title' is required.")
        return {"summary": "Create task", "task_list_id": params.get("task_list_id", "@default"),
                "title": params.get("title"), "notes": params.get("notes"), "due": params.get("due")}

    def preview_complete_task(self, params: dict) -> dict:
        self._require_task(params)
        return {"summary": "Complete task", "task_id": params["task_id"]}

    def preview_update_task(self, params: dict) -> dict:
        self._require_task(params)
        return {"summary": "Update task", "task_id": params["task_id"],
                "title": params.get("title"), "notes": params.get("notes"),
                "due": params.get("due")}

    def preview_delete_task(self, params: dict) -> dict:
        self._require_task(params)
        return {"summary": "Delete task", "task_id": params["task_id"],
                "warning": "Approving permanently deletes this task."}

    # --- executes ---
    def execute_create_task(self, params: dict) -> dict:
        body = {"title": params["title"]}
        if params.get("notes"):
            body["notes"] = params["notes"]
        if params.get("due"):
            body["due"] = params["due"]
        task = self._service().tasks().insert(
            tasklist=params.get("task_list_id", "@default"), body=body
        ).execute()
        return {"status": "created", "task_id": task.get("id"), "title": task.get("title"),
                "due": task.get("due"), "task_list_id": params.get("task_list_id", "@default")}

    def execute_complete_task(self, params: dict) -> dict:
        task = self._service().tasks().patch(
            tasklist=params.get("task_list_id", "@default"),
            task=params["task_id"],
            body={"status": "completed"},
        ).execute()
        return {"status": "completed", "task_id": task.get("id")}

    def execute_update_task(self, params: dict) -> dict:
        body = {}
        if params.get("title") is not None:
            body["title"] = params["title"]
        if params.get("notes") is not None:
            body["notes"] = params["notes"]
        if params.get("due") is not None:
            body["due"] = params["due"]
        if not body:
            raise IntegrationError("Nothing to update.")
        task = self._service().tasks().patch(
            tasklist=params.get("task_list_id", "@default"), task=params["task_id"], body=body
        ).execute()
        return {"status": "updated", "task_id": task.get("id"), "due": task.get("due"),
                "title": task.get("title")}

    def execute_delete_task(self, params: dict) -> dict:
        self._service().tasks().delete(
            tasklist=params.get("task_list_id", "@default"), task=params["task_id"]
        ).execute()
        return {"status": "deleted", "task_id": params["task_id"]}

    def _require_task(self, params: dict) -> None:
        if not params.get("task_id"):
            raise IntegrationError("'task_id' is required.")
