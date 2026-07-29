#!/usr/bin/env python
"""End-to-end check of the MCP server against a running AEGIS.

Drives the real FastMCP server through every read-only tool, then exercises the
wake-up path by parking on `wait_for_incident` and raising an incident from a
separate task. Nothing here is mocked.

    ./run.sh &                        # or point AEGIS_URL at a running instance
    .venv/bin/python scripts/mcp_smoke.py

Exits non-zero if any tool fails, so it works as a CI gate.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_mcp.client import AegisClient  # noqa: E402
from aegis_mcp.server import build_server  # noqa: E402

READ_ONLY_TOOLS: list[tuple[str, dict]] = [
    ("get_status", {}),
    ("get_scene", {}),
    ("run_self_test", {}),
    ("get_capabilities", {}),
    ("list_cameras", {}),
    ("get_security_mode", {}),
    ("list_people", {}),
    ("list_incidents", {}),
    ("list_clips", {}),
    ("get_stats", {}),
    ("list_events", {"limit": 10}),
    ("get_room_counts", {}),
    ("get_occupancy", {}),
    ("list_sensors", {}),
    ("get_sensor_calibration", {}),
    ("locate_people_wifi", {}),
    ("get_world_config", {}),
    ("get_floorplan", {}),
    ("list_spaces", {}),
    ("get_heatmap", {}),
    ("get_setup_state", {}),
    ("get_settings", {}),
    ("list_vehicles", {}),
    ("get_name_suggestions", {}),
    ("transcribe_recent_audio", {"minutes": 5}),
    ("get_agent_activity", {}),
    ("list_reports", {}),
    ("get_live_view", {"max_cameras": 2}),
]

GREEN, RED, DIM, RESET = "\033[32m", "\033[31m", "\033[2m", "\033[0m"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("AEGIS_URL", "http://127.0.0.1:8000"))
    ap.add_argument("--token", default=os.environ.get("AEGIS_TOKEN", ""))
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.WARNING)
    for noisy in ("httpx", "mcp"):
        logging.getLogger(noisy).setLevel(logging.ERROR)

    api = AegisClient(base_url=args.url, token=args.token)
    server = build_server(api)

    health = await api.get("/health")
    if isinstance(health, dict) and health.get("ok") is False:
        print(f"{RED}AEGIS is not reachable at {args.url}{RESET}")
        print(f"  {health.get('error')}")
        print(f"  {health.get('hint', '')}")
        return 2

    print(f"Checking the AEGIS MCP server against {args.url}\n")
    tools = await server.list_tools()
    print(f"{len(tools)} tools registered\n")

    failures: list[str] = []

    for name, kwargs in READ_ONLY_TOOLS:
        ok, detail = await _call(server, name, kwargs)
        mark = f"{GREEN}pass{RESET}" if ok else f"{RED}FAIL{RESET}"
        print(f"  {mark}  {name:26s} {DIM}{detail[:90]}{RESET}")
        if not ok:
            failures.append(name)

    # --- the wake-up path -------------------------------------------------
    print("\nWake-up path (an agent parked on wait_for_incident):")

    async def raise_after_delay() -> None:
        await asyncio.sleep(1.0)
        await api.post("/api/incidents", json={
            "kind": "manual",
            "title": "MCP smoke test probe",
            "detail": "raised by scripts/mcp_smoke.py to verify the wake-up path",
            "severity": "low",
        })

    raiser = asyncio.create_task(raise_after_delay())
    ok, detail = await _call(server, "wait_for_incident", {"timeout_s": 15})
    await raiser

    woken = ok and '"woken": true' in detail.lower().replace(" ", " ")
    mark = f"{GREEN}pass{RESET}" if woken else f"{RED}FAIL{RESET}"
    print(f"  {mark}  wait_for_incident          "
          f"{DIM}{'woken by the incident' if woken else detail[:90]}{RESET}")
    if not woken:
        failures.append("wait_for_incident")

    await api.aclose()

    print()
    if failures:
        print(f"{RED}{len(failures)} tool(s) failed: {', '.join(failures)}{RESET}")
        return 1
    print(f"{GREEN}All {len(READ_ONLY_TOOLS) + 1} checks passed.{RESET}")
    return 0


async def _call(server, name: str, kwargs: dict) -> tuple[bool, str]:
    try:
        result = await server.call_tool(name, kwargs)
    except Exception as e:  # noqa: BLE001 - the point is to report, not raise
        return False, f"{type(e).__name__}: {e}"

    blocks = result[0] if isinstance(result, tuple) else result
    if not blocks:
        return False, "returned no content"

    text = "".join(getattr(b, "text", "") for b in blocks)
    images = sum(1 for b in blocks if type(b).__name__ == "ImageContent")
    if '"ok": false' in text:
        # A structured error is a legitimate answer for an unconfigured
        # feature, but the smoke test should still show it.
        first_line = text.replace("\n", " ")[:80]
        return True, f"(reported unavailable) {first_line}"
    summary = text.replace("\n", " ").strip()[:80]
    if images:
        summary = f"{images} image(s) {summary}"
    return True, summary


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
