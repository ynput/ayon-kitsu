from typing import Type, Any

from fastapi.responses import JSONResponse
from nxtools import logging

from ayon_server.addons import BaseServerAddon
from ayon_server.api.dependencies import CurrentUser
from ayon_server.exceptions import ForbiddenException, InvalidSettingsException
from ayon_server.secrets import Secrets

from .kitsu import Kitsu, KitsuMock
from .kitsu.init_pairing import (
    InitPairingRequest,
    SyncRequestResponseModel,
    init_pairing,
    sync_request,
)
from .kitsu.pairing_list import PairingItemModel, get_pairing_list
from .kitsu.sync_status import SyncStatusResponseModel, get_sync_status
from .kitsu.user_list import get_user_sync_list
from .kitsu.push import (
    PushEntitiesRequestModel,
    RemoveEntitiesRequestModel,
    push_entities,
    remove_entities,
)
from .settings import (
    KitsuSettings,
    DEFAULT_VALUES,
    convert_settings_overrides,
)

#
# Events:
#
# kitsu.sync_request
# - created when a project is imported.
# - worker enrolls to this event to perform full sync
#


class KitsuAddon(BaseServerAddon):
    settings_model: Type[KitsuSettings] = KitsuSettings
    frontend_scopes = {
        "settings": {},
    }

    kitsu: Kitsu | None = None

    async def get_default_settings(self):
        settings_model_cls = self.get_settings_model()
        return settings_model_cls(**DEFAULT_VALUES)

    #
    # Initialization
    #

    def initialize(self):
        self.add_endpoint("/pairing", self.list_pairings, method="GET")
        self.add_endpoint("/pairing", self.init_pairing, method="POST")
        self.add_endpoint("/sync/{project_name}", self.sync, method="POST")
        self.add_endpoint("/sync-status", self.sync_status, method="GET")
        self.add_endpoint("/push", self.push, method="POST")
        self.add_endpoint("/remove", self.remove, method="POST")
        self.add_endpoint("/users", self.list_users, method="GET")

    async def setup(self):
        pass

    #
    # Endpoints
    #

    async def sync(
        self,
        user: CurrentUser,
        project_name: str,
    ) -> SyncRequestResponseModel:
        if not user.is_manager:
            raise ForbiddenException("Only managers can sync Kitsu projects")
        return await sync_request(project_name, user)

    async def sync_status(
        self,
        user: CurrentUser,
        include_settings: bool = True,
    ) -> SyncStatusResponseModel:
        if not user.is_manager:
            raise ForbiddenException(
                "Only managers can view Kitsu sync status"
            )
        return await get_sync_status(
            self, include_settings=include_settings
        )

    async def push(
        self,
        user: CurrentUser,
        payload: PushEntitiesRequestModel,
    ):
        if not user.is_manager:
            raise ForbiddenException("Only managers can sync Kitsu projects")
        return await push_entities(
            self,
            user=user,
            payload=payload,
        )

    async def remove(
        self,
        user: CurrentUser,
        payload: RemoveEntitiesRequestModel,
    ):
        logging.info(f"payload: {str(payload)}")
        if not user.is_manager:
            raise ForbiddenException("Only managers can sync Kitsu projects")
        return await remove_entities(
            self,
            user=user,
            payload=payload,
        )

    async def list_pairings(
        self,
        user: CurrentUser,
        mock: bool = False,
    ) -> list[PairingItemModel]:
        if not user.is_manager:
            raise ForbiddenException("Only managers can list Kitsu pairings")
        await self.ensure_kitsu(mock)
        return await get_pairing_list(self)

    async def list_users(self, user: CurrentUser) -> list[dict[str, Any]]:
        if not user.is_manager:
            raise ForbiddenException("Only managers can list AYON users")

        users = await get_user_sync_list()
        return [
            {
                "name": user.name,
                "kitsu_id": user.kitsu_id,
                "email": user.email,
                "full_name": user.full_name,
                "active": user.active,
            }
            for user in users
        ]

    async def init_pairing(
        self,
        user: CurrentUser,
        request: InitPairingRequest,
    ) -> JSONResponse:
        if not user.is_manager:
            raise ForbiddenException("Only managers can pair Kitsu projects")
        await self.ensure_kitsu()
        result = await init_pairing(self, user, request)
        content = (
            result.model_dump(by_alias=True)
            if hasattr(result, "model_dump")
            else result.dict(by_alias=True)
        )
        return JSONResponse(
            status_code=201,
            content=content,
        )

    #
    # Helpers
    #
    async def ensure_kitsu(self, mock: bool = False):
        if self.kitsu is not None:
            return

        if mock is True:
            self.kitsu = KitsuMock()
            return

        settings = await self.get_studio_settings()
        if not settings.server:
            raise InvalidSettingsException("Kitsu server is not set")

        actual_email = await Secrets.get(settings.login_email)
        actual_password = await Secrets.get(settings.login_password)

        if not actual_email:
            raise InvalidSettingsException("Kitsu email secret is not set")

        if not actual_password:
            raise InvalidSettingsException("Kitsu password secret is not set")

        self.kitsu = Kitsu(settings.server, actual_email, actual_password)

    async def convert_settings_overrides(
        self,
        source_version: str,
        overrides: dict[str, Any],
    ) -> dict[str, Any]:
        await convert_settings_overrides(source_version, overrides)
        return await super().convert_settings_overrides(
            source_version, overrides
        )
