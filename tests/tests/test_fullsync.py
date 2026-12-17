from pprint import pprint

import ayon_api
import pytest
from nxtools import logging
from processor import fullsync

from . import mock_data
from .fixtures import PROJECT_ID, PROJECT_NAME, api, gazu, kitsu_url, processor
from .fixtures import offline_processor

""" tests for services/processor/fullsync.py

    $ poetry run pytest tests/test_fullsync.py 
"""


def test_get_asset_types(gazu, monkeypatch):
    monkeypatch.setattr(
        gazu.asset,
        "all_asset_types_for_project",
        lambda x: mock_data.all_asset_types_for_project,
    )
    res = fullsync.get_asset_types(PROJECT_ID)

    assert res == {
        "asset-type-id-1": "Character",
        "asset-type-id-2": "Rig",
        "asset-type-id-3": "Location",
    }

    # # archived asset_types should be excluded??
    # data[0]['archived'] == True
    # monkeypatch.setattr(gazu.asset, 'all_asset_types_for_project', lambda x: data)

    # asset_types = fullsync.get_asset_types(PROJECT_ID)

    # assert asset_types == { 'id-2': 'Rig', 'id-3': 'Location'}


def test_get_task_types(gazu, monkeypatch):
    monkeypatch.setattr(
        gazu.task,
        "all_task_types_for_project",
        lambda x: mock_data.all_task_types_for_project,
    )
    res = fullsync.get_task_types(PROJECT_ID)
    assert res == {"task-type-id-1": "Animation", "task-type-id-2": "Compositing"}


def test_get_statuses(gazu, monkeypatch):
    monkeypatch.setattr(
        gazu.task,
        "all_task_statuses",
        lambda: mock_data.all_task_statuses,
    )
    res = fullsync.get_statuses()
    assert res == {"task-status-id-1": "Todo", "task-status-id-2": "Approved"}


def test_get_assets(gazu, monkeypatch):
    monkeypatch.setattr(
        gazu.asset,
        "all_assets_for_project",
        lambda x: mock_data.all_assets_for_project,
    )
    res = fullsync.get_assets(
        PROJECT_ID,
        {
            "asset-type-id-1": "Character2",
            "asset-type-id-2": "Rig2",
            "asset-type-id-3": "Location2",
        },
    )
    assert len(res) == 2
    assert res[0]["id"] == "asset-id-1"
    assert res[0]["asset_type_name"] == "Character2"

    assert res[1]["id"] == "asset-id-2"
    assert res[1]["asset_type_name"] == "Rig2"


def test_get_tasks(gazu, monkeypatch):
    monkeypatch.setattr(
        gazu.task,
        "all_tasks_for_project",
        lambda x: [dict(task) for task in mock_data.all_tasks_for_project],
    )
    monkeypatch.setattr(
        fullsync,
        "get_ayon_users_by_email",
        lambda: {
            "user-id-1@temp.com": "user.one",
            "user-id-3@temp.com": "user.three",
        },
    )
    persons_by_id = {
        "user-id-1": {**mock_data.all_persons[0], "id": "user-id-1"},
        "user-id-3": {**mock_data.all_persons[2], "id": "user-id-3"},
    }
    res = fullsync.get_tasks(
        PROJECT_ID,
        {"task-type-id-1": "Animation", "task-type-id-2": "Compositing"},
        {"task-status-id-1": "Todo", "task-status-id-2": "Approved"},
        persons_by_id,
    )

    assert len(res) == 2
    assert res[0]["name"] == "animation"
    assert res[0]["task_type_name"] == "Animation"
    assert res[0]["task_status_name"] == "Approved"
    assert set(res[0]["assignees"]) == {"user.one", "user.three"}
    assert res[1]["name"] == "compositing"
    assert res[1]["task_type_name"] == "Compositing"
    assert res[1]["task_status_name"] == "Todo"
    assert res[1]["assignees"] == []


