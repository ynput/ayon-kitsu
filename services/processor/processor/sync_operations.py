"""Build AYON sync operations from Kitsu entities for the processor."""

from typing import Any, Optional

import ayon_api
import gazu
from ayon_api.operations import (
    OperationsSession,
    create_entity_id,
    prepare_changes,
)
from nxtools import logging

from .utils import (
    _remove_accents,
    calculate_end_frame,
    create_name_and_label,
    create_short_name,
    is_valid_name_and_label,
    parse_attrib,
)


# Add Kitsu models that Ayon doesn't have by default.
# Mirrors server/kitsu/constants.py; duplicated here because the processor is
# deployed separately from the addon server.
CONSTANT_KITSU_MODELS: dict[str, dict[str, str]] = {
    "Edit": {
        "shortName": "ed",
        "icon": "cut",
    },
    "Concept": {
        "shortName": "co",
        "icon": "image",
    },
}


def get_existing_ayon_entities(
    project_name: str,
) -> tuple[dict[str, dict], dict[str, dict]]:
    """Fetch existing AYON folders and tasks keyed by Kitsu id.

    Args:
        project_name: The AYON project to read.

    Returns:
        The folders and tasks dicts, each keyed by their stored kitsuId.
    """
    folders_by_kitsu_id = {
        kitsu_id: folder
        for folder in ayon_api.get_folders(
            project_name,
            active=None,
            fields={
                "id",
                "name",
                "label",
                "parentId",
                "folderType",
                "attrib",
                "data",
            },
        )
        if (kitsu_id := folder["data"].get("kitsuId"))
    }
    tasks_by_kitsu_id = {
        kitsu_id: task
        for task in ayon_api.get_tasks(
            project_name,
            active=None,
            fields={
                "id",
                "name",
                "label",
                "folderId",
                "taskType",
                "status",
                "assignees",
                "data",
            },
        )
        if (kitsu_id := task["data"].get("kitsuId"))
    }
    return folders_by_kitsu_id, tasks_by_kitsu_id


def ensure_project_types(
    project_name: str,
    kitsu_project_id: str,
    settings: dict[str, Any],
    present_types: set[str],
) -> None:
    """Ensure the AYON project has the folder types, task types and statuses.

    Only folder types for entities present in this sync are added.

    Args:
        project_name: The AYON project to update.
        kitsu_project_id: The Kitsu project whose types are read.
        settings: Addon settings used to resolve short names, icons and states.
        present_types: Kitsu folder types present in the current sync.
    """
    project = ayon_api.get_project(
        project_name, fields={"folderTypes", "taskTypes", "statuses"}
    )
    sync_info = settings["sync_settings"]["default_sync_info"]
    task_info_by_name = {
        info["name"].lower(): info
        for info in sync_info["default_task_info"]
    }
    status_info_by_short = {
        info["short_name"]: info
        for info in sync_info["default_status_info"]
    }

    # Add the Kitsu entity types that occur in this sync as folder types.
    folder_type_names = {ft["name"] for ft in project["folderTypes"]}
    new_folder_types = [
        {"name": name} | CONSTANT_KITSU_MODELS.get(name, {})
        for name in ("Asset", "Shot", "Sequence", "Episode", "Edit", "Concept")
        if name in present_types and name not in folder_type_names
    ]

    # Add the task types used by the Kitsu project.
    task_type_names = {tt["name"] for tt in project["taskTypes"]}
    task_types: list[dict[str, Any]] = []
    for kitsu_type in gazu.task.all_task_types_for_project(kitsu_project_id):
        if kitsu_type["name"] in task_type_names:
            continue
        if info := task_info_by_name.get(kitsu_type["name"].lower()):
            short_name = info["short_name"]
            icon = info["icon"]
        else:
            short_name = kitsu_type["short_name"] or create_short_name(
                _remove_accents(kitsu_type["name"].lower())
            )
            icon = "task_alt"
        task_types.append({
            "name": kitsu_type["name"],
            "shortName": short_name,
            "icon": icon,
        })

    # Add the task statuses used by the Kitsu project.
    status_names = {status["name"] for status in project["statuses"]}
    statuses: list[dict[str, Any]] = []
    for kitsu_status in gazu.task.all_task_statuses():
        if kitsu_status["name"] in status_names:
            continue
        info = status_info_by_short.get(kitsu_status["short_name"], {})
        statuses.append({
            "name": kitsu_status["name"],
            "shortName": kitsu_status["short_name"],
            "color": kitsu_status["color"],
            "state": info.get("state", "in_progress"),
            "icon": info.get("icon", "task_alt"),
        })

    if not (new_folder_types or task_types or statuses):
        return
    ayon_api.update_project(
        project_name,
        folder_types=project["folderTypes"] + new_folder_types,
        task_types=project["taskTypes"] + task_types,
        statuses=project["statuses"] + statuses,
    )


