import time
from typing import TYPE_CHECKING, Any

import ayon_api
import gazu
from nxtools import logging

if TYPE_CHECKING:
    from .processor import KitsuProcessor

from .utils import (
    get_asset_types,
    get_ayon_users_by_email,
    get_persons_by_id,
    get_persons_to_update,
    get_project_entity,
    get_statuses,
    get_task_persons,
    get_task_types,
    preprocess_asset,
    preprocess_task,
)
from .utils import move_folders_by_asset_type


def get_assets(
    kitsu_project_id: str, asset_types: dict[str, str]
) -> list[dict[str, str]]:
    assets: list[dict[str, str]] = []
    for record in gazu.asset.all_assets_for_project(kitsu_project_id):
        assets.append(preprocess_asset(kitsu_project_id, record, asset_types))
    return assets


def get_tasks(
    kitsu_project_id: str,
    task_types: dict[str, str],
    task_statuses: dict[str, str],
    persons_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Fetch and preprocess project tasks with AYON assignee names.

    Args:
        kitsu_project_id: Kitsu project whose tasks are fetched.
        task_types: Kitsu task type names keyed by type ID.
        task_statuses: Kitsu task status names keyed by status ID.
        persons_by_id: Kitsu persons keyed by ID for resolving task assignees.
    """
    ayon_users_by_email = get_ayon_users_by_email()

    tasks: list[dict[str, Any]] = []
    for record in gazu.task.all_tasks_for_project(kitsu_project_id):
        record["persons"] = get_task_persons(record, persons_by_id)
        tasks.append(
            preprocess_task(
                record,
                task_types,
                task_statuses,
                ayon_users_by_email,
            )
        )
    return tasks


def get_casting_links(
    shots: list[dict[str, Any]],
    assets: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Get casting links for shots and assets.

    Fetche casting data from Kitsu for all shots and assets, group them by
    target entity, and create SyncCasting entities. Each SyncCasting entity
    contains the complete desired state (asset_ids with occurence counts) for
    full reconciliation, including deletion of stale links.

    Args:
        shots: List of shot dictionaries from gazu API, each containing at
            least
            an "id" field.
        assets: List of asset dictionaries from gazu API, each containing at
            least an "id" field.

    Returns:
        List of SyncCasting entity dictionaries. Each entity contains:
            - id: Unique identifier (format: "sync-casting-{target_id}")
            - type: "SyncCasting"
            - target_id: Kitsu ID of the shot or asset
            - target_type: "Shot" or "Asset"
            - asset_ids: Dictionary mapping asset Kitsu IDs to occurence counts
    """
    casting_entities: list[dict[str, Any]] = []

    # Get casting for shots (which assets are in each shot)
    for shot in shots:
        shot_id = shot.get("id")
        if not shot_id:
            continue
        try:
            casting = gazu.casting.get_shot_casting(shot)
        except Exception as e:
            logging.debug(f"Unable to fetch casting for shot {shot_id}: {e}")
            continue

        # Extract asset_ids with occurence count
        asset_ids: dict[str, int] = {}
        for item in casting or []:
            if isinstance(item, dict):
                asset_id = item.get("asset_id")
                nb_occurences = item.get("nb_occurences", 1)
            else:
                asset_id = item
                nb_occurences = 1
            if asset_id:
                asset_ids[asset_id] = (
                    asset_ids.get(asset_id, 0) + nb_occurences
                )

        # Create SyncCasting entity for this shot
        casting_entities.append({
            "id": f"sync-casting-{shot_id}",
            "type": "SyncCasting",
            "target_id": shot_id,
            "target_type": "Shot",
            "asset_ids": asset_ids,
        })

    # Get casting for assets (asset dependencies / nested assets)
    for asset in assets:
        asset_id = asset.get("id")
        if not asset_id:
            continue
        try:
            casting = gazu.casting.get_asset_casting(asset)
        except Exception as e:
            logging.debug(f"Unable to fetch casting for asset {asset_id}: {e}")
            continue

        # Extract asset_ids with occurence count
        asset_ids: dict[str, int] = {}
        for item in casting or []:
            if isinstance(item, dict):
                linked_asset_id = item.get("asset_id")
                nb_occurences = item.get("nb_occurences", 1)
            else:
                linked_asset_id = item
                nb_occurences = 1
            if linked_asset_id:
                asset_ids[linked_asset_id] = (
                    asset_ids.get(linked_asset_id, 0) + nb_occurences
                )

        # Create SyncCasting entity for this asset
        casting_entities.append({
            "id": f"sync-casting-{asset_id}",
            "type": "SyncCasting",
            "target_id": asset_id,
            "target_type": "Asset",
            "asset_ids": asset_ids,
        })

    logging.debug(f"Found {len(casting_entities)} SyncCasting entities")
    return casting_entities


def _raise_for_push_error(response: Any) -> None:
    """Raise when an AYON ``/push`` response indicates an HTTP error.

    Args:
        response: Response returned by ``ayon_api.post``.

    Raises:
        RuntimeError: When ``response.status_code`` is an integer >= 400 and
            ``raise_for_status`` did not already raise.
    """
    if response is None:
        return
    if hasattr(response, "raise_for_status"):
        response.raise_for_status()
    status_code = getattr(response, "status_code", None)
    if isinstance(status_code, int) and status_code >= 400:
        detail = (
            getattr(response, "detail", None)
            or getattr(response, "text", None)
            or ""
        )
        suffix = f": {detail}" if detail else ""
        raise RuntimeError(
            f"Kitsu push failed with HTTP status {status_code}{suffix}"
        )


def project_full_sync(
    parent: "KitsuProcessor", kitsu_project_id: str, project_name: str
):
    """Sync all entities from a Kitsu project to an Ayon project.

    Args:
        parent (KitsuProcessor): The parent processor
        kitsu_project_id (str): The Kitsu project id
        project_name (str): The Ayon
    """
    start_time = time.time()
    logging.info(f"Syncing kitsu project {kitsu_project_id} to {project_name}")

    if not (
        gazu.project.get_project(kitsu_project_id)["project_status_id"]
        == gazu.project.get_project_status_by_name("Open")["id"]
    ):
        logging.info(f"Skipping {project_name} as it's closed in kitsu")
        return

    asset_types = get_asset_types(kitsu_project_id)
    task_statuses = get_statuses()
    task_types = get_task_types(kitsu_project_id, ordered_list=True)
    persons_to_update = get_persons_to_update(parent.entrypoint)

    assets = get_assets(kitsu_project_id, asset_types)
    tasks = get_tasks(
        kitsu_project_id,
        task_types,
        task_statuses,
        get_persons_by_id(),
    )
    sync_casting_settings = (
        parent.settings.get("sync_settings", {})
        .get("sync_casting", {})
    )
    casting_enabled = sync_casting_settings.get("enabled", False)

    episodes = gazu.shot.all_episodes_for_project(kitsu_project_id)
    seqs = gazu.shot.all_sequences_for_project(kitsu_project_id)
    shots = gazu.shot.all_shots_for_project(kitsu_project_id)
    edits = gazu.edit.all_edits_for_project(kitsu_project_id)
    # Concepts were introduced at Kitsu/Zou v0.18.0.
    # If the user runs an older version if Kitsu, gazu.concept will
    #    throw an error.
    try:
        concepts = gazu.concept.all_concepts_for_project(kitsu_project_id)
    except Exception:
        concepts = []

    entities = (
        persons_to_update
        + assets
        + episodes
        + seqs
        + shots
        + edits
        + concepts
        + tasks
    )

    entities.append(get_project_entity(kitsu_project_id))

    if casting_enabled:
        entities += get_casting_links(shots, assets)

    for entity in entities:
        entity["ayon_server_url"] = ayon_api.get_base_url()

    # Re-parent existing assets whose type changed while the processor was
    # offline before pushing, so a new asset taking the old path does not
    # trigger a 409 sibling-name conflict on /push.
    if assets:
        move_folders_by_asset_type(project_name, assets)

    response = ayon_api.post(
        f"{parent.entrypoint}/push",
        project_name=project_name,
        entities=entities,
    )
    _raise_for_push_error(response)

    logging.info(
        f"Full Sync for project {project_name}"
        f" completed in {time.time() - start_time}s"
    )
