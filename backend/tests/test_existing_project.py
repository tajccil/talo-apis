"""Guards that the pre-existing TypeScript Calendar MCP server is untouched.

The generic platform was added under backend/ and frontend/ as isolated modules;
the original project at the repo root must remain intact.
"""
import json
import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_existing_typescript_files_present():
    for rel in ["package.json", "src/index.ts", "scripts/google-oauth.ts", "README.md", "tsconfig.json"]:
        assert os.path.exists(os.path.join(REPO_ROOT, rel)), f"existing file missing: {rel}"


def test_existing_package_identity_unchanged():
    with open(os.path.join(REPO_ROOT, "package.json")) as f:
        pkg = json.load(f)
    assert pkg["name"] == "google-calendar-automation-mcp"
    # original scripts still defined
    assert "oauth" in pkg["scripts"]
    assert "build" in pkg["scripts"]


def test_new_platform_is_isolated():
    # The new code lives in dedicated directories, not mixed into the old src/.
    assert os.path.isdir(os.path.join(REPO_ROOT, "backend", "app"))
    assert os.path.isdir(os.path.join(REPO_ROOT, "frontend", "src"))
