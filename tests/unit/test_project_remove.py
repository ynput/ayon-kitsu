"""Project removal regressions; run with the AYON backend dependencies.

    python -m unittest discover -s tests/unit -p test_project_remove.py
"""

import unittest
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

if find_spec("ayon_server") is None:
    raise unittest.SkipTest(
        "Project removal tests require AYON backend dependencies"
    )

from api.projects import projects as ayon_projects
from ayon_server.exceptions import NotFoundException

from server.kitsu import push
from server.settings import DEFAULT_VALUES, KitsuSettings


class ProjectRemovalTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the real dispatcher and helper without deleting projects."""

    def setUp(self):
        self.settings = KitsuSettings(**DEFAULT_VALUES)
        self.addon = SimpleNamespace(
            get_studio_settings=AsyncMock(return_value=self.settings)
        )
        self.user = SimpleNamespace(name="test-manager", is_manager=True)
        self.project = SimpleNamespace(
            name="test_project",
            data={"kitsuProjectId": "kitsu-project-id"},
            skeleton=False,
            delete=AsyncMock(),
        )
        self.entity = {
            "id": "kitsu-project-id",
            "type": "Project",
        }
        self.payload = push.RemoveEntitiesRequestModel(
            project_name=self.project.name, entities=[self.entity]
        )
        self.load = self.enterContext(
            patch.object(
                push.ProjectEntity, "load",
                new=AsyncMock(return_value=self.project),
            )
        )
        self.trash = AsyncMock()
        self.storage = self.enterContext(
            patch.object(
                ayon_projects.Storages, "project",
                new=AsyncMock(return_value=SimpleNamespace(trash=self.trash)),
            )
        )
        self.unassign_users = self.enterContext(
            patch.object(
                ayon_projects, "unassign_users_from_deleted_projects",
                new_callable=AsyncMock,
            )
        )
        self.dispatch = self.enterContext(
            patch.object(
                ayon_projects.EventStream, "dispatch", new_callable=AsyncMock,
            )
        )
        self.update = self.enterContext(
            patch.object(push, "update_project", new=AsyncMock())
        )

    async def remove(self):
        """Run the project-removal request with the current test state."""
        return await push.remove_entities(
            self.addon, self.user, self.payload
        )

    async def test_disabled_setting_does_not_load_or_delete_project(self):
        result = await self.remove()
        self.assertEqual(result, {"folders": {}, "tasks": {}})
        self.load.assert_not_awaited()
        self.project.delete.assert_not_awaited()
        self.update.assert_not_awaited()

    async def test_enabled_setting_runs_backend_project_cleanup(self):
        self.settings.sync_settings.delete_projects = True
        self.payload.entities[0]["ayon_server_url"] = "https://other.invalid"
        with (
            patch.object(push.Session, "create") as create_session,
            patch.object(push.httpx, "AsyncClient") as http_client,
        ):
            await self.remove()
            create_session.assert_not_called()
            http_client.assert_not_called()

        self.project.delete.assert_awaited_once()
        self.storage.assert_awaited_once_with(self.project.name)
        self.trash.assert_awaited_once()
        self.unassign_users.assert_awaited_once()
        self.dispatch.assert_awaited_once_with(
            "entity.project.deleted",
            project=self.project.name,
            description=f"Deleted project {self.project.name}",
        )
        self.update.assert_not_awaited()

    async def test_mismatched_pairing_is_not_deleted(self):
        self.settings.sync_settings.delete_projects = True
        self.project.data["kitsuProjectId"] = "another-kitsu-project"
        await self.remove()
        self.project.delete.assert_not_awaited()

    async def test_unpaired_project_is_not_deleted(self):
        self.settings.sync_settings.delete_projects = True
        self.project.data.clear()
        await self.remove()
        self.project.delete.assert_not_awaited()

    async def test_missing_id_is_rejected_before_deletion(self):
        self.settings.sync_settings.delete_projects = True
        self.payload.entities[0].pop("id")
        with self.assertRaisesRegex(ValueError, "Key 'id' not set"):
            await self.remove()
        self.project.delete.assert_not_awaited()

    async def test_empty_id_is_rejected_before_deletion(self):
        self.settings.sync_settings.delete_projects = True
        self.payload.entities[0]["id"] = ""
        with self.assertRaisesRegex(ValueError, "cannot be empty"):
            await self.remove()
        self.project.delete.assert_not_awaited()

    async def test_already_missing_project_is_a_noop(self):
        self.settings.sync_settings.delete_projects = True
        self.load.side_effect = NotFoundException("Already removed")
        self.assertEqual(await self.remove(), {"folders": {}, "tasks": {}})
        self.project.delete.assert_not_awaited()

    async def test_duplicate_project_entry_reloads_deleted_project(self):
        self.settings.sync_settings.delete_projects = True
        self.payload.entities.append(dict(self.entity))

        async def mark_removed():
            self.load.side_effect = NotFoundException("Already removed")

        self.project.delete.side_effect = mark_removed
        await self.remove()
        self.project.delete.assert_awaited_once()

    async def test_backend_deletion_failure_is_not_reported_as_success(self):
        self.settings.sync_settings.delete_projects = True
        self.project.delete.side_effect = RuntimeError("Could not delete")
        with self.assertRaisesRegex(RuntimeError, "Could not delete"):
            await self.remove()
        self.dispatch.assert_not_awaited()

    async def test_other_project_load_failures_are_not_swallowed(self):
        self.settings.sync_settings.delete_projects = True
        self.load.side_effect = RuntimeError("Database unavailable")
        with self.assertRaisesRegex(RuntimeError, "Database unavailable"):
            await self.remove()
        self.project.delete.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
