import os
import socket
import sys
import threading
import time

import ayon_api
import gazu
from nxtools import log_traceback, logging

from .fullsync import project_full_sync
from .update_from_kitsu import (
    create_or_update_asset,
    create_or_update_concept,
    create_or_update_edit,
    create_or_update_episode,
    create_or_update_person,
    create_or_update_sequence,
    create_or_update_shot,
    create_or_update_task,
    create_or_update_casting,
    delete_asset,
    delete_concept,
    delete_edit,
    delete_episode,
    delete_person,
    delete_project,
    delete_sequence,
    delete_shot,
    delete_task,
    update_project,
)

if service_name := os.environ.get("AYON_SERVICE_NAME"):
    logging.user = service_name

SENDER = f"kitsu-processor-{socket.gethostname()}"

# How often the watchdog checks the Kitsu event client's connection state.
EVENT_WATCHDOG_INTERVAL = 30
# Force a full reconnect if the event client has been disconnected for
# longer than this, rather than letting socketio retry forever with a
# potentially stale auth token.
EVENT_WATCHDOG_MAX_DISCONNECTED = 120
# Delay between reconnect attempts of the Kitsu event client.
EVENT_RECONNECT_DELAY = 10

# Slow AYON writes can exceed the default 10s request timeout and trigger
# silent retries. AYON_SERVER_TIMEOUT can override this value.
REQUEST_TIMEOUT = float(os.environ.get("AYON_SERVER_TIMEOUT") or 60)


class KitsuServerError(Exception):
    pass


class KitsuSettingsError(Exception):
    pass


