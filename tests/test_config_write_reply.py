"""Tests for the products known to Home Assistant after a file write."""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from custom_components.deltadore_tydom.tydom import MessageHandler as handler_module
from custom_components.deltadore_tydom.tydom.tydom_client import (
    TydomClient,
    TydomClientApiClientCommunicationError,
)

DEVICE_ID = 1693549636
BUTTONS = {1: 1693549636, 2: 1693549661}


def _config(*buttons: int) -> dict:
    """Return a gateway file with some buttons of one remote control."""
    return {
        "endpoints": [
            {
                "id_device": DEVICE_ID,
                "id_endpoint": BUTTONS[button],
                "name": f"CG_DD_COMMON_BUTTON{button}",
                "first_usage": "remoteControl",
                "last_usage": "remoteControl",
            }
            for button in buttons
        ],
        "groups": [],
    }


class ConfigWriteReplyTests(IsolatedAsyncioTestCase):
    """Answer the requests of a real client like a TYWELL PRO."""

    def setUp(self) -> None:
        """Isolate the shared product maps and connect a fake gateway."""
        for name in (
            "device_name",
            "device_type",
            "device_endpoint",
            "device_metadata",
            "device_tutorial_id",
            "endpoint_config",
            "_configured_endpoint_data_by_gateway",
            "_removed_configured_radio_endpoint_uids_by_gateway",
        ):
            patcher = patch.dict(getattr(handler_module, name), clear=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TydomClient(None, "gateway", "mac", "password", host="host")
        self.handler = self.client._message_handler
        self.status = 200
        self.client.send_bytes = self._answer

    async def _answer(self, request: bytes) -> None:
        """Answer one file write with the name and version of the file."""
        head = request.partition(b"\r\n\r\n")[0].decode()
        transaction_id = head.partition("Transac-Id: ")[2].partition("\r\n")[0]
        body = b'{"filename" : "site.json" , "version" : "189"}'
        await self.handler.route_response(
            f"HTTP/1.1 {self.status} Status\r\n"
            "Uri-Origin: /configs/file\r\n"
            "Content-Type: application/json\r\n"
            f"Transac-Id: {transaction_id}\r\n"
            f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )

    async def _known_buttons(self) -> list[int]:
        """Return the buttons which still receive live data."""
        for endpoint_id in BUTTONS.values():
            handler_module.device_metadata[f"{endpoint_id}_{DEVICE_ID}"] = {
                "action": {"type": "string"}
            }
        data = [{"name": "action", "validity": "upToDate", "value": "IDLE"}]
        devices = await self.handler.parse_devices_data(
            [
                {
                    "id": DEVICE_ID,
                    "endpoints": [
                        {"id": endpoint_id, "error": 0, "data": data}
                        for endpoint_id in BUTTONS.values()
                    ],
                }
            ],
            None,
        )
        return [device.button_number for device in devices]

    async def test_write_updates_the_known_products(self) -> None:
        """Only the products left in the written file stay known."""
        await self.handler.parse_config_data(_config(1, 2), None)
        self.assertEqual(await self._known_buttons(), [1, 2])

        with self.assertNoLogs(handler_module.LOGGER, "WARNING"):
            await self.client.post_config_file_document(_config(1))
        self.assertEqual(await self._known_buttons(), [1])

        await self.client.post_config_file_document(_config(1, 2))
        self.assertEqual(await self._known_buttons(), [1, 2])

    async def test_refused_write_keeps_the_known_products(self) -> None:
        """A write that failed does not change what is known."""
        await self.handler.parse_config_data(_config(1, 2), None)
        self.status = 500

        with self.assertRaises(TydomClientApiClientCommunicationError):
            await self.client.post_config_file_document(_config(1))

        self.assertEqual(await self._known_buttons(), [1, 2])

    async def test_accepted_write_never_fails_on_its_content(self) -> None:
        """An entry the parser cannot read must not look like a failed write."""
        document = _config(1)
        document["endpoints"].append({"id_device": 7, "id_endpoint": 7})

        await self.client.post_config_file_document(document)
