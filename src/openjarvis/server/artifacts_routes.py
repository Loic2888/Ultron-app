"""Read and write the artifact store from the app (same gates as the files)."""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import quote

try:
    from fastapi import APIRouter, HTTPException, Request, Response
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for artifact routes")

from openjarvis.server import artifact_drive, artifacts, journal
from openjarvis.server.workspace_routes import CONFIRM_TTL, Confirmations, guard


class CreateBody(BaseModel):
    title: str
    type: str
    content: str
    repo: Optional[str] = None


class UpdateBody(BaseModel):
    content: str
    title: Optional[str] = None


class FolderBody(BaseModel):
    name: str


class MoveBody(BaseModel):
    folder: Optional[str] = None


class DeleteBody(BaseModel):
    token: str


class DriveScopeBody(BaseModel):
    scope: str


def _bad(exc: artifacts.ArtifactError) -> HTTPException:
    missing = any(
        text in str(exc)
        for text in ("Unknown artifact", "No such version", "missing on disk")
    )
    return HTTPException(status_code=404 if missing else 400, detail=str(exc))


def create_artifacts_router() -> APIRouter:
    router = APIRouter(tags=["artifacts"])
    confirmations = Confirmations()

    @router.get("/v1/artifact-drive/settings")
    async def get_drive_settings(request: Request) -> dict[str, Any]:
        guard(request)
        return {
            "scope": artifact_drive.default_scope(),
            "folder": artifact_drive.folder_id() is not None,
            "folder_name": artifact_drive.FOLDER_NAME,
        }

    @router.put("/v1/artifact-drive/settings")
    async def put_drive_settings(
        request: Request, body: DriveScopeBody
    ) -> dict[str, Any]:
        guard(request)
        try:
            scope = artifact_drive.set_default_scope(body.scope)
        except artifact_drive.PublishError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        journal.log("artifacts", f"Portée par défaut sur Drive : {scope}")
        return {"scope": scope}

    @router.delete("/v1/artifact-drive/folder")
    async def forget_drive_folder(request: Request) -> dict[str, Any]:
        guard(request)
        artifact_drive.forget_folder()
        journal.log("artifacts", "Dossier Drive des artefacts oublié")
        return {"folder": False}

    @router.get("/v1/artifact-folders")
    async def get_folders(request: Request) -> dict[str, Any]:
        guard(request)
        return {"folders": artifacts.list_folders()}

    @router.post("/v1/artifact-folders")
    async def make_folder(request: Request, body: FolderBody) -> dict[str, Any]:
        guard(request)
        try:
            folder = artifacts.create_folder(body.name)
        except artifacts.ArtifactError as exc:
            raise _bad(exc)
        journal.log("artifacts", f"Dossier d'artefacts créé : {folder['name']}")
        return folder

    @router.put("/v1/artifact-folders/{folder_id}")
    async def rename_folder(
        request: Request, folder_id: str, body: FolderBody
    ) -> dict[str, Any]:
        guard(request)
        try:
            return artifacts.rename_folder(folder_id, body.name)
        except artifacts.ArtifactError as exc:
            raise _bad(exc)

    @router.delete("/v1/artifact-folders/{folder_id}")
    async def remove_folder(request: Request, folder_id: str) -> dict[str, Any]:
        """The artifacts of the folder go back to the top: none is deleted."""
        guard(request)
        try:
            moved = artifacts.delete_folder(folder_id)
        except artifacts.ArtifactError as exc:
            raise _bad(exc)
        journal.log(
            "artifacts", f"Dossier d'artefacts supprimé ({moved} remis en haut)"
        )
        return {"moved": moved}

    @router.put("/v1/artifacts/{artifact_id}/folder")
    async def move_artifact(
        request: Request, artifact_id: str, body: MoveBody
    ) -> dict[str, Any]:
        guard(request)
        try:
            return artifacts.set_folder(artifact_id, body.folder)
        except artifacts.ArtifactError as exc:
            raise _bad(exc)

    @router.post("/v1/artifacts/{artifact_id}/prepare-delete")
    async def prepare_delete(request: Request, artifact_id: str) -> dict[str, Any]:
        """Say what a deletion does and hand back the one-shot token it needs."""
        guard(request)
        try:
            art = artifacts.read(artifact_id)
        except artifacts.ArtifactError as exc:
            raise _bad(exc)
        token = confirmations.issue("artifact-delete", artifact_id)
        return {
            "token": token,
            "expires_in": int(CONFIRM_TTL),
            "summary": {
                "title": art["title"],
                "type": art["type"],
                "versions": len(art["versions"]),
                "published": len(art.get("drive") or []),
            },
        }

    @router.post("/v1/artifacts/{artifact_id}/delete")
    async def delete_artifact(
        request: Request, artifact_id: str, body: DeleteBody
    ) -> dict[str, Any]:
        """Moves to ~/.jarvis-trash (recoverable); never removes for good."""
        guard(request)
        if not confirmations.consume(body.token, "artifact-delete", artifact_id):
            raise HTTPException(
                status_code=403,
                detail="This deletion was not confirmed (or the confirmation expired)",
            )
        try:
            title = artifacts.read(artifact_id)["title"]
            moved = artifacts.trash(artifact_id)
        except artifacts.ArtifactError as exc:
            raise _bad(exc)
        journal.log("artifacts", f"Artefact supprimé (corbeille) : {title}")
        return {"moved_to": moved}

    @router.get("/v1/artifacts")
    async def list_artifacts(request: Request) -> dict[str, Any]:
        guard(request)
        return {"artifacts": artifacts.list_all()}

    @router.get("/v1/artifacts/{artifact_id}")
    async def get_artifact(
        request: Request, artifact_id: str, version: Optional[int] = None
    ) -> dict[str, Any]:
        guard(request)
        try:
            return artifacts.read(artifact_id, version)
        except artifacts.ArtifactError as exc:
            raise _bad(exc)

    @router.get("/v1/artifacts/{artifact_id}/export")
    async def export_artifact(
        request: Request,
        artifact_id: str,
        format: str,
        version: Optional[int] = None,
        sheet: Optional[int] = None,
    ) -> Response:
        guard(request)
        try:
            data, name, media = artifacts.export(artifact_id, format, version, sheet)
        except artifacts.ArtifactError as exc:
            raise _bad(exc)
        journal.log("artifacts", f"Artefact exporté : {name}")
        return Response(
            content=data,
            media_type=media,
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
                "Cache-Control": "no-store",
            },
        )

    @router.post("/v1/artifacts")
    async def create_artifact(request: Request, body: CreateBody) -> dict[str, Any]:
        guard(request)
        try:
            made = artifacts.create(body.title, body.type, body.content, repo=body.repo)
        except artifacts.ArtifactError as exc:
            raise _bad(exc)
        journal.log("artifacts", f"Artefact créé : {made['title']}", repo=body.repo)
        return made

    @router.put("/v1/artifacts/{artifact_id}")
    async def update_artifact(
        request: Request, artifact_id: str, body: UpdateBody
    ) -> dict[str, Any]:
        guard(request)
        try:
            made = artifacts.update(artifact_id, body.content, body.title)
        except artifacts.ArtifactError as exc:
            raise _bad(exc)
        journal.log("artifacts", f"Artefact mis à jour : {made['title']}")
        return made

    return router
