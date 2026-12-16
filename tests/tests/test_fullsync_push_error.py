"""Offline unit tests for HTTP push error propagation in project_full_sync."""

from types import SimpleNamespace

import ayon_api
import gazu
import pytest

from processor import fullsync


class _FakeHttpResponse:
    """Minimal HTTP response object resembling ayon_api RestApiResponse."""

    def __init__(
        self,
        status_code: int = 200,
        detail: str = "",
        raise_exc: Exception | None = None,
    ):
        self.status_code = status_code
        self.detail = detail
        self.text = detail
        self._raise_exc = raise_exc

    def raise_for_status(self) -> None:
        if self._raise_exc is not None:
            raise self._raise_exc


def test_raise_for_push_error_allows_success_and_none():
    """HTTP 200 and None responses do not raise."""
    fullsync._raise_for_push_error(None)
    fullsync._raise_for_push_error(_FakeHttpResponse(200))


def test_raise_for_push_error_propagates_raise_for_status():
    """HTTP error raised by raise_for_status propagates."""
    resp = _FakeHttpResponse(
        500,
        detail="Internal error",
        raise_exc=RuntimeError("500 Internal Server Error"),
    )
    with pytest.raises(RuntimeError, match="500 Internal Server Error"):
        fullsync._raise_for_push_error(resp)


def test_raise_for_push_error_raises_on_error_status_code():
    """HTTP >= 400 status code raises even if raise_for_status is a no-op."""
    resp = _FakeHttpResponse(403, detail="Forbidden")
    with pytest.raises(RuntimeError, match="HTTP status 403: Forbidden"):
        fullsync._raise_for_push_error(resp)


def test_project_full_sync_raises_when_push_fails(monkeypatch):
    """project_full_sync fails loudly when AYON /push returns an HTTP error."""
    monkeypatch.setattr(
        gazu.project,
        "get_project",
        lambda _pid: {"id": _pid, "project_status_id": "open-id"},
    )
    monkeypatch.setattr(
        gazu.project,
        "get_project_status_by_name",
        lambda _name: {"id": "open-id"},
    )
    monkeypatch.setattr(fullsync, "get_asset_types", lambda _pid: {})
    monkeypatch.setattr(fullsync, "get_statuses", lambda: {})
    monkeypatch.setattr(fullsync, "get_task_types", lambda *_a, **_k: {})
    monkeypatch.setattr(
        fullsync,
        "get_project_entity",
        lambda _pid: {"id": _pid, "type": "Project", "task_types": []},
    )
    monkeypatch.setattr(fullsync, "get_persons_to_update", lambda _ep: [])
    monkeypatch.setattr(fullsync, "get_assets", lambda _pid, _at: [])
    monkeypatch.setattr(fullsync, "get_tasks", lambda *_a, **_k: [])
    monkeypatch.setattr(fullsync, "get_persons_by_id", lambda: {})
    monkeypatch.setattr(
        gazu.shot, "all_episodes_for_project", lambda _pid: []
    )
    monkeypatch.setattr(
        gazu.shot, "all_sequences_for_project", lambda _pid: []
    )
    monkeypatch.setattr(gazu.shot, "all_shots_for_project", lambda _pid: [])
    monkeypatch.setattr(gazu.edit, "all_edits_for_project", lambda _pid: [])
    monkeypatch.setattr(
        gazu.concept, "all_concepts_for_project", lambda _pid: []
    )
    monkeypatch.setattr(
        ayon_api, "get_base_url", lambda: "http://ayon.local"
    )
    monkeypatch.setattr(
        ayon_api,
        "post",
        lambda *_a, **_k: _FakeHttpResponse(
            409,
            detail="Conflict",
            raise_exc=RuntimeError("409 Client Error: Conflict"),
        ),
    )

    move_called = []
    monkeypatch.setattr(
        fullsync,
        "move_folders_by_asset_type",
        lambda *args: move_called.append(args),
    )

    parent = SimpleNamespace(entrypoint="/addons/kitsu/1.2.9", settings={})
    with pytest.raises(RuntimeError, match="409 Client Error: Conflict"):
        fullsync.project_full_sync(parent, "kitsu-proj-1", "AYON_Project")

    assert move_called == []


