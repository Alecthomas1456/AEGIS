"""The MCP server: tool surface, error handling, and image plumbing.

These run without a live AEGIS backend. The end-to-end check against a running
instance lives in `scripts/mcp_smoke.py`.
"""
from __future__ import annotations

import asyncio

import pytest

from aegis_mcp.client import AegisClient, is_error
from aegis_mcp.server import build_server

# Tools an agent cannot do its job without. If one of these disappears in a
# refactor, the whole integration quietly stops working — so pin them.
ESSENTIAL_TOOLS = {
    "wait_for_incident",      # the wake-up path
    "get_incident_evidence",  # look before concluding
    "get_clip_frames",        # review footage
    "get_camera_snapshot",    # look at now
    "get_scene",
    "get_person_dossier",
    "notify_user",
    "add_incident_note",
    "resolve_incident",
    "get_security_mode",
    "set_security_mode",
    "run_self_test",
    "get_capabilities",
}


@pytest.fixture(scope="module")
def server():
    # Point at a port nothing is listening on: every tool must degrade to a
    # structured error rather than raising through the tool boundary.
    return build_server(AegisClient(base_url="http://127.0.0.1:9", token="test"))


def _tools(server):
    return asyncio.run(server.list_tools())


def test_tool_surface_is_registered(server):
    names = {t.name for t in _tools(server)}
    assert len(names) >= 45, f"expected a broad tool surface, got {len(names)}"
    missing = ESSENTIAL_TOOLS - names
    assert not missing, f"essential tools are missing: {sorted(missing)}"


def test_every_tool_is_documented(server):
    """A tool with no description is unusable — the agent cannot tell when to
    reach for it."""
    undocumented = [t.name for t in _tools(server)
                    if not t.description or len(t.description.strip()) < 40]
    assert not undocumented, f"tools need a real description: {undocumented}"


def test_every_tool_has_a_schema(server):
    for t in _tools(server):
        assert t.inputSchema is not None, f"{t.name} has no input schema"
        assert t.inputSchema.get("type") == "object"


def test_tool_names_are_snake_case(server):
    bad = [t.name for t in _tools(server)
           if not t.name.replace("_", "").isalnum() or t.name != t.name.lower()]
    assert not bad, f"inconsistent tool names: {bad}"


def test_prompts_and_resources_are_registered(server):
    prompts = {p.name for p in asyncio.run(server.list_prompts())}
    assert "stand_watch" in prompts, "the on-duty prompt is the headline workflow"
    assert "investigate_incident" in prompts

    resources = {str(r.uri) for r in asyncio.run(server.list_resources())}
    assert "aegis://guide/investigation" in resources


def test_server_instructions_explain_the_wake_up_path(server):
    text = server.instructions or ""
    assert "wait_for_incident" in text
    assert len(text) > 400, "instructions should actually orient the agent"


# ------------------------------------------------------------------ client


@pytest.mark.asyncio
async def test_unreachable_backend_returns_a_structured_error():
    api = AegisClient(base_url="http://127.0.0.1:9", token="test")
    result = await api.get("/health")
    assert is_error(result)
    assert "cannot reach AEGIS" in result["error"]
    # An agent needs to know what to DO about it.
    assert "run.sh" in result.get("hint", "")
    await api.aclose()


@pytest.mark.asyncio
async def test_tool_calls_do_not_raise_when_the_backend_is_down(server):
    """The whole point of returning errors rather than raising: an agent that
    gets a dict can recover; one that gets an exception usually cannot."""
    for name in ("get_scene", "list_people", "list_incidents", "get_settings"):
        result = await server.call_tool(name, {})
        blocks = result[0] if isinstance(result, tuple) else result
        assert blocks, f"{name} returned nothing at all"


@pytest.mark.asyncio
async def test_invalid_argument_is_rejected_with_a_hint(server):
    result = await server.call_tool("set_security_mode", {"mode": "paranoid"})
    blocks = result[0] if isinstance(result, tuple) else result
    text = "".join(getattr(b, "text", "") for b in blocks)
    assert "paranoid" in text
    assert "disarmed" in text, "the error should list the valid modes"


@pytest.mark.asyncio
async def test_merging_a_person_into_themselves_is_refused(server):
    result = await server.call_tool("merge_people", {"source_id": "p1", "target_id": "p1"})
    blocks = result[0] if isinstance(result, tuple) else result
    text = "".join(getattr(b, "text", "") for b in blocks)
    assert "themselves" in text


def test_token_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("AEGIS_TOKEN", "aegis_from_env")
    api = AegisClient(base_url="http://x")
    assert api.token == "aegis_from_env"


def test_token_falls_back_to_the_token_file(tmp_path, monkeypatch):
    monkeypatch.delenv("AEGIS_TOKEN", raising=False)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "mcp_token").write_text("aegis_from_file\n")
    api = AegisClient(base_url="http://x", repo_root=tmp_path)
    assert api.token == "aegis_from_file"


# ------------------------------------------------------------------ images


def test_images_are_downscaled_for_the_context_window():
    """A 1080p still is ~2 MB. A dozen of those ruins a conversation for no
    gain in what can actually be seen."""
    from PIL import Image as PILImage
    import io

    from aegis_mcp.images import MAX_EDGE, to_image

    buf = io.BytesIO()
    PILImage.new("RGB", (1920, 1080), (120, 140, 160)).save(buf, format="JPEG")
    original = buf.getvalue()

    img = to_image(original)
    assert img is not None
    assert len(img.data) < len(original)

    with PILImage.open(io.BytesIO(img.data)) as out:
        assert max(out.size) <= MAX_EDGE


def test_empty_image_data_is_handled():
    from aegis_mcp.images import to_image

    assert to_image(b"") is None
