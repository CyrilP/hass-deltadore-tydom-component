"""Tests for the products known to Home Assistant after a file write."""

import json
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
        self.reply = b'{"filename" : "site.json" , "version" : "189"}'
        self.content_type = "application/json"
        self.client.send_bytes = self._answer

    async def _answer(self, request: bytes) -> None:
        """Answer one file write with the name and version of the file."""
        head = request.partition(b"\r\n\r\n")[0].decode()
        transaction_id = head.partition("Transac-Id: ")[2].partition("\r\n")[0]
        await self._receive(
            self.reply,
            transaction_id,
            status=self.status,
            content_type=self.content_type,
        )

    async def _receive(
        self,
        body: bytes,
        transaction_id: str = "0",
        *,
        status: int = 200,
        content_type: str = "application/json",
        path: str = "/configs/file",
    ) -> None:
        """Handle one message from the gateway."""
        await self.handler.route_response(
            f"HTTP/1.1 {status} Status\r\n"
            f"Uri-Origin: {path}\r\n"
            f"Content-Type: {content_type}\r\n"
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
        self.assertEqual(self.handler._config_writes, {})

    async def test_any_accepted_reply_updates_the_known_products(self) -> None:
        """The content of the reply does not matter once the write is accepted."""
        for reply, content_type in (
            (b"", "application/json"),
            (self.reply, "application/json; charset=UTF-8"),
            (self.reply, "text/html"),
        ):
            with self.subTest(reply=reply, content_type=content_type):
                await self.handler.parse_config_data(_config(1, 2), None)
                self.reply, self.content_type = reply, content_type

                await self.client.post_config_file_document(_config(1))

                self.assertEqual(await self._known_buttons(), [1])

    async def test_reply_for_another_file_is_not_the_reply_to_the_write(self) -> None:
        """Requests sent in the same millisecond share a transaction id."""
        await self.handler.parse_config_data(_config(1, 2), None)
        requests = []

        async def answer(request: bytes) -> None:
            requests.append(request)
            transaction_id = request.partition(b"Transac-Id: ")[2].partition(b"\r\n")[0]
            await self._receive(
                b'{"groups": []}', transaction_id.decode(), path="/groups/file"
            )

        self.client.send_bytes = answer
        await self.client.post_config_file_document(_config(1))
        self.assertEqual(await self._known_buttons(), [1, 2])

        await self._answer(requests[0])
        self.assertEqual(await self._known_buttons(), [1])
        self.assertEqual(self.handler._config_writes, {})

    async def test_file_read_before_the_reply_is_older_than_the_write(self) -> None:
        """A read answered before the write does not bring a button back."""
        await self.handler.parse_config_data(_config(1, 2), None)

        async def answer(request: bytes) -> None:
            await self._receive(json.dumps(_config(1, 2)).encode())
            await self._answer(request)

        self.client.send_bytes = answer
        await self.client.post_config_file_document(_config(1))

        self.assertEqual(await self._known_buttons(), [1])

    async def test_file_read_after_the_reply_is_newer_than_the_write(self) -> None:
        """Both messages can be handled before the caller of the write resumes."""
        await self.handler.parse_config_data(_config(1), None)

        async def answer(request: bytes) -> None:
            await self._answer(request)
            await self._receive(json.dumps(_config(1, 2)).encode())

        self.client.send_bytes = answer
        await self.client.post_config_file_document(_config(1))

        self.assertEqual(await self._known_buttons(), [1, 2])

    async def test_incomplete_entry_does_not_stop_the_others(self) -> None:
        """A product is only recognised, and its details kept, when both ids are there."""
        complete = _config(2)["endpoints"][0]
        for entry, known_buttons in (
            ({key: complete[key] for key in complete if key != "name"}, [3, 2]),
            ({key: complete[key] for key in complete if key != "last_usage"}, [3, 2]),
            ({key: complete[key] for key in complete if key != "id_device"}, [3]),
            ({key: complete[key] for key in complete if key != "id_endpoint"}, [3]),
            (None, [3]),
        ):
            with self.subTest(entry=entry):
                await self.handler.parse_config_data(_config(1, 2), None)
                document = _config(1)
                document["endpoints"][0]["name"] = "CG_DD_COMMON_BUTTON3"
                document["endpoints"].insert(0, entry)

                with self.assertLogs(handler_module.LOGGER, "WARNING") as logs:
                    await self.client.post_config_file_document(document)

                self.assertEqual(await self._known_buttons(), known_buttons)
                self.assertEqual([log.levelname for log in logs.records], ["WARNING"])
                self.assertNotIn(complete["name"], logs.output[0])

    async def test_entry_with_an_empty_usage_is_complete(self) -> None:
        """Gateways return products whose usage is an empty string."""
        document = _config(1)
        document["endpoints"][0]["last_usage"] = ""

        await self.client.post_config_file_document(document)

        self.assertEqual(
            handler_module.device_type, {f"{BUTTONS[1]}_{DEVICE_ID}": "unknown"}
        )

    async def test_file_without_a_product_list_is_ignored(self) -> None:
        """An unusable list neither fails nor changes what is known."""
        await self.handler.parse_config_data(_config(1, 2), None)

        with self.assertNoLogs(handler_module.LOGGER, "ERROR"):
            await self._receive(b'{"endpoints": null}')

        self.assertEqual(await self._known_buttons(), [1, 2])