def test_get_tasks_ignores_unknown_assignees(gazu, monkeypatch):
    person = mock_data.all_persons[0]
    persons_by_id = {person["id"]: person}
    task = {
        **mock_data.all_tasks_for_project[0],
        "assignees": [person["id"], "missing-person"],
    }
    monkeypatch.setattr(gazu.task, "all_tasks_for_project", lambda x: [task])
    monkeypatch.setattr(
        fullsync,
        "get_ayon_users_by_email",
        lambda: {person["email"]: "user.one"},
    )

    res = fullsync.get_tasks(
        PROJECT_ID,
        {"task-type-id-1": "Animation"},
        {"task-status-id-2": "Approved"},
        persons_by_id,
    )

    assert res[0]["persons"] == [{"email": person["email"]}]
    assert res[0]["assignees"] == ["user.one"]


@pytest.mark.parametrize(
    "settings, should_reparent",
    [
        ({"sync_settings": {"reparent_existing_assets": True}}, True),
        ({"sync_settings": {"reparent_existing_assets": False}}, False),
        ({"sync_settings": {}}, True),
        ({}, True),
    ],
)
def test_full_sync(
    gazu, offline_processor, monkeypatch, mocker, settings, should_reparent
):
    processor = offline_processor
    # mock all kitsu data coming from gazu
    monkeypatch.setattr(
        gazu.task,
        "all_task_types_for_project",
        lambda x: mock_data.all_task_types_for_project,
    )
    monkeypatch.setattr(
        gazu.asset,
        "all_asset_types_for_project",
        lambda x: mock_data.all_asset_types_for_project,
    )
    monkeypatch.setattr(
        gazu.task,
        "all_task_statuses",
        lambda: mock_data.all_task_statuses,
    )
    monkeypatch.setattr(
        gazu.shot,
        "all_episodes_for_project",
        lambda x: mock_data.all_episodes_for_project,
    )
    monkeypatch.setattr(
        gazu.shot,
        "all_sequences_for_project",
        lambda x: mock_data.all_sequences_for_project,
    )
    monkeypatch.setattr(
        gazu.shot,
        "all_shots_for_project",
        lambda x: mock_data.all_shots_for_project,
    )
    monkeypatch.setattr(
        gazu.asset,
        "all_assets_for_project",
        lambda x: mock_data.all_assets_for_project,
    )
    monkeypatch.setattr(
        gazu.task,
        "all_tasks_for_project",
        lambda x: [dict(task) for task in mock_data.all_tasks_for_project],
    )
    monkeypatch.setattr(
        gazu.person,
        "all_persons",
        lambda: mock_data.all_persons,
    )
    monkeypatch.setattr(
        fullsync,
        "get_persons_to_update",
        lambda entrypoint: mock_data.all_persons,
    )
    monkeypatch.setattr(fullsync, "get_ayon_users_by_email", lambda: {})
    reparent_mock = mocker.patch.object(
        fullsync, "move_folders_by_asset_type"
    )
    monkeypatch.setattr(
        gazu.person,
        "get_person",
        lambda x: mock_data.all_persons[0],
    )
    monkeypatch.setattr(
        gazu.edit,
        "all_edits_for_project",
        lambda x: mock_data.all_edits_for_project,
    )
    monkeypatch.setattr(
        gazu.concept,
        "all_concepts_for_project",
        lambda x: mock_data.all_concepts_for_project,
    )

    # mocker patches
    log_info = mocker.patch.object(logging, "info")
    api_patch = mocker.patch.object(ayon_api, "post")

    processor.entrypoint = "/addons/kitsu/9.9.9"
    processor.settings = settings
    res = fullsync.project_full_sync(processor, PROJECT_ID, "AYON_Project")

    # assert logging
    log_calls = log_info.call_args_list
    assert len(log_calls) == 2

    assert log_calls[0][0][0] == f"Syncing kitsu project {PROJECT_ID} to AYON_Project"
    assert log_calls[1][0][0].startswith(
        "Full Sync for project AYON_Project completed in "
    )

    # assert ayon api call
    api_patch.assert_called_once()
    args = api_patch.call_args.args
    kwargs = api_patch.call_args.kwargs

    assert args[0] == "/addons/kitsu/9.9.9/push"
    assert kwargs["project_name"] == "AYON_Project"
    assert len(kwargs["entities"]) == 19

    # Assert asset reparenting respects the sync setting.
    if should_reparent:
        reparent_mock.assert_called_once()
        assert reparent_mock.call_args.args[0] == "AYON_Project"
    else:
        reparent_mock.assert_not_called()