def get_folder_root(
    session: OperationsSession,
    project_name: str,
    folders_by_kitsu_id: dict[str, dict],
    name: str,
    kitsu_id: str,
    project_attrib: dict[str, Any],
) -> dict:
    """Return the root folder for a Kitsu type, creating it if needed.

    Args:
        session: Operations session to append the create operation to.
        project_name: The AYON project.
        folders_by_kitsu_id: Existing and pending folders keyed by kitsuId.
        name: The root folder name.
        kitsu_id: The kitsuId marker stored on the root folder.
        project_attrib: Project attributes roots inherit (e.g. frameStart).

    Returns:
        The root folder dict.
    """
    # Reuse an existing root, otherwise create it as the first operation.
    if root := folders_by_kitsu_id.get(kitsu_id):
        root.setdefault("attrib", project_attrib)
        return root

    name_label = create_name_and_label(name)
    folder_id = create_entity_id()
    session.create_folder(
        project_name,
        name=name_label["name"],
        label=name_label["label"],
        folder_id=folder_id,
        data={"kitsuId": kitsu_id},
    )
    root = {
        "id": folder_id,
        "name": name_label["name"],
        "label": name_label["label"],
        "parentId": None,
        "folderType": None,
        "attrib": project_attrib,
        "data": {"kitsuId": kitsu_id},
    }
    folders_by_kitsu_id[kitsu_id] = root
    return root


def get_folder_parent(
    session: OperationsSession,
    project_name: str,
    folders_by_kitsu_id: dict[str, dict],
    entity: dict[str, Any],
    project_attrib: dict[str, Any],
) -> Optional[dict]:
    """Resolve the AYON parent folder of a Kitsu entity.

    Creates the relevant root or asset-type folder operation when missing.

    Args:
        session: Operations session to append create operations to.
        project_name: The AYON project.
        folders_by_kitsu_id: Existing and pending folders keyed by kitsuId.
        entity: The Kitsu entity to resolve the parent of.
        project_attrib: Project attributes roots inherit (e.g. frameStart).

    Returns:
        The parent folder dict, or None when the parent is unknown.
    """
    # Assets live under a per-asset-type folder.
    if entity["type"] == "Asset":
        entity_type_id = entity["entity_type_id"]
        if parent := folders_by_kitsu_id.get(entity_type_id):
            parent.setdefault("attrib", project_attrib)
            return parent

        name_label = create_name_and_label(entity["asset_type_name"])
        if not is_valid_name_and_label(name_label):
            # Invalid asset-type name: place the asset under Assets.
            logging.warning(
                f"Asset type name {entity['asset_type_name']!r} is not a"
                f" valid AYON name/label for asset {entity['name']}"
                f" ({entity_type_id}); placing directly under Assets."
            )
            return get_folder_root(
                session,
                project_name,
                folders_by_kitsu_id,
                "Assets",
                "asset",
                project_attrib,
            )

        assets_root = get_folder_root(
            session,
            project_name,
            folders_by_kitsu_id,
            "Assets",
            "asset",
            project_attrib,
        )
        folder_id = create_entity_id()
        session.create_folder(
            project_name,
            name=name_label["name"],
            label=name_label["label"],
            parent_id=assets_root["id"],
            folder_id=folder_id,
            data={"kitsuId": entity_type_id},
        )
        parent = {
            "id": folder_id,
            "name": name_label["name"],
            "label": name_label["label"],
            "parentId": assets_root["id"],
            "folderType": None,
            "attrib": project_attrib,
            "data": {"kitsuId": entity_type_id},
        }
        folders_by_kitsu_id[entity_type_id] = parent
        return parent

    # Top-level entities use a shared type root (e.g. Episodes, Shots).
    if (parent_kitsu_id := entity["parent_id"]) is None:
        return get_folder_root(
            session,
            project_name,
            folders_by_kitsu_id,
            f"{entity['type']}s",
            entity["type"].lower(),
            project_attrib,
        )

    # Otherwise reuse the already-known parent entity.
    if parent := folders_by_kitsu_id.get(parent_kitsu_id):
        return parent
    logging.warning(
        f"Parent folder for {entity['type']} {entity['name']} not found."
        " Skipping."
    )
    return None


