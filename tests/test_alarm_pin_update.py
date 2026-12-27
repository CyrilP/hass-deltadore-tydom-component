"""Tests for changing the alarm PIN in the integration options."""

import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import CONF_PIN

from custom_components.deltadore_tydom import update_listener
from custom_components.deltadore_tydom.const import (
    CONF_REFRESH_INTERVAL,
    CONF_ZONES_AWAY,
    CONF_ZONES_HOME,
    CONF_ZONES_NIGHT,
    DOMAIN,
)
from custom_components.deltadore_tydom.hub import Hub


class AlarmPinUpdateTests(IsolatedAsyncioTestCase):
    """Apply a new PIN without reloading the integration."""

    def setUp(self) -> None:
        """Set up a gateway configured with PIN 1111."""
        self.entry = SimpleNamespace(
            entry_id="entry",
            data={
                CONF_REFRESH_INTERVAL: "30",
                CONF_ZONES_HOME: "1",
                CONF_ZONES_AWAY: "2",
                CONF_ZONES_NIGHT: "3",
                CONF_PIN: "1111",
            },
        )
        self.hass = MagicMock()
        self.hub = Hub(
            self.hass,
            self.entry,
            "local",
            "001122334455",
            "password",
            "30",
            "1",
            "2",
            "3",
            "1111",
        )
        self.hub.entity_profile = MagicMock()
        self.hass.data = {DOMAIN: {"entry": self.hub}}
        self.client = self.hub._tydom_client
        self.client.send_bytes = AsyncMock()

    async def _arm(self) -> bytes:
        """Arm without typing a code and return the frame sent to the gateway."""
        acknowledged = asyncio.get_running_loop().create_future()
        acknowledged.set_result({"values": {"result": "ACK"}})
        with patch.object(
            self.client._message_handler,
            "create_alarm_command_waiter",
            return_value=acknowledged,
        ):
            await self.client.put_alarm_cdata("20", "10", value="ON")
        return self.client.send_bytes.await_args.args[0]

    async def test_new_pin_is_sent_without_reloading(self) -> None:
        """The next alarm command uses the PIN saved in the options."""
        self.assertIn(b'"pwd": "1111"', await self._arm())

        self.entry.data[CONF_PIN] = "2222"
        await update_listener(self.hass, self.entry)

        self.assertIn(b'"pwd": "2222"', await self._arm())

    async def test_removed_pin_is_forgotten(self) -> None:
        """A PIN removed from the options is no longer sent."""
        for removed in ("", None):
            with self.subTest(removed=removed):
                self.entry.data[CONF_PIN] = "1111"
                await update_listener(self.hass, self.entry)

                self.entry.data[CONF_PIN] = removed
                await update_listener(self.hass, self.entry)

                self.assertIn(b'"pwd": ""', await self._arm())
