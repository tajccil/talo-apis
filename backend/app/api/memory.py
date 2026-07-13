"""Long-term memory API: list/create/edit/delete the stable facts the
assistant remembers about a user (see ``app.models.user_memory``). This is
the transparency + manual-override surface for
:mod:`app.services.memory_service` — most memories are proposed automatically
by :mod:`app.automation.memory_extractor` after a turn, but a user can always
see, correct, or remove what's been inferred about them here.
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from app.auth.session import login_required
from app.services import memory_service

memory_bp = Blueprint("memory", __name__, url_prefix="/api/chat/memory")


def _err(slug: str, message: str, status: int):
    return jsonify({"error": slug, "message": message}), status


@memory_bp.get("")
@login_required
def list_memories():
    category = (request.args.get("category") or "").strip() or None
    memories = memory_service.list_memories(g.current_user, category=category)
    return jsonify({"memories": [m.to_public_dict() for m in memories]}), 200


@memory_bp.post("")
@login_required
def create_memory():
    data = request.get_json(silent=True) or {}
    category = (data.get("category") or "").strip()
    content = (data.get("content") or "").strip()
    if not category or not content:
        return _err("bad_request", "'category' and 'content' are required.", 400)
    memory = memory_service.create_memory(g.current_user, category, content)
    return jsonify(memory.to_public_dict()), 201


@memory_bp.patch("/<memory_id>")
@login_required
def update_memory(memory_id):
    data = request.get_json(silent=True) or {}
    fields = {}
    if isinstance(data.get("category"), str) and data["category"].strip():
        fields["category"] = data["category"].strip()
    if isinstance(data.get("content"), str) and data["content"].strip():
        fields["content"] = data["content"].strip()
    memory = memory_service.update_memory(g.current_user, memory_id, **fields)
    if memory is None:
        return _err("not_found", "Memory not found.", 404)
    return jsonify(memory.to_public_dict()), 200


@memory_bp.delete("/<memory_id>")
@login_required
def delete_memory(memory_id):
    deleted = memory_service.delete_memory(g.current_user, memory_id)
    if not deleted:
        return _err("not_found", "Memory not found.", 404)
    return jsonify({"deleted": True, "memory_id": memory_id}), 200
