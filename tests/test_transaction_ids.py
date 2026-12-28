"""Tests for the ids which match each gateway reply with its request."""

import asyncio
import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from custom_components.deltadore_tydom.tydom.tydom_client import TydomClient

NOW = 1_700_000_000_000


class TransactionIdTests(IsolatedAsyncioTestCase):
    """Send several requests during the same millisecond."""

    def setUp(self) -> None:
        """Connect a client to a gateway that answers later."""
        self.client = TydomClient(None, "gateway", "mac", "password", host="host")
        self.sent: list[tuple[str, str]] = []
        self.client.send_bytes = self._record
        patcher = patch("time.time_ns", return_value=NOW * 1_000_000)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def _record(self, request: bytes) -> None:
        """Keep the path and the id of a request."""
        head = request.decode()
        transaction_id = head.partition("Transac-Id: ")[2].partition("\r\n")[0]
        self.sent.append((head.split()[1], transaction_id))

    async def _answer(self, path: str, transaction_id: str) -> None:
        """Answer one request with a document that names its path."""
        body = json.dumps({"path": path}).encode()
        await self.client._message_handler.route_response(
            f"HTTP/1.1 200 OK\r\nUri-Origin: {path}\r\n"
            f"Content-Type: application/json\r\nTransac-Id: {transaction_id}\r\n"
            f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )

    async def test_each_reply_reaches_its_own_request(self) -> None:
        """Two waiting requests and an untracked one do not mix their replies."""
        await self.client.send_message("GET", "/info")
        reads = asyncio.gather(
            self.client.get_reply_to_request("GET", "/configs/file", timeout=1),
            self.client.get_reply_to_request("GET", "/groups/file", timeout=1),
        )
        await asyncio.sleep(0)
        await self.client.send_message("GET", "/moments/file")

        for path, transaction_id in self.sent:
            await self._answer(path, transaction_id)
        self.assertEqual(
            await reads, [[{"path": "/configs/file"}], [{"path": "/groups/file"}]]
        )
        self.assertEqual(
            self.sent,
            [
                ("/info", str(NOW)),
                ("/configs/file", str(NOW + 1)),
                ("/groups/file", str(NOW + 2)),
                ("/moments/file", str(NOW + 3)),
            ],
        )