def test_project_full_sync_moves_existing_assets_before_push(monkeypatch):
    """Existing assets are re-parented before /push to prevent path 409s."""
    call_order = []
    sample_assets = [
        {
            "id": "asset-1",
            "name": "Car",
            "entity_type_id": "type-vehicle",
            "asset_type_name": "Vehicle",
        }
    ]

    monkeypatch.setattr(
        gazu.project,
        "get_project",
        lambda _pid: {"id": _pid, "project_status_id": "open-id"},
    )
    monkeypatch.setattr(
        gazu.project,
        "get_project_status_by_name",
        lambda _name: {"id": "open-id"},
    )
    monkeypatch.setattr(fullsync, "get_asset_types", lambda _pid: {})
    monkeypatch.setattr(fullsync, "get_statuses", lambda: {})
    monkeypatch.setattr(fullsync, "get_task_types", lambda *_a, **_k: {})
    monkeypatch.setattr(
        fullsync,
        "get_project_entity",
        lambda _pid: {"id": _pid, "type": "Project", "task_types": []},
    )
    monkeypatch.setattr(fullsync, "get_persons_to_update", lambda _ep: [])
    monkeypatch.setattr(
        fullsync, "get_assets", lambda _pid, _at: list(sample_assets)
    )
    monkeypatch.setattr(fullsync, "get_tasks", lambda *_a, **_k: [])
    monkeypatch.setattr(fullsync, "get_persons_by_id", lambda: {})
    monkeypatch.setattr(
        gazu.shot, "all_episodes_for_project", lambda _pid: []
    )
    monkeypatch.setattr(
        gazu.shot, "all_sequences_for_project", lambda _pid: []
    )
    monkeypatch.setattr(gazu.shot, "all_shots_for_project", lambda _pid: [])
    monkeypatch.setattr(gazu.edit, "all_edits_for_project", lambda _pid: [])
    monkeypatch.setattr(
        gazu.concept, "all_concepts_for_project", lambda _pid: []
    )

    def _fake_move(project_name, assets):
        call_order.append(("move", project_name, len(assets)))

    def _fake_post(endpoint, **_kwargs):
        call_order.append(("post", endpoint))
        return _FakeHttpResponse(200)

    monkeypatch.setattr(fullsync, "move_folders_by_asset_type", _fake_move)
    monkeypatch.setattr(
        ayon_api, "get_base_url", lambda: "http://ayon.local"
    )
    monkeypatch.setattr(ayon_api, "post", _fake_post)

    parent = SimpleNamespace(entrypoint="/addons/kitsu/1.2.9", settings={})
    fullsync.project_full_sync(parent, "kitsu-proj-1", "AYON_Project")

    assert call_order == [
        ("move", "AYON_Project", 1),
        ("post", "/addons/kitsu/1.2.9/push"),
    ]


def test_move_folders_by_asset_type_applies_rename_with_move(monkeypatch):
    """Renaming and moving an asset updates name/label with parent_id.

    Prevents a 409 conflict when Props/car becomes Vehicles/van while
    Vehicles/car already exists in AYON.
    """
    from processor import utils

    folders = {
        "assets-root": {
            "id": "assets-root",
            "name": "Assets",
            "parentId": None,
            "folderType": "Folder",
            "data": {"kitsuId": "asset"},
        },
        "props-id": {
            "id": "props-id",
            "name": "props",
            "parentId": "assets-root",
            "folderType": "Folder",
            "data": {"kitsuId": "type-props"},
        },
        "vehicles-id": {
            "id": "vehicles-id",
            "name": "vehicles",
            "parentId": "assets-root",
            "folderType": "Folder",
            "data": {"kitsuId": "type-vehicles"},
        },
        "existing-vehicle-car": {
            "id": "existing-vehicle-car",
            "name": "car",
            "parentId": "vehicles-id",
            "folderType": "Asset",
            "data": {"kitsuId": "kitsu-other-car"},
        },
        "moving-asset": {
            "id": "moving-asset",
            "name": "car",
            "parentId": "props-id",
            "folderType": "Asset",
            "data": {"kitsuId": "kitsu-moving-asset"},
        },
    }

    monkeypatch.setattr(
        ayon_api, "get_folders", lambda *_a, **_k: list(folders.values())
    )
    monkeypatch.setattr(ayon_api, "get_products", lambda *_a, **_k: [])

    update_calls = []

    def _fake_update_folder(project_name, folder_id, **kwargs):
        # Enforce AYON's unique (parentId, name) sibling constraint
        folder = folders[folder_id]
        new_parent = kwargs.get("parent_id", folder["parentId"])
        new_name = kwargs.get("name", folder["name"])
        for fid, other in folders.items():
            if (
                fid != folder_id
                and other["parentId"] == new_parent
                and other["name"] == new_name
            ):
                raise RuntimeError(
                    f"409 Conflict: duplicate sibling {new_parent}/{new_name}"
                )
        folder["parentId"] = new_parent
        folder["name"] = new_name
        update_calls.append((project_name, folder_id, kwargs))

    monkeypatch.setattr(ayon_api, "update_folder", _fake_update_folder)

    utils.move_folders_by_asset_type(
        "AYON_Project",
        [
            {
                "id": "kitsu-moving-asset",
                "name": "Red Van",
                "entity_type_id": "type-vehicles",
                "asset_type_name": "Vehicles",
            }
        ],
    )

    assert update_calls == [
        (
            "AYON_Project",
            "moving-asset",
            {
                "parent_id": "vehicles-id",
                "name": "red_van",
                "label": "Red Van",
            },
        )
    ]
    assert folders["moving-asset"]["parentId"] == "vehicles-id"
    assert folders["moving-asset"]["name"] == "red_van"
