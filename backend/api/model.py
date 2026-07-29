"""Model directory introspection.

The visual house mesh(es) and any optional collision navmesh live in
``data/model/`` and are served by a StaticFiles mount at ``/model/``. This
router tells the frontend what's present.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter


_PREFERRED_SUFFIXES = [".glb", ".gltf", ".obj"]


def make_model_router(model_dir: Path) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api/model", tags=["model"])

    model_dir = Path(model_dir)

    @router.get("/info")
    async def info():
        if not model_dir.exists():
            return {"present": False, "entry": None, "kind": None,
                    "models": [], "navmesh": None}
        files = [p for p in sorted(model_dir.iterdir()) if p.is_file()]
        models: list[dict] = []
        navmesh: str | None = None
        for suffix in _PREFERRED_SUFFIXES:
            for p in files:
                if p.suffix.lower() != suffix:
                    continue
                name = p.name.lower()
                if name.startswith("navmesh"):
                    navmesh = navmesh or p.name
                    continue
                models.append({"entry": p.name, "kind": suffix.lstrip(".")})
        entry = models[0]["entry"] if models else None
        return {
            "present": entry is not None,
            "entry": entry,           # back-compat: first visual model
            "kind": models[0]["kind"] if models else None,
            "models": models,         # every visual model file
            "navmesh": navmesh,       # optional collision navmesh
        }

    return router