def add_folder_operation(
    session: OperationsSession,
    project_name: str,
    folders_by_kitsu_id: dict[str, dict],
    entity: dict[str, Any],
    project_attrib: dict[str, Any],
) -> None:
    """Add a create or update folder operation for a Kitsu entity.

    Args:
        session: Operations session to append the operation to.
        project_name: The AYON project.
        folders_by_kitsu_id: Existing and pending folders keyed by kitsuId.
        entity: The Kitsu entity to sync.
        project_attrib: Project attributes roots inherit (e.g. frameStart).
    """
    name_label = create_name_and_label(entity["name"])
    if not is_valid_name_and_label(name_label):
        logging.warning(
            f"Skipping {entity['type']} {entity['name']!r} ({entity['id']}):"
            " name is not a valid AYON name/label."
        )
        return
    data = dict(entity["data"] or {})
    if entity["description"]:
        data["description"] = entity["description"]

    # Update an existing folder with only the changed fields.
    if existing := folders_by_kitsu_id.get(entity["id"]):
        data["frame_out"] = calculate_end_frame(entity, existing)
        changes = prepare_changes(
            existing,
            {
                "name": name_label["name"],
                "label": name_label["label"],
                "attrib": parse_attrib(data),
            },
            "folder",
        )
        if changes:
            session.update_entity(
                project_name, "folder", existing["id"], changes
            )
        return

    # New folder: resolve/create its parent, then add the create operation.
    if not (parent := get_folder_parent(
        session, project_name, folders_by_kitsu_id, entity, project_attrib
    )):
        return

    data["frame_out"] = calculate_end_frame(entity, parent)
    attrib = parse_attrib(data)
    folder_id = create_entity_id()
    session.create_folder(
        project_name,
        name=name_label["name"],
        label=name_label["label"],
        folder_type=entity["type"],
        parent_id=parent["id"],
        folder_id=folder_id,
        attrib=attrib,
        data={"kitsuId": entity["id"]},
    )
    folders_by_kitsu_id[entity["id"]] = {
        "id": folder_id,
        "name": name_label["name"],
        "label": name_label["label"],
        "parentId": parent["id"],
        "folderType": entity["type"],
        "attrib": {**parent["attrib"], **attrib},
        "data": {"kitsuId": entity["id"]},
    }


def add_task_operation(
    session: OperationsSession,
    project_name: str,
    folders_by_kitsu_id: dict[str, dict],
    tasks_by_kitsu_id: dict[str, dict],
    entity: dict[str, Any],
) -> None:
    """Add a create or update task operation for a Kitsu task.

    Args:
        session: Operations session to append the operation to.
        project_name: The AYON project.
        folders_by_kitsu_id: Existing and pending folders keyed by kitsuId.
        tasks_by_kitsu_id: Existing and pending tasks keyed by kitsuId.
        entity: The Kitsu task to sync.
    """
    if "task_type_name" not in entity:
        logging.debug(
            f"Task type {entity.get('task_type_id')!r} not found for task"
            f" {entity['name']!r} ({entity['id']}); skipping."
        )
        return

    name_label = create_name_and_label(entity["name"])
    if not is_valid_name_and_label(name_label):
        logging.warning(
            f"Skipping task {entity['name']!r} ({entity['id']}): name is not"
            " a valid AYON name/label."
        )
        return
    # Update an existing task with only the changed fields.
    if existing := tasks_by_kitsu_id.get(entity["id"]):
        changes = prepare_changes(
            existing,
            {
                "name": name_label["name"],
                "label": name_label["label"],
                "taskType": entity["task_type_name"],
                "status": entity["task_status_name"],
                "assignees": entity["assignees"],
            },
            "task",
        )
        if changes:
            session.update_entity(
                project_name, "task", existing["id"], changes
            )
        return

    # New task: attach it to the parent folder resolved through the id map.
    if not (parent := folders_by_kitsu_id.get(entity["entity_id"])):
        logging.warning(
            f"Parent folder not found for task {entity['name']!r}"
            f" ({entity['entity_id']}); skipping."
        )
        return

    task_id = create_entity_id()
    session.create_task(
        project_name,
        name=name_label["name"],
        label=name_label["label"],
        task_type=entity["task_type_name"],
        folder_id=parent["id"],
        status=entity["task_status_name"],
        assignees=entity["assignees"],
        data={"kitsuId": entity["id"]},
        task_id=task_id,
    )
    tasks_by_kitsu_id[entity["id"]] = {
        "id": task_id,
        "name": name_label["name"],
        "label": name_label["label"],
        "folderId": parent["id"],
        "taskType": entity["task_type_name"],
        "status": entity["task_status_name"],
        "assignees": entity["assignees"],
        "data": {"kitsuId": entity["id"]},
    }
