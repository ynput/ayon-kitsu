"""Regression tests for Kitsu client reuse with AYON backend dependencies."""

import unittest
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

if find_spec("ayon_server") is None:
    raise unittest.SkipTest("Kitsu connection tests require AYON backend dependencies")

from ayon_server.exceptions import InvalidSettingsException

from server.addon import KitsuAddon


class KitsuConnectionTests(unittest.IsolatedAsyncioTestCase):
    """Exercise connection refresh without contacting Kitsu."""

    async def test_refreshes_client_when_url_or_secrets_change(self):
        settings = SimpleNamespace(
            server="http://old.example",
            login_email="email",
            login_password="password",
        )
        values = {"email": "service@example.com", "password": "old-password"}
        addon = SimpleNamespace(
            kitsu=None, get_studio_settings=AsyncMock(return_value=settings)
        )

        with patch("server.addon.Secrets.get", new=AsyncMock(side_effect=values.get)):
            await KitsuAddon.ensure_kitsu(addon)
            original = addon.kitsu
            original.token = "existing-token"

            await KitsuAddon.ensure_kitsu(addon)
            self.assertIs(addon.kitsu, original)
            self.assertEqual(addon.kitsu.token, "existing-token")

            settings.server = "http://new.example"
            await KitsuAddon.ensure_kitsu(addon)
            updated = addon.kitsu
            self.assertEqual(updated.base_url, settings.server)
            self.assertIsNone(updated.token)

            values["password"] = "rotated-password"
            await KitsuAddon.ensure_kitsu(addon)
            self.assertIsNot(addon.kitsu, updated)
            self.assertEqual(addon.kitsu.password, "rotated-password")

            del values["password"]
            with self.assertRaisesRegex(InvalidSettingsException, "password"):
                await KitsuAddon.ensure_kitsu(addon)
