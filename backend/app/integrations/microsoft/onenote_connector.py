"""OneNote connector: read (Notes.Read) and create pages (Notes.ReadWrite).

List notebooks and recent pages, search pages by title, and create a page.
Creating a page is a WRITE and goes through preview + explicit approval.

OneNote's create-page endpoint is unusual: it takes an HTML document with
``Content-Type: application/xhtml+xml`` (not JSON), so ``execute_create_page``
posts a raw HTML body rather than a JSON payload.
"""
from __future__ import annotations

from html import escape

from app.integrations.core.base_connector import READ, WRITE
from app.integrations.core.permission_policy import IntegrationError
from app.integrations.microsoft.graph_client import clamp_top
from app.integrations.microsoft.outlook_calendar_connector import MicrosoftConnector

_PAGE_SELECT = "id,title,links,lastModifiedDateTime"


def _normalize_notebook(nb: dict) -> dict:
    return {
        "id": nb.get("id"),
        "name": nb.get("displayName"),
        "is_default": nb.get("isDefault"),
        "provider": "microsoft",
    }


def _normalize_page(page: dict) -> dict:
    links = page.get("links") or {}
    web = (links.get("oneNoteWebUrl") or {}).get("href")
    return {
        "id": page.get("id"),
        "title": page.get("title"),
        "web_url": web,
        "last_modified": page.get("lastModifiedDateTime"),
        "provider": "microsoft",
    }


class OneNoteConnector(MicrosoftConnector):
    key = "onenote"
    label = "OneNote"
    service_key = "onenote"

    CAPABILITIES = [
        {"name": "list_notebooks", "mode": READ,
         "description": "List OneNote notebooks.",
         "params": {}},
        {"name": "list_pages", "mode": READ,
         "description": "List recently modified OneNote pages.",
         "params": {"max_results": "int <= 50"}},
        {"name": "search_pages", "mode": READ,
         "description": "Find OneNote pages whose title contains a term.",
         "params": {"query": "string", "max_results": "int <= 50"}},
        {"name": "create_page", "mode": WRITE,
         "description": "Create a OneNote page. Requires explicit approval.",
         "params": {"title": "string", "content": "string", "section_id": "string (optional)"}},
    ]

    # Background knowledge sync. OneNote has no delta feed, so this is an
    # incremental timestamp-watermark fetch: pages modified since the stored
    # cursor (their max lastModifiedDateTime).
    SYNC_SOURCES = [
        {
            "resource": "pages",
            "item_type": "note",
            "cursor_type": "custom",
            "normalize": "sync_normalize_page",
            "requires_scope": ["Notes.Read"],
        },
    ]

    def sync_normalize_page(self, raw: dict) -> dict | None:
        from app.integrations.microsoft import sync_normalizers
        return sync_normalizers.normalize_page(raw)

    def sync_fetch_page(self, cfg: dict, cursor):
        """Return (items, next_cursor, cursor_kind, done). Pages newer than the
        stored ISO watermark; the new watermark is the max lastModifiedDateTime
        seen this pass."""
        data = self._graph().get(
            "/me/onenote/pages",
            params={"$select": _PAGE_SELECT, "$orderby": "lastModifiedDateTime desc", "$top": 100},
        ).get("value", [])
        watermark = cursor
        newest = watermark
        items = []
        for page in data:
            lm = page.get("lastModifiedDateTime")
            if watermark and lm and lm <= watermark:
                continue
            items.append(page)
            if lm and (newest is None or lm > newest):
                newest = lm
        return items, newest, "timestamp", True

    # --- read ---
    def read_list_notebooks(self, params: dict) -> dict:
        data = self._graph().get("/me/onenote/notebooks", params={"$top": 50})
        notebooks = [_normalize_notebook(n) for n in data.get("value", [])]
        return {"notebooks": notebooks, "count": len(notebooks)}

    def read_list_pages(self, params: dict) -> dict:
        top = clamp_top(params.get("max_results"), ceiling=50)
        data = self._graph().get(
            "/me/onenote/pages",
            params={"$select": _PAGE_SELECT, "$orderby": "lastModifiedDateTime desc", "$top": top},
        )
        pages = [_normalize_page(p) for p in data.get("value", [])]
        return {"pages": pages, "count": len(pages)}

    def read_search_pages(self, params: dict) -> dict:
        query = (params.get("query") or "").strip().lower()
        if not query:
            raise IntegrationError("'query' is required to search pages.")
        # OneNote page search is unreliable via $search/$filter; fetch a recent
        # window and match titles client-side -- correct and predictable.
        top = clamp_top(params.get("max_results"), ceiling=50)
        data = self._graph().get(
            "/me/onenote/pages",
            params={"$select": _PAGE_SELECT, "$orderby": "lastModifiedDateTime desc", "$top": 100},
        )
        matched = [
            _normalize_page(p) for p in data.get("value", [])
            if query in (p.get("title") or "").lower()
        ][:top]
        return {"pages": matched, "count": len(matched)}

    # --- write: create page ---
    def preview_create_page(self, params: dict) -> dict:
        return {
            "summary": "Create a OneNote page",
            "title": params.get("title"),
            "content": params.get("content"),
            "section_id": params.get("section_id") or "(default notebook section)",
            "warning": "Approving this will add a real page to your OneNote.",
        }

    def execute_create_page(self, params: dict) -> dict:
        title = (params.get("title") or "").strip()
        if not title:
            raise IntegrationError("'title' is required to create a page.")
        content = params.get("content") or ""
        html = (
            "<!DOCTYPE html><html><head>"
            f"<title>{escape(title)}</title></head>"
            f"<body><p>{escape(content)}</p></body></html>"
        )
        path = f"/me/onenote/sections/{params['section_id']}/pages" if params.get("section_id") \
            else "/me/onenote/pages"
        created = self._graph().post(
            path, data=html.encode("utf-8"),
            headers={"Content-Type": "application/xhtml+xml"},
        )
        result = _normalize_page(created)
        result["_audit"] = {"status": "created", "page_id": result["id"]}
        return result
