import asyncio
import json
import logging

from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from django.db.models import Q

from .models import Package, RoundTripOrder
from .services.current_package_updates import current_packages_group_name


logger = logging.getLogger(__name__)


class PackageAssignmentConsumer(AsyncWebsocketConsumer):
    subscribed_to_groups = False

    async def connect(self):
        try:
            await self._connect()
        except Exception as exc:
            logger.exception("WebSocket connect failed unexpectedly")
            try:
                await self.close(
                    code=4500,
                    reason=f"{exc.__class__.__name__}: {exc}",
                )
            except Exception:
                pass

    async def _connect(self):
        self.user = self.scope.get("user")
        if not self.user or not self.user.is_authenticated:
            reason = self.scope.get("auth_error") or "Authentication required."
            await self.close(code=4401, reason=reason)
            return

        self.package_id = self.scope["url_route"]["kwargs"].get("package_id")
        self.round_trip_id = self.scope["url_route"]["kwargs"].get("round_trip_id")
        if self.package_id is not None and not await self._can_access_package(
            self.package_id
        ):
            await self.close(
                code=4403,
                reason="Not authorized to access this package.",
            )
            return
        if self.round_trip_id is not None and not await self._can_access_round_trip(
            self.round_trip_id
        ):
            await self.close(code=4403, reason="Not authorized to access this round trip.")
            return

        self.group_name = (
            f"round_trip_{self.round_trip_id}" if self.round_trip_id is not None
            else (f"package_{self.package_id}" if self.package_id is not None
                  else current_packages_group_name(self.user.id))
        )

        # Accept first so a slow/unreachable channel layer never blocks the handshake.
        await self.accept()

        self.subscribed_to_groups = False
        try:
            await asyncio.wait_for(
                self.channel_layer.group_add(self.group_name, self.channel_name),
                timeout=5,
            )
            self.subscribed_to_groups = True
        except Exception as exc:
            logger.warning("WebSocket group subscribe failed: %s", exc)

        await self.send(
            text_data=json.dumps(
                {
                    "event": "connected",
                    "data": {
                        "group": self.group_name,
                        "package_id": self.package_id,
                        "round_trip_id": self.round_trip_id,
                        "subscribed": self.subscribed_to_groups,
                    },
                }
            )
        )

    async def disconnect(self, close_code):
        logger.info(
            "WebSocket disconnect: group=%s close_code=%s",
            getattr(self, "group_name", None),
            close_code,
        )
        if not self.subscribed_to_groups:
            return

        try:
            await asyncio.wait_for(
                self.channel_layer.group_discard(self.group_name, self.channel_name),
                timeout=5,
            )
        except Exception as exc:
            logger.warning("WebSocket group unsubscribe failed: %s", exc)

    async def package_assigned(self, event):
        payload = event.get("payload", {})
        package_id = payload.get("package_id")
        if not package_id or not await self._can_access_package(package_id):
            return

        logger.info(
            "WebSocket event delivered: package_assigned package_id=%s",
            package_id,
        )
        await self.send(
            text_data=json.dumps(
                {
                    "event": "package_assigned",
                    "data": payload,
                },
                default=str,
            )
        )

    async def current_packages_changed(self, event):
        """Tell the dashboard to refresh its server-authoritative REST list."""
        await self.send(
            text_data=json.dumps(
                {
                    "event": "current_packages_changed",
                    "data": event.get("payload", {}),
                }
            )
        )

    async def current_round_trips_changed(self, event):
        """Tell customer screens to refresh their separate round-trip feed."""
        await self.send(
            text_data=json.dumps(
                {
                    "event": "current_round_trips_changed",
                    "data": event.get("payload", {}),
                }
            )
        )

    async def round_trip_assigned(self, event):
        payload = event.get("payload", {})
        if not await self._can_access_round_trip(payload.get("round_trip_id")):
            return
        await self.send(text_data=json.dumps({"event": "round_trip_assigned", "data": payload}))

    @database_sync_to_async
    def _can_access_round_trip(self, round_trip_id):
        return RoundTripOrder.objects.filter(id=round_trip_id).filter(
            Q(sender__user_id=self.user.id) | Q(recipient__user_id=self.user.id)
            | Q(biker__user_id=self.user.id)
        ).exists()

    @database_sync_to_async
    def _can_access_package(self, package_id):
        """Allow only a package's sender, receiver, or assigned biker."""
        return Package.objects.filter(id=package_id).filter(
            Q(sender__user_id=self.user.id)
            | Q(receiver__user_id=self.user.id)
            | Q(biker__user_id=self.user.id)
        ).exists()