class KitsuProcessor:
    def __init__(self):
        #
        # Connect to Ayon
        #
        try:
            ayon_api.init_service()
            connected = True
        except Exception:
            log_traceback()
            connected = False

        if not connected:
            time.sleep(10)
            print("KitsuProcessor failed to connect to Ayon")
            sys.exit(1)

        ayon_api.set_timeout(REQUEST_TIMEOUT)

        #
        # Load settings and stuff...
        #

        self.addon_name = ayon_api.get_service_addon_name()
        self.addon_version = ayon_api.get_service_addon_version()
        self.settings = ayon_api.get_service_addon_settings()
        self.entrypoint = f"/addons/{self.addon_name}/{self.addon_version}"

        #
        # Get list of projects that have been paired
        #
        self.pairing_list = self.get_pairing_list()

        #
        # Get Kitsu server credentials from settings
        #

        try:
            self.kitsu_server_url = (
                self.settings.get("server").rstrip("/") + "/api"
            )

            email_secret = self.settings.get("login_email")
            password_secret = self.settings.get("login_password")

            if not email_secret:
                raise ValueError(f"Email secret `{email_secret}` not set")

            if not password_secret:
                raise ValueError(
                    f"Password secret `{password_secret}` not set"
                )

            try:
                self.kitsu_login_email = (
                    ayon_api.get_secret(email_secret)["value"]
                )
                self.kitsu_login_password = (
                    ayon_api.get_secret(password_secret)["value"]
                )
            except KeyError as e:
                raise KitsuSettingsError(f"Secret `{e}` not found") from e

            assert self.kitsu_login_password, "Kitsu password not set"
            assert self.kitsu_server_url, "Kitsu server not set"
            assert self.kitsu_login_email, "Kitsu email not set"
        except AssertionError as e:
            logging.error(f"KitsuProcessor failed to initialize: {e}")
            raise KitsuSettingsError() from e

        #
        # Connect to Kitsu
        #
        gazu.set_host(self.kitsu_server_url)
        if not gazu.client.host_is_valid():
            raise KitsuServerError(
                f"Kitsu server `{self.kitsu_server_url}` is not valid"
            )

        try:
            gazu.log_in(self.kitsu_login_email, self.kitsu_login_password)
            logging.info(f"Gazu logged in as {self.kitsu_login_email}")
        except gazu.exception.AuthFailedException as e:
            raise KitsuServerError(f"Kitsu login failed: {e}") from e

        # Zou access tokens expire after 7 days: re-login on 401 and let
        # gazu replay the failed request.
        self._relogging_in = False

        def relogin(client, path):
            if self._relogging_in:
                return False
            self._relogging_in = True
            try:
                gazu.log_in(
                    self.kitsu_login_email,
                    self.kitsu_login_password,
                    client=client,
                )
                logging.info(f"Kitsu session renewed (on {path})")
                return True
            except Exception:
                log_traceback("Kitsu re-login failed")
                return False
            finally:
                self._relogging_in = False

        gazu.client.default_client.callback_not_authenticated = relogin

        # init event client
        self.kitsu_events_url = self.kitsu_server_url.replace(
            "api", "socket.io"
        )
        gazu.set_event_host(self.kitsu_events_url)
        self.event_client = None

        # ============= Add Kitsu Event Listeners ==============
        # Connects the event client and (re)connects it
        # whenever the connection drops or the watchdog forces it.
        gazu_listener_thread = threading.Thread(
            target=self.run_gazu_listeners, daemon=True
        )
        gazu_listener_thread.start()

        # python-socketio's own reconnection logic can get stuck
        # retrying forever using a stale auth header (captured once at
        # connect time), e.g. after the Kitsu server restarts or the
        # access token expires.
        # This watchdog detects that and forces a clean reconnect.
        gazu_watchdog_thread = threading.Thread(
            target=self.watch_gazu_connection, daemon=True
        )
        gazu_watchdog_thread.start()

    def run_gazu_listeners(self):
        """(Re)connect the Kitsu event client and listen for events.

        Runs forever in its own thread. Whenever the connection is lost,
        dropped, or closed by the watchdog, this re-authenticates with Kitsu
        (in case the access token has expired) and reconnects.
        """
        while True:
            try:
                gazu.log_in(
                    self.kitsu_login_email, self.kitsu_login_password
                )
            except Exception:
                log_traceback(
                    "Failed to re-login to Kitsu before (re)connecting "
                    "the event client"
                )
                time.sleep(EVENT_RECONNECT_DELAY)
                continue

            try:
                self.event_client = gazu.events.init(ssl_verify=True)
                self.add_gazu_listeners()
                logging.info("Gazu event listeners added")
                gazu.events.run_client(self.event_client)
            except Exception:
                log_traceback("Gazu event client crashed")

            logging.warning(
                "Gazu event listener disconnected, reconnecting in "
                f"{EVENT_RECONNECT_DELAY}s..."
            )
            try:
                if self.event_client is not None:
                    self.event_client.disconnect()
            except Exception:
                pass
            time.sleep(EVENT_RECONNECT_DELAY)

    def watch_gazu_connection(self):
        """Force a full reconnect if the event client stays disconnected.

        Disconnecting here causes `run_gazu_listeners` to loop around and
        reconnect with a freshly logged-in client.
        """
        disconnected_since = None
        while True:
            time.sleep(EVENT_WATCHDOG_INTERVAL)

            connected = bool(
                self.event_client and self.event_client.connected
            )
            if connected:
                disconnected_since = None
                continue

            if disconnected_since is None:
                disconnected_since = time.time()
                continue

            if (
                time.time() - disconnected_since
                > EVENT_WATCHDOG_MAX_DISCONNECTED
            ):
                logging.warning(
                    "Kitsu event client has been disconnected for over "
                    f"{EVENT_WATCHDOG_MAX_DISCONNECTED}s, forcing "
                    "reconnect"
                )
                try:
                    self.event_client.disconnect()
                except Exception:
                    log_traceback()
                disconnected_since = None

    def add_gazu_listeners(self):
        gazu.events.add_listener(
            self.event_client,
            "project:update",
            lambda data: update_project(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "project:delete",
            lambda data: delete_project(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "asset:new",
            lambda data: create_or_update_asset(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "asset:update",
            lambda data: create_or_update_asset(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "asset:delete",
            lambda data: delete_asset(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "episode:new",
            lambda data: create_or_update_episode(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "episode:update",
            lambda data: create_or_update_episode(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "episode:delete",
            lambda data: delete_episode(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "sequence:new",
            lambda data: create_or_update_sequence(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "sequence:update",
            lambda data: create_or_update_sequence(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "sequence:delete",
            lambda data: delete_sequence(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "shot:new",
            lambda data: create_or_update_shot(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "shot:update",
            lambda data: create_or_update_shot(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "shot:casting-update",
            lambda data: create_or_update_casting(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "asset:casting-update",
            lambda data: create_or_update_casting(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "shot:delete",
            lambda data: delete_shot(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "task:new",
            lambda data: create_or_update_task(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "task:update",
            lambda data: create_or_update_task(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "task:delete",
            lambda data: delete_task(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "edit:new",
            lambda data: create_or_update_edit(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "edit:update",
            lambda data: create_or_update_edit(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "edit:delete",
            lambda data: delete_edit(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "person:new",
            lambda data: create_or_update_person(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "person:update",
            lambda data: create_or_update_person(self, data),
        )
        gazu.events.add_listener(
            self.event_client,
            "person:delete",
            lambda data: delete_person(self, data),
        )
        # Concept events were fixed in Zou 0.19.0, so listen only if
        # the user is running Zou euqual or above 0.19.0
        if tuple(gazu.client.get_api_version().split(".")) >= ("0", "19", "0"):
            gazu.events.add_listener(
                self.event_client,
                "concept:new",
                lambda data: create_or_update_concept(self, data),
            )
            gazu.events.add_listener(
                self.event_client,
                "concept:update",
                lambda data: create_or_update_concept(self, data),
            )
            gazu.events.add_listener(
                self.event_client,
                "concept:delete",
                lambda data: delete_concept(self, data),
            )

    def get_pairing_list(self) -> dict[str, str | None]:
        """maintain the ayon project name of each kitsu project, so that we
        can check the kitsu change is in a paired project

        The endpoint lists every kitsu project, the ones that are not paired
        yet carrying a null ayon project name.
        """
        logging.info("get_pairing_list")
        res = ayon_api.get(f"{self.entrypoint}/pairing")

        assert res.status_code == 200, (
            f"{self.entrypoint}/pairing failed. "
            f" Status code '{res.status_code}': {res.detail}"
        )

        return {
            pair["kitsuProjectId"]: pair["ayonProjectName"]
            for pair in res.data
        }

    def get_paired_ayon_project(self, kitsu_project_id: str) -> str | None:
        """returns the ayon project if paired else None"""
        return self.pairing_list.get(kitsu_project_id)

    def set_paired_ayon_project(
        self, kitsu_project_id: str, ayon_project_name: str
    ):
        """pair a kitsu project with an ayon one"""
        self.pairing_list[kitsu_project_id] = ayon_project_name

    def start_processing(self):
        logging.info("KitsuProcessor started")
        startup = True

        while True:
            # Sync all paired projects
            if startup:
                logging.info("Running sync for all paired projects")
                for project_id, project_name in self.pairing_list.items():
                    if not project_id or not project_name:
                        continue
                    try:
                        project_full_sync(self, project_id, project_name)
                    except Exception:
                        log_traceback(
                            f"Unable to sync kitsu project {project_name}"
                        )
                startup = False

            # Check for a new sync job
            job = ayon_api.enroll_event_job(
                source_topic="kitsu.sync_request",
                target_topic="kitsu.sync",
                sender=SENDER,
                description="Syncing Kitsu to Ayon",
                max_retries=3,
            )

            if not job:
                time.sleep(5)
                continue

            src_job = ayon_api.get_event(job["dependsOn"])

            kitsu_project_id = src_job["summary"]["kitsuProjectId"]
            ayon_project_name = src_job["project"]

            ayon_api.update_event(
                job["id"],
                sender=SENDER,
                status="in_progress",
                project_name=ayon_project_name,
                description="Syncing Kitsu project...",
            )

            try:
                project_full_sync(self, kitsu_project_id, ayon_project_name)

                # if successful add the pair to the list
                self.set_paired_ayon_project(
                    kitsu_project_id, ayon_project_name
                )
            except Exception:
                log_traceback(
                    f"Unable to sync kitsu project {ayon_project_name}"
                )

                ayon_api.update_event(
                    job["id"],
                    sender=SENDER,
                    status="failed",
                    project_name=ayon_project_name,
                    description="Sync failed",
                )
            else:
                ayon_api.update_event(
                    job["id"],
                    sender=SENDER,
                    status="finished",
                    project_name=ayon_project_name,
                    description="Kitsu sync finished",
                )

        logging.info("KitsuProcessor finished processing")
        gazu.log_out()
