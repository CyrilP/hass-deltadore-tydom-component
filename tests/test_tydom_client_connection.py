"""Tests for serialised Tydom websocket connection ownership."""

import asyncio
from contextlib import asynccontextmanager
import importlib.util
from pathlib import Path
import sys
import types
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, call, patch

_MISSING = object()
_original_modules: dict[str, object] = {}


def _module(name: str, **attributes) -> types.ModuleType:
    """Install a minimal module required to load the client in isolation."""
    _original_modules.setdefault(name, sys.modules.get(name, _MISSING))
    module = types.ModuleType(name)
    for attribute, value in attributes.items():
        setattr(module, attribute, value)
    sys.modules[name] = module
    return module


class _ClientConnectionError(Exception):
    """Stand-in for aiohttp.ClientConnectionError."""


class _WebSocketResponse:
    """Stand-in used only to evaluate runtime annotations."""


class _AlarmCommandError(Exception):
    """Stand-in retaining the command result inspected by the tests."""

    def __init__(self, command: str, result: str) -> None:
        """Store the simulated command result."""
        self.command = command
        self.result = result


for package_name in (
    "custom_components",
    "custom_components.deltadore_tydom",
    "custom_components.deltadore_tydom.tydom",
):
    package = _module(package_name)
    package.__path__ = []

aiohttp = _module(
    "aiohttp",
    ClientError=Exception,
    ClientConnectionError=_ClientConnectionError,
    ClientSession=object,
    ClientWebSocketResponse=_WebSocketResponse,
    WSMsgType=MagicMock(),
)
_module("async_timeout", timeout=MagicMock())
_module("homeassistant")
_module("homeassistant.helpers")
_module("homeassistant.helpers.aiohttp_client", async_create_clientsession=MagicMock())
_module("requests")
_module("requests.auth", HTTPDigestAuth=MagicMock())
_module("urllib3", encode_multipart_formdata=MagicMock())

logger = MagicMock()
structured_logger = MagicMock()
_module(
    "custom_components.deltadore_tydom.const",
    LOGGER=logger,
    STRUCTURED_LOGGER=structured_logger,
    validate_value_with_metadata=MagicMock(),
    TIMEOUT_NORMAL_REQUEST=30.0,
    TIMEOUT_LONG_REQUEST=60.0,
    TIMEOUT_WEBSOCKET_CONNECT=30.0,
    TIMEOUT_WEBSOCKET_RECEIVE=20.0,
    TIMEOUT_PING=40.0,
)
_module(
    "custom_components.deltadore_tydom.tydom.const",
    DELTADORE_API_SITES="",
    DELTADORE_AUTH_CLIENTID="",
    DELTADORE_AUTH_GRANT_TYPE="",
    DELTADORE_AUTH_SCOPE="",
    DELTADORE_AUTH_URL="",
    MEDIATION_URL="mediation.tydom.com",
)
_module(
    "custom_components.deltadore_tydom.tydom.MessageHandler",
    MessageHandler=MagicMock(),
)
_module(
    "custom_components.deltadore_tydom.tydom.tydom_devices",
    TydomAlarmCommandError=_AlarmCommandError,
)

home_climate_name = "custom_components.deltadore_tydom.home_climate"
home_climate_path = (
    Path(__file__).parents[1]
    / "custom_components"
    / "deltadore_tydom"
    / "home_climate.py"
)
home_climate_spec = importlib.util.spec_from_file_location(
    home_climate_name, home_climate_path
)
assert home_climate_spec is not None and home_climate_spec.loader is not None
home_climate_module = importlib.util.module_from_spec(home_climate_spec)
_original_modules.setdefault(
    home_climate_name, sys.modules.get(home_climate_name, _MISSING)
)
sys.modules[home_climate_name] = home_climate_module
home_climate_spec.loader.exec_module(home_climate_module)

module_name = "custom_components.deltadore_tydom.tydom.tydom_client"
client_path = (
    Path(__file__).parents[1]
    / "custom_components"
    / "deltadore_tydom"
    / "tydom"
    / "tydom_client.py"
)
spec = importlib.util.spec_from_file_location(module_name, client_path)
assert spec is not None and spec.loader is not None
client_module = importlib.util.module_from_spec(spec)
_original_modules.setdefault(module_name, sys.modules.get(module_name, _MISSING))
sys.modules[module_name] = client_module
spec.loader.exec_module(client_module)
TydomClient = client_module.TydomClient
TydomClientApiClientCommunicationError = (
    client_module.TydomClientApiClientCommunicationError
)
TydomAlarmCommandError = client_module.TydomAlarmCommandError
sanitize_log_message = client_module.sanitize_log_message

for name, original in _original_modules.items():
    if original is _MISSING:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = original


def _websocket() -> MagicMock:
    """Return a minimal open websocket mock."""
    connection = MagicMock()
    connection.closed = False

    async def close() -> None:
        connection.closed = True

    connection.close = AsyncMock(side_effect=close)
    connection.send_bytes = AsyncMock()
    return connection


@asynccontextmanager
async def _no_timeout(_duration):
    """Provide a real async timeout context for isolated pairing tests."""
    yield


def _response(status: int, payload: dict) -> MagicMock:
    """Create a Delta Dore API response."""
    return MagicMock(
        status=status,
        text=AsyncMock(return_value=""),
        json=AsyncMock(return_value=payload),
    )


class TestCloudCredentials(IsolatedAsyncioTestCase):
    """Keep rejected credentials distinct from communication failures."""

    async def _lookup(self, signin, sites=None):
        """Look up the gateway password through a simulated account."""
        session = MagicMock()
        session.request = AsyncMock(
            side_effect=[_response(200, {"token_endpoint": "signin"}), sites]
        )
        session.post = AsyncMock(side_effect=[signin])
        with (
            patch.object(client_module.async_timeout, "timeout", _no_timeout),
            patch.object(
                client_module, "encode_multipart_formdata", return_value=(b"", "")
            ),
            patch.object(client_module.aiohttp, "ClientError", _ClientConnectionError),
            patch.object(client_module.traceback, "print_exception"),
        ):
            return await TydomClient.async_get_credentials(
                session, "user@example.com", "secret", "001A25000000"
            )

    async def test_matching_gateway_returns_its_password(self) -> None:
        """A successful lookup returns the gateway password."""
        gateway = {"mac": "001A25000000", "password": "gateway-secret"}
        password = await self._lookup(
            _response(200, {"access_token": "token"}),
            _response(200, {"sites": [{"gateway": gateway}]}),
        )
        self.assertEqual(password, "gateway-secret")

    async def test_unknown_gateway_is_an_authentication_error(self) -> None:
        """An account without the gateway keeps the typed exception."""
        with self.assertRaises(client_module.TydomClientApiClientAuthenticationError):
            await self._lookup(
                _response(200, {"access_token": "token"}),
                _response(200, {"sites": []}),
            )

    async def test_rejected_account_is_an_authentication_error(self) -> None:
        """A refused sign-in has no access token."""
        for status in (400, 401):
            with (
                self.subTest(status=status),
                self.assertRaises(
                    client_module.TydomClientApiClientAuthenticationError
                ),
            ):
                await self._lookup(_response(status, {"error": "access_denied"}))

    async def test_other_failures_are_not_authentication_errors(self) -> None:
        """Network and server failures must not blame the credentials."""
        for failure, expected in (
            (TimeoutError(), client_module.TydomClientApiClientCommunicationError),
            (
                _ClientConnectionError(),
                client_module.TydomClientApiClientCommunicationError,
            ),
            (_response(500, {}), client_module.TydomClientApiClientError),
        ):
            with self.subTest(failure=type(failure).__name__):
                with self.assertRaises(expected) as raised:
                    await self._lookup(failure)
                self.assertNotIsInstance(
                    raised.exception,
                    client_module.TydomClientApiClientAuthenticationError,
                )


class TestLocalPasswordPairing(IsolatedAsyncioTestCase):
    """Exercise the parser used by explicit physical-button pairing."""

    def test_extracts_password_from_chunked_gateway_response(self) -> None:
        """The local-password response may use TYDOM HTTP chunk framing."""
        payload = b'{"current":"local-secret"}'
        frame = (
            b"HTTP/1.1 200 OK\r\n"
            b"Uri-Origin: /configs/gateway/password\r\n"
            b"Content-Type: application/json\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
            + f"{len(payload):X}\r\n".encode()
            + payload
            + b"\r\n0\r\n\r\n"
        )

        assert TydomClient._extract_local_gateway_password(frame) == "local-secret"

    def test_ignores_unrelated_gateway_event(self) -> None:
        """Unsolicited state events must not be mistaken for credentials."""
        frame = (
            b"PUT /devices/data HTTP/1.1\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: 26\r\n\r\n"
            b'{"current":"not-a-password"}'
        )

        assert TydomClient._extract_local_gateway_password(frame) is None

    def test_rejects_incomplete_chunked_response(self) -> None:
        """A fragmented response is retained for a later websocket message."""
        frame = (
            b"HTTP/1.1 200 OK\r\n"
            b"Uri-Origin: /configs/gateway/password\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
            b'1A\r\n{"current":"local-secret"}'
        )

        assert TydomClient._extract_local_gateway_password(frame) is None

    async def test_reads_password_only_from_button_gated_socket(self) -> None:
        """Pairing opens one unauthenticated socket and closes it afterwards."""
        payload = b'{"current":"local-secret"}'
        frame = (
            b"HTTP/1.1 200 OK\r\n"
            b"Uri-Origin: /configs/gateway/password\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: " + str(len(payload)).encode() + b"\r\n\r\n" + payload
        )
        connection = _websocket()
        connection.receive = AsyncMock(
            return_value=MagicMock(type=client_module.WSMsgType.BINARY, data=frame)
        )
        session = MagicMock()
        session.ws_connect = AsyncMock(return_value=connection)

        with (
            patch.object(
                client_module,
                "async_create_clientsession",
                return_value=session,
            ),
            patch.object(client_module.async_timeout, "timeout", _no_timeout),
        ):
            password = await TydomClient.async_read_local_gateway_password(
                None, "local", "001122334455"
            )

        assert password == "local-secret"
        assert "Authorization" not in session.ws_connect.await_args.kwargs["headers"]
        connection.send_bytes.assert_awaited_once_with(
            b"GET /configs/gateway/password HTTP/1.1\r\n"
            b"Content-Length: 0\r\n"
            b"Content-Type: application/json; charset=UTF-8\r\n"
            b"Transac-Id: 0\r\n\r\n"
        )
        connection.close.assert_awaited_once()


class TestHistoricCdataRequest(IsolatedAsyncioTestCase):
    """Exercise request framing for streamed historical data."""

    async def test_successful_request_send_is_logged_without_query_secrets(
        self,
    ) -> None:
        """The send is visible in debug logs while sensitive query values stay redacted."""
        client = TydomClient(None, "test", "001122334455", "password", host="local")
        request_event: asyncio.Event | None = None

        def prepare_request(*_args, **kwargs):
            nonlocal request_event
            request_event = kwargs["reply_event"]
            return "123456", b"request"

        async def send_request(_request: bytes) -> None:
            assert request_event is not None
            request_event.set()

        client._message_handler.prepare_request = MagicMock(side_effect=prepare_request)
        client._message_handler.get_reply_error.return_value = None
        client._message_handler.get_reply.return_value = {
            "done": True,
            "events": [],
        }
        client.send_bytes = AsyncMock(side_effect=send_request)
        logger.reset_mock()
        url = "/configs/gateway/password?password=do-not-log"

        with patch.object(client_module.async_timeout, "timeout", _no_timeout):
            result = await client.get_reply_to_request("GET", url, timeout=1.0)

        self.assertEqual(result, [])
        logger.debug.assert_any_call(
            "Sent request to Tydom (%s %s, transaction_id: %s)",
            "GET",
            sanitize_log_message(url),
            "123456",
        )
        self.assertNotIn("do-not-log", repr(logger.mock_calls))


class TestTrackedRequestFraming(IsolatedAsyncioTestCase):
    """Apply the same relay prefix as other TYDOM WebSocket requests."""

    async def test_untracked_requests_use_exactly_one_cloud_prefix(self) -> None:
        """Cloud requests have one relay prefix; local requests have none."""
        from test_protocol_responses import MessageHandler

        for host, prefix in (("local", b""), ("mediation.tydom.com", b"\x02")):
            with self.subTest(host=host):
                client = TydomClient(
                    None, "test", "001122334455", "password", host=host
                )
                client._message_handler = MessageHandler(client, prefix)
                client.send_bytes = AsyncMock()
                await client.send_request("GET", "/configs/file")
                frame = client.send_bytes.await_args.args[0]
                self.assertTrue(
                    frame.startswith(prefix + b"GET /configs/file HTTP/1.1\r\n")
                )
                self.assertEqual(frame.count(b"\x02"), len(prefix))

    async def test_history_requests_use_exactly_one_cloud_prefix(self) -> None:
        """The actual OPEN_ISSUES request includes the mediation envelope."""
        from test_protocol_responses import MessageHandler

        for host, prefix in (("local", b""), ("mediation.tydom.com", b"\x02")):
            with self.subTest(host=host):
                client = TydomClient(
                    None, "test", "001122334455", "password", host=host
                )
                handler = MessageHandler(client, prefix)
                client._message_handler = handler
                handler.get_reply = MagicMock(return_value={"done": True, "events": []})
                handler.get_reply_error = MagicMock(return_value=None)

                async def respond(_frame):
                    for event in handler._end_reply_events.values():
                        event.set()

                client.send_bytes = AsyncMock(side_effect=respond)
                with patch.object(client_module.async_timeout, "timeout", _no_timeout):
                    self.assertEqual(
                        await client.get_historic_cdata("20", "10", "OPEN_ISSUES"), []
                    )
                frame = client.send_bytes.await_args.args[0]
                self.assertTrue(
                    frame.startswith(
                        prefix
                        + b"GET /devices/20/endpoints/10/cdata?name=histo&type=OPEN_ISSUES"
                    )
                )
                self.assertEqual(frame.count(b"\x02"), len(prefix))


class TestManagedConnection(IsolatedAsyncioTestCase):
    """Exercise connection candidate cleanup and reconnect serialisation."""

    def _client(self) -> TydomClient:
        return TydomClient(None, "test", "001122334455", "password", host="local")

    async def test_watchdog_recovers_a_stalled_reader_in_both_modes(self) -> None:
        """Six missed pings recover even if the socket reader never returns."""
        for host in ("local", "mediation.tydom.com"):
            with self.subTest(host=host):
                client = TydomClient(
                    None, "test", "001122334455", "password", host=host
                )
                original, replacement = _websocket(), _websocket()
                receive_started, closed = asyncio.Event(), asyncio.Event()

                async def receive():
                    receive_started.set()
                    await closed.wait()
                    return MagicMock(type=client_module.WSMsgType.CLOSED, data=b"")

                async def close():
                    original.closed = True
                    closed.set()

                async def connect():
                    client.pending_pings = 0
                    return replacement

                original.receive = AsyncMock(side_effect=receive)
                original.close = AsyncMock(side_effect=close)
                client._connection = original
                client._connection_ready = True
                client.send_message = AsyncMock()
                client.async_connect = AsyncMock(side_effect=connect)
                client._initialise_connection = AsyncMock()
                client._wait_or_shutdown = AsyncMock(return_value=False)
                reader = asyncio.create_task(client.consume_messages())
                await receive_started.wait()

                for _ in range(6):
                    await client.ping()
                self.assertFalse(reader.done())
                await client.async_check_connection_health()
                await asyncio.wait_for(reader, timeout=1)

                original.close.assert_awaited_once()
                client.async_connect.assert_awaited_once()
                self.assertIs(client._connection, replacement)
                self.assertTrue(client._connection_ready)
                replacement.receive = AsyncMock(
                    return_value=MagicMock(
                        type=client_module.WSMsgType.BINARY, data=b"reply"
                    )
                )
                client._message_handler.route_response = AsyncMock(return_value=[])
                self.assertEqual(await client.consume_messages(), [])
                client._message_handler.route_response.assert_awaited_once_with(
                    b"reply"
                )

    async def test_watchdog_keeps_healthy_and_idle_connections(self) -> None:
        """Regular acknowledgements and a quiet connection must not reconnect."""
        for host in ("local", "mediation.tydom.com"):
            with self.subTest(host=host):
                client = TydomClient(
                    None, "test", "001122334455", "password", host=host
                )
                connection = _websocket()
                client._connection = connection
                client._connection_ready = True
                client._reconnect_with_backoff = AsyncMock()
                for pending in range(6):
                    client.pending_pings = pending
                    await client.async_check_connection_health()
                client._reconnect_with_backoff.assert_not_awaited()
                self.assertIs(client._connection, connection)
                self.assertTrue(client._connection_ready)

    async def test_acknowledged_pings_do_not_trigger_watchdog(self) -> None:
        """Healthy local and cloud gateways keep their original connection."""
        for host in ("local", "mediation.tydom.com"):
            with self.subTest(host=host):
                client = TydomClient(
                    None, "test", "001122334455", "password", host=host
                )
                client._connection = _websocket()
                client._connection_ready = True
                client.send_message = AsyncMock()
                client._reconnect_with_backoff = AsyncMock()
                for _ in range(20):
                    await client.ping()
                    client.receive_pong()
                    await client.async_check_connection_health()
                self.assertEqual(client.pending_pings, 0)
                client._reconnect_with_backoff.assert_not_awaited()

    async def test_shutdown_interrupts_watchdog_reconnect_backoff(self) -> None:
        """An unload must stop a pending reconnect without creating a socket."""
        client = self._client()
        connection = _websocket()
        client._connection = connection
        client._connection_ready = True
        client.pending_pings = 6
        client._reconnect_delay = 300
        client.async_connect = AsyncMock()
        monitoring = asyncio.create_task(client.async_check_connection_health())
        while not connection.close.await_count:
            await asyncio.sleep(0)
        await asyncio.wait_for(client.async_disconnect(), timeout=1)
        await asyncio.wait_for(monitoring, timeout=1)
        client.async_connect.assert_not_awaited()
        self.assertIsNone(client._connection)

    async def test_watchdog_serialises_concurrent_reconnects(self) -> None:
        """Multiple observers must share a single replacement socket."""
        client = self._client()
        original, replacement = _websocket(), _websocket()
        started, finish = asyncio.Event(), asyncio.Event()
        client._connection = original
        client._connection_ready = True
        client.pending_pings = 6
        client._wait_or_shutdown = AsyncMock(return_value=False)

        async def connect():
            started.set()
            await finish.wait()
            client.pending_pings = 0
            return replacement

        client.async_connect = AsyncMock(side_effect=connect)
        client._initialise_connection = AsyncMock()
        first = asyncio.create_task(client.async_check_connection_health())
        await started.wait()
        second = asyncio.create_task(client.async_check_connection_health())
        await asyncio.sleep(0)
        finish.set()
        await asyncio.gather(first, second)

        original.close.assert_awaited_once()
        client.async_connect.assert_awaited_once()
        self.assertIs(client._connection, replacement)
        self.assertTrue(client._connection_ready)

    async def test_watchdog_retries_a_failed_reconnect_without_reader(self) -> None:
        """A missing socket is retried even when no reader can initiate recovery."""
        client = self._client()
        client._reconnect_with_backoff = AsyncMock(side_effect=[False, True])
        await client.async_check_connection_health()
        await client.async_check_connection_health()
        self.assertEqual(client._reconnect_with_backoff.await_count, 2)

    async def test_watchdog_stops_on_shutdown(self) -> None:
        """Shutdown interrupts monitoring and cannot initiate reconnects."""
        client = self._client()
        client._reconnect_with_backoff = AsyncMock()
        client.begin_shutdown()
        await client.async_check_connection_health()
        await client.async_watch_connection()
        client._reconnect_with_backoff.assert_not_awaited()

    async def test_watchdog_periodically_checks_connection(self) -> None:
        """The independent monitor checks after each interruptible interval."""
        client = self._client()
        client._wait_or_shutdown = AsyncMock(side_effect=[False, True])
        client.async_check_connection_health = AsyncMock()
        await client.async_watch_connection()
        client.async_check_connection_health.assert_awaited_once()
        self.assertEqual(client._wait_or_shutdown.await_args_list, [call(30), call(30)])

    async def test_watchdog_survives_an_unexpected_failure(self) -> None:
        """One unexpected check error must not terminate future monitoring."""
        client = self._client()
        client._wait_or_shutdown = AsyncMock(side_effect=[False, False, True])
        client.async_check_connection_health = AsyncMock(
            side_effect=[RuntimeError("failure"), None]
        )
        await client.async_watch_connection()
        self.assertEqual(client.async_check_connection_health.await_count, 2)

    async def test_watchdog_reconnects_a_closed_socket(self) -> None:
        """A closed socket does not need six outstanding application pings."""
        client = self._client()
        connection = _websocket()
        connection.closed = True
        client._connection = connection
        client._connection_ready = True
        client._reconnect_with_backoff = AsyncMock(return_value=True)
        await client.async_check_connection_health()
        client._reconnect_with_backoff.assert_awaited_once()
        self.assertFalse(client._connection_ready)

    async def test_local_websocket_uses_application_ping_watchdog(self) -> None:
        """Disable client heartbeat only for the app-ping-monitored local socket."""
        for host, expected_heartbeat in (
            ("local", None),
            ("mediation.tydom.com", 2.0),
        ):
            with self.subTest(host=host):
                client = TydomClient(
                    None,
                    "test",
                    "001122334455",
                    "password",
                    host=host,
                )
                ssl_context = MagicMock()
                ssl_context.options = 0
                response = MagicMock()
                response.headers = {
                    "WWW-Authenticate": 'Digest realm="Tydom", nonce="abc123"'
                }
                response.text = AsyncMock(return_value="")
                connection = _websocket()
                session = MagicMock()
                session.request = AsyncMock(return_value=response)
                session.ws_connect = AsyncMock(return_value=connection)
                client.build_digest_headers = MagicMock(return_value="Digest auth")

                with (
                    patch.object(
                        client_module,
                        "async_create_clientsession",
                        return_value=session,
                    ),
                    patch.object(
                        client_module.ssl,
                        "create_default_context",
                        return_value=ssl_context,
                    ),
                ):
                    await client.async_connect()

                self.assertEqual(
                    session.ws_connect.await_args.kwargs["heartbeat"],
                    expected_heartbeat,
                )
                self.assertTrue(session.ws_connect.await_args.kwargs["autoping"])

    async def test_local_idle_websocket_receive_timeout_is_not_logged_as_an_error(
        self,
    ) -> None:
        """A quiet local websocket uses /ping for liveness checks."""
        client = self._client()
        connection = _websocket()
        connection.receive = AsyncMock(side_effect=asyncio.TimeoutError)
        client._connection = connection
        client._connection_ready = True
        logger.reset_mock()

        self.assertIsNone(await client.consume_messages())

        logger.exception.assert_not_called()
        self.assertIs(client._connection, connection)
        self.assertTrue(client._connection_ready)

    async def test_remote_websocket_receive_timeout_is_still_reported(self) -> None:
        """Keep reporting a remote timeout, whose heartbeat remains enabled."""
        client = TydomClient(
            None,
            "test",
            "001122334455",
            "password",
            host="mediation.tydom.com",
        )
        connection = _websocket()
        connection.receive = AsyncMock(side_effect=asyncio.TimeoutError)
        client._connection = connection
        client._connection_ready = True
        logger.reset_mock()

        self.assertIsNone(await client.consume_messages())

        logger.exception.assert_called_once_with("Unable to handle message")
        self.assertIs(client._connection, connection)
        self.assertTrue(client._connection_ready)

    async def test_legacy_alarm_disarm_uses_global_alarm_command(self) -> None:
        """A zone-capable legacy alarm must not drop a global disarm."""
        client = self._client()
        client._put_alarm_cdata = AsyncMock()

        await client.put_alarm_cdata(
            "20",
            "10",
            "123456",
            "OFF",
            None,
            legacy_zones=True,
        )

        client._put_alarm_cdata.assert_awaited_once_with(
            "20",
            "10",
            "123456",
            "OFF",
            None,
            True,
        )

    def test_unvalidated_local_gateway_password_change_is_not_exposed(self) -> None:
        """Keep the refused, unverified password-write API unavailable."""
        self.assertFalse(hasattr(TydomClient, "async_set_local_gateway_password"))

    async def test_delete_device_uses_parent_device_route(self) -> None:
        """Permanent removal deletes the complete product rather than one endpoint."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(return_value=[])

        await client.delete_device("device/1")

        client.get_reply_to_request.assert_awaited_once_with(
            "DELETE", "/devices/device%2F1"
        )

    async def test_delete_group_uses_group_route(self) -> None:
        """Related-endpoints groups use their dedicated group resource."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(return_value=[])

        await client.delete_group("group/1")

        client.get_reply_to_request.assert_awaited_once_with(
            "DELETE", "/groups/group%2F1"
        )

    async def test_file_document_requests_preserve_the_complete_json(self) -> None:
        """Dedicated-group removal reads and writes complete gateway files."""
        client = self._client()
        config = {"endpoints": [], "groups": []}
        groups = {"groups": []}
        client.get_reply_to_request = AsyncMock(
            side_effect=[[config], [groups], [], []]
        )

        self.assertEqual(await client.get_config_file_document(), config)
        self.assertEqual(await client.get_groups_file_document(), groups)
        await client.post_config_file_document(config)
        await client.post_groups_file_document(groups)

        self.assertEqual(
            client.get_reply_to_request.await_args_list,
            [
                call("GET", "/configs/file"),
                call("GET", "/groups/file"),
                call("POST", "/configs/file", body=config),
                call("POST", "/groups/file", body=groups),
            ],
        )

    async def test_delete_endpoint_keeps_the_channel_specific_route(self) -> None:
        """Endpoint removal remains distinct from complete product removal."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(return_value=[])

        await client.delete_endpoint("device/1", "endpoint 2")

        client.get_reply_to_request.assert_awaited_once_with(
            "DELETE", "/devices/device%2F1/endpoints/endpoint%202"
        )

    async def test_legacy_alarm_zone_commands_are_still_split(self) -> None:
        """Legacy arm commands must continue to address each configured part."""
        client = self._client()
        client._put_alarm_cdata = AsyncMock()

        await client.put_alarm_cdata(
            "20",
            "10",
            "123456",
            "ON",
            "1,3",
            legacy_zones=True,
        )

        self.assertEqual(
            client._put_alarm_cdata.await_args_list,
            [
                call("20", "10", "123456", "ON", "1", True),
                call("20", "10", "123456", "ON", "3", True),
            ],
        )

    async def test_alarm_command_waits_for_acknowledged_result(self) -> None:
        """Alarm commands must correlate their Transac-Id 0 cdata result."""
        client = self._client()
        waiter = asyncio.get_running_loop().create_future()
        waiter.set_result(
            {"name": "alarmCmd", "values": {"result": "ACK", "authent": "USER"}}
        )
        client._message_handler.create_alarm_command_waiter.return_value = waiter
        client.send_bytes = AsyncMock()

        confirmed = await client._put_alarm_cdata("20", "10", "123456", "ON")

        self.assertTrue(confirmed)

        request = client.send_bytes.await_args.args[0].decode("ascii")
        self.assertIn("PUT /devices/20/endpoints/10/cdata?name=alarmCmd", request)
        self.assertIn("Transac-Id: 0", request)
        self.assertIn('{"value": "ON", "pwd": "123456"}', request)

    async def test_silent_alarm_command_reports_unconfirmed_result(self) -> None:
        """A gateway without a command outcome must not look like an ACK."""
        client = self._client()
        waiter = asyncio.get_running_loop().create_future()
        waiter.set_exception(TimeoutError())
        client._message_handler.create_alarm_command_waiter.return_value = waiter
        client.send_bytes = AsyncMock()

        confirmed = await client._put_alarm_cdata("20", "10", "123456", "ON")

        self.assertFalse(confirmed)

    async def test_denied_zone_alarm_command_raises(self) -> None:
        """A gateway DENIED result must reach the Home Assistant action."""
        client = self._client()
        waiter = asyncio.get_running_loop().create_future()
        waiter.set_result(
            {"name": "zoneCmd", "values": {"result": "DENIED", "authent": "USER"}}
        )
        client._message_handler.create_alarm_command_waiter.return_value = waiter
        client.send_bytes = AsyncMock()

        with self.assertRaises(TydomAlarmCommandError) as context:
            await client._put_alarm_cdata("20", "10", "123456", "ON", "1,3")

        self.assertEqual(context.exception.command, "zoneCmd")
        self.assertEqual(context.exception.result, "DENIED")
        request = client.send_bytes.await_args.args[0].decode("ascii")
        self.assertIn("PUT /devices/20/endpoints/10/cdata?name=zoneCmd", request)
        self.assertIn("Transac-Id: 0", request)
        self.assertIn('"zones": [1, 3]', request)

    async def test_alarm_inventory_uses_supported_label_command(self) -> None:
        """Inventory must not depend on optional unsupported productInfo data."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(
            return_value=[{"name": "label", "values": {"products": [], "zones": []}}]
        )

        result = await client.get_alarm_products_cdata("20", "10")

        self.assertIsNone(result["productInfo"])
        self.assertEqual(result["label"]["name"], "label")
        self.assertEqual(
            client.get_reply_to_request.await_args_list,
            [
                call(
                    "GET",
                    "/devices/20/endpoints/10/cdata?name=label",
                    headers={
                        "Content-Length": "0",
                        "Content-Type": "application/json; charset=UTF-8",
                    },
                ),
            ],
        )

    async def test_product_discovery_tolerates_a_gateway_scan_timeout(self) -> None:
        """Discovery must not fail when a gateway keeps its radio scan open."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(
            side_effect=TydomClientApiClientCommunicationError(
                "Timeout waiting for reply to POST /devices/install"
            )
        )

        await client.post_device_discovery(
            {"protocol": "X3D", "type": "x3d_rm", "profile": "light"}
        )

        client.get_reply_to_request.assert_awaited_once_with(
            "POST",
            "/devices/install",
            body={"protocol": "X3D", "type": "x3d_rm", "profile": "light"},
            timeout=1,
            log_timeout=False,
        )

    async def test_product_discovery_falls_back_when_install_is_not_supported(
        self,
    ) -> None:
        """A gateway uses the compatibility action only after install returns 404."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(
            side_effect=TydomClientApiClientCommunicationError(
                "Request POST /devices/install failed: HTTP 404"
            )
        )
        client.send_request = AsyncMock(return_value="compatibility-request")
        payload = {"protocol": "X3D", "type": "direct", "profile": "meter"}

        await client.post_device_discovery(payload)

        client.send_request.assert_awaited_once_with("POST", "/devices", body=payload)
        self.assertEqual(client._device_discovery_endpoint, "/devices")

    async def test_product_discovery_remembers_the_compatibility_action(self) -> None:
        """Once unsupported, do not probe the official route again this session."""
        client = self._client()
        client._device_discovery_endpoint = "/devices"
        client.get_reply_to_request = AsyncMock()
        client.send_request = AsyncMock(return_value="compatibility-request")
        payload = {"protocol": "X3D", "type": "direct", "profile": "meter"}

        await client.post_device_discovery(payload)

        client.get_reply_to_request.assert_not_awaited()
        client.send_request.assert_awaited_once_with("POST", "/devices", body=payload)

    async def test_incoming_websocket_frames_are_logged_at_debug(self) -> None:
        """Raw gateway frames stay available for debugging without INFO noise."""
        client = self._client()
        response = (
            b"HTTP/1.1 404 Not Found\r\n"
            b"Uri-Origin: /moments/file\r\n"
            b"Content-Type: text/html\r\n\r\n"
            b"<html>optional endpoint unavailable</html>"
        )
        connection = _websocket()
        connection.receive = AsyncMock(return_value=MagicMock(type=2, data=response))
        client._connection = connection
        client._connection_ready = True
        client._message_handler.route_response = AsyncMock(return_value=None)
        logger.reset_mock()

        await client.consume_messages()

        logger.debug.assert_any_call(
            "Incoming message - type : %s - message : %s", 2, response.decode()
        )
        logger.info.assert_not_called()
        client._message_handler.route_response.assert_awaited_once_with(response)

    async def test_missing_optional_endpoints_are_not_retried(self) -> None:
        """A legacy gateway's 404 capabilities are remembered per session."""
        client = self._client()
        client.send_message = AsyncMock()
        client.mark_optional_path_unsupported("/scenarios/file")
        client.mark_optional_path_unsupported("/moments/file")

        await client.get_scenarii()
        await client.get_moments()

        client.send_message.assert_not_awaited()

    async def test_rejected_tracked_request_raises_protocol_error(self) -> None:
        """A gateway rejection must not be returned as an empty success."""
        client = self._client()

        def prepare_request(_method, _url, _body, _headers, reply_event):
            reply_event.set()
            return "request-1", b"request"

        client._message_handler.prepare_request = MagicMock(side_effect=prepare_request)
        client._message_handler.get_reply_error = MagicMock(
            return_value="HTTP 403: The data is not writable"
        )
        client.send_bytes = AsyncMock()

        with self.assertRaisesRegex(TydomClientApiClientCommunicationError, "HTTP 403"):
            await client.get_reply_to_request(
                "GET", "/cdata?name=productConf&pwd=123456"
            )

    async def test_alarm_product_configuration_uses_encoded_pin(self) -> None:
        """The read command must follow the official query-string protocol."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(
            return_value=[{"name": "productConf", "values": {"id": 4}}]
        )

        result = await client.get_alarm_product_configuration_cdata(
            "20", "10", "12&34", 4
        )

        self.assertEqual(result["values"]["id"], 4)
        client.get_reply_to_request.assert_awaited_once_with(
            "GET",
            "/devices/20/endpoints/10/cdata?name=productConf&pwd=12%2634&id=4",
            headers={
                "Content-Length": "0",
                "Content-Type": "application/json; charset=UTF-8",
            },
        )
        self.assertNotIn("12&34", sanitize_log_message("?pwd=12&34"))

    async def test_alarm_product_zone_update_sends_only_requested_field(self) -> None:
        """A zone update must not overwrite unrelated product settings."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(return_value=[])

        await client.put_alarm_product_configuration_cdata(
            "20", "10", "123456", 4, zone=3
        )

        client.get_reply_to_request.assert_awaited_once_with(
            "PUT",
            "/devices/20/endpoints/10/cdata?name=productConf",
            body={
                "pwd": "123456",
                "id": 4,
                "common": {"zone": 3},
            },
        )

    async def test_alarm_product_activation_uses_dedicated_command(self) -> None:
        """Activation must use activeProductConf instead of productConf."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(return_value=[])

        await client.put_alarm_product_active_cdata("20", "10", "123456", 4, False)

        client.get_reply_to_request.assert_awaited_once_with(
            "PUT",
            "/devices/20/endpoints/10/cdata?name=activeProductConf",
            body={"pwd": "123456", "id": 4, "activeProduct": False},
        )

    async def test_alarm_maintenance_commands_await_gateway_reply(self) -> None:
        """Entering and leaving maintenance must use global alarmCmd writes."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(return_value=[])

        await client.put_alarm_mode_cdata("20", "10", "123456", "MAINTENANCE")
        await client.put_alarm_mode_cdata("20", "10", "123456", "OFF")

        self.assertEqual(
            client.get_reply_to_request.await_args_list,
            [
                call(
                    "PUT",
                    "/devices/20/endpoints/10/cdata?name=alarmCmd",
                    body={"pwd": "123456", "value": "MAINTENANCE"},
                ),
                call(
                    "PUT",
                    "/devices/20/endpoints/10/cdata?name=alarmCmd",
                    body={"pwd": "123456", "value": "OFF"},
                ),
            ],
        )

    async def test_alarm_acknowledgement_prefers_authenticated_cdata(self) -> None:
        """A configured code uses the asynchronous TYXAL command result."""
        client = self._client()
        waiter = asyncio.get_running_loop().create_future()
        waiter.set_result({"name": "ackEventCmd", "values": {"result": "ACK"}})
        client._message_handler.create_alarm_command_waiter.return_value = waiter
        client.send_bytes = AsyncMock()
        client.put_devices_data = AsyncMock()

        await client.put_ackevents_cdata("20", "10", "123456")

        request = client.send_bytes.await_args.args[0].decode("ascii")
        self.assertIn("PUT /devices/20/endpoints/10/cdata?name=ackEventCmd", request)
        self.assertIn("Transac-Id: 0", request)
        self.assertIn('{"pwd": "123456"}', request)
        client.put_devices_data.assert_not_awaited()

    async def test_alarm_acknowledgement_rejects_denied_result(self) -> None:
        """A negative asynchronous result must reach the service caller."""
        client = self._client()
        waiter = asyncio.get_running_loop().create_future()
        waiter.set_result({"name": "ackEventCmd", "values": {"result": "DENIED"}})
        client._message_handler.create_alarm_command_waiter.return_value = waiter
        client.send_bytes = AsyncMock()

        with self.assertRaises(TydomAlarmCommandError):
            await client.put_ackevents_cdata("20", "10", "123456")

    async def test_alarm_remote_configuration_lock_uses_official_command(self) -> None:
        """Remote TYXAL configuration must be explicitly locked and unlocked."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(return_value=[])

        await client.put_alarm_remote_control_cdata("20", "10", "123456", "lock")
        await client.put_alarm_remote_control_cdata("20", "10", "123456", "unlock")

        self.assertEqual(
            client.get_reply_to_request.await_args_list,
            [
                call(
                    "PUT",
                    "/devices/20/endpoints/10/cdata?name=remoteCtrl",
                    body={"pwd": "123456", "control": "lock"},
                ),
                call(
                    "PUT",
                    "/devices/20/endpoints/10/cdata?name=remoteCtrl",
                    body={"pwd": "123456", "control": "unlock"},
                ),
            ],
        )

    async def test_alarm_zone_rename_uses_custom_label_command(self) -> None:
        """Zone renaming must use the official zoneLabelConf payload."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(return_value=[])

        await client.put_alarm_zone_label_cdata("20", "10", "123456", 2, "Outbuildings")

        client.get_reply_to_request.assert_awaited_once_with(
            "PUT",
            "/devices/20/endpoints/10/cdata?name=zoneLabelConf",
            body={
                "pwd": "123456",
                "id": 2,
                "label": {"nameCustom": "Outbuildings"},
            },
        )

    async def test_alarm_zone_empty_name_clears_label(self) -> None:
        """An empty name must remain explicit in the app's reset payload."""
        client = self._client()
        client.get_reply_to_request = AsyncMock(return_value=[])

        await client.put_alarm_zone_label_cdata("20", "10", "123456", 4, "")

        client.get_reply_to_request.assert_awaited_once_with(
            "PUT",
            "/devices/20/endpoints/10/cdata?name=zoneLabelConf",
            body={"pwd": "123456", "id": 4, "label": {"nameCustom": ""}},
        )

    async def test_failed_initialisation_closes_candidate(self) -> None:
        """A socket that fails initialisation must never remain active."""
        client = self._client()
        candidate = _websocket()
        client.async_connect = AsyncMock(return_value=candidate)
        client._initialise_connection = AsyncMock(
            side_effect=RuntimeError("init failed")
        )

        with self.assertRaisesRegex(RuntimeError, "init failed"):
            await client.async_connect_and_initialise()

        candidate.close.assert_awaited_once()
        self.assertIsNone(client._connection)
        self.assertFalse(client._connection_ready)

    async def test_each_connection_requests_the_metadata(self) -> None:
        """A reply lost with the previous socket must be requested again."""
        client = self._client()
        client.send_message = AsyncMock()

        for _ in range(2):
            client.send_message.reset_mock()
            client._connection = _websocket()
            await client._initialise_connection(client._connection)
            requests = [
                request.kwargs.get("msg")
                for request in client.send_message.await_args_list
            ]
            for url in ("/devices/meta", "/devices/cmeta"):
                self.assertEqual(requests.count(url), 1)
            self.assertLess(
                requests.index("/devices/meta"), requests.index("/devices/data")
            )

    async def test_concurrent_initialisation_opens_one_socket(self) -> None:
        """Concurrent callers must share one initialised connection."""
        client = self._client()
        candidate = _websocket()
        initialisation_started = asyncio.Event()
        finish_initialisation = asyncio.Event()

        async def initialise(connection) -> None:
            self.assertIs(connection, candidate)
            initialisation_started.set()
            await finish_initialisation.wait()

        client.async_connect = AsyncMock(return_value=candidate)
        client._initialise_connection = AsyncMock(side_effect=initialise)

        first = asyncio.create_task(client.async_connect_and_initialise())
        await initialisation_started.wait()
        second = asyncio.create_task(client.async_connect_and_initialise())
        await asyncio.sleep(0)
        finish_initialisation.set()

        first_result, second_result = await asyncio.gather(first, second)

        self.assertIs(first_result, candidate)
        self.assertIs(second_result, candidate)
        client.async_connect.assert_awaited_once()
        self.assertTrue(client._connection_ready)

    async def test_cancelled_initialisation_closes_candidate(self) -> None:
        """Cancellation during initialisation must also close the candidate."""
        client = self._client()
        candidate = _websocket()
        initialisation_started = asyncio.Event()

        async def initialise(_connection) -> None:
            initialisation_started.set()
            await asyncio.Event().wait()

        client.async_connect = AsyncMock(return_value=candidate)
        client._initialise_connection = AsyncMock(side_effect=initialise)

        initialisation = asyncio.create_task(client.async_connect_and_initialise())
        await initialisation_started.wait()
        initialisation.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await initialisation

        candidate.close.assert_awaited_once()
        self.assertIsNone(client._connection)
        self.assertFalse(client._connection_ready)

    async def test_each_failed_reconnect_candidate_is_closed(self) -> None:
        """Every failed backoff attempt must clean up its candidate socket."""
        client = self._client()
        candidates = [_websocket(), _websocket()]
        client._max_reconnect_attempts = len(candidates)
        client._reconnect_delay = 0
        client._max_reconnect_delay = 0
        client.async_connect = AsyncMock(side_effect=candidates)
        client._initialise_connection = AsyncMock(
            side_effect=RuntimeError("init failed")
        )
        client._wait_or_shutdown = AsyncMock(return_value=False)

        self.assertFalse(await client._reconnect_with_backoff())

        for candidate in candidates:
            candidate.close.assert_awaited_once()
        self.assertIsNone(client._connection)
        self.assertFalse(client._connection_ready)

    async def test_concurrent_reconnects_share_one_connection(self) -> None:
        """Concurrent reconnect callers must create one replacement socket."""
        client = self._client()
        candidate = _websocket()
        reconnect_started = asyncio.Event()
        finish_reconnect = asyncio.Event()

        async def connect():
            reconnect_started.set()
            await finish_reconnect.wait()
            return candidate

        client.async_connect = AsyncMock(side_effect=connect)
        client._initialise_connection = AsyncMock()
        client._wait_or_shutdown = AsyncMock(return_value=False)

        first = asyncio.create_task(client._reconnect_with_backoff())
        await reconnect_started.wait()
        second = asyncio.create_task(client._reconnect_with_backoff())
        await asyncio.sleep(0)
        finish_reconnect.set()

        first_result, second_result = await asyncio.gather(first, second)

        self.assertTrue(first_result)
        self.assertTrue(second_result)
        client.async_connect.assert_awaited_once()
        self.assertIs(client._connection, candidate)
        self.assertTrue(client._connection_ready)

    async def test_writer_uses_managed_reconnect_after_send_failure(self) -> None:
        """A writer must not create or assign a replacement socket itself."""
        client = self._client()
        failed = _websocket()
        replacement = _websocket()
        failed.send_bytes = AsyncMock(side_effect=ConnectionResetError("lost"))
        client._connection = failed
        client._connection_ready = True

        async def reconnect() -> bool:
            client._connection = replacement
            client._connection_ready = True
            return True

        client._reconnect_with_backoff = AsyncMock(side_effect=reconnect)
        client._wait_or_shutdown = AsyncMock(return_value=False)

        await client.send_bytes(b"request", max_retries=1, retry_delay=0)

        client._reconnect_with_backoff.assert_awaited_once()
        replacement.send_bytes.assert_awaited_once_with(b"request")

    async def test_area_attributes_are_sent_in_one_request(self) -> None:
        """A TRV local override must be an atomic area-level command."""
        client = self._client()
        client.send_bytes = AsyncMock()

        await client.put_area_data_attributes(
            1761575990,
            {
                "localSetpoint": "20.5",
                "localSetpRemainingTimeStr": "UNTIL_SCHED",
                "localMode": "LOCAL_SETPOINT",
            },
        )

        request = client.send_bytes.await_args.args[0].decode("ascii")
        self.assertIn("PUT /areas/1761575990/data HTTP/1.1", request)
        self.assertIn('"name": "localSetpoint", "value": "20.5"', request)
        self.assertIn(
            '"name": "localSetpRemainingTimeStr", "value": "UNTIL_SCHED"',
            request,
        )
        self.assertIn('"name": "localMode", "value": "LOCAL_SETPOINT"', request)
        client.send_bytes.assert_awaited_once()


class TestProgrammeDocumentRead(IsolatedAsyncioTestCase):
    """Preserve complete programme snapshots without issuing writes."""

    async def test_preserves_modern_shared_programme_and_copies_it(self) -> None:
        """The modern schema and all shared references survive unchanged."""
        document = {
            "apiVersion": "1.0",
            "rdv": [{"id": 1, "h": "06:30", "rRule": "FREQ=WEEKLY"}],
            "prog": [{"id": 2, "rdvId": 1}],
            "mom": [{"id": 3, "grpAct": [{"id": 4}], "scnAct": [{"id": 5}]}],
            "event": [{"momId": 3, "progId": 2}],
        }
        client = object.__new__(TydomClient)
        client.get_reply_to_request = AsyncMock(return_value=[document])

        result = await client.get_moments_file_document()

        self.assertEqual(result, document)
        result["mom"][0]["grpAct"][0]["id"] = 999
        self.assertEqual(document["mom"][0]["grpAct"][0]["id"], 4)
        client.get_reply_to_request.assert_awaited_once_with("GET", "/moments/file")

    async def test_preserves_legacy_programme(self) -> None:
        """Legacy moments are also returned without conversion or filtering."""
        document = {"moments": [{"id": 7, "name": "Morning", "actions": []}]}
        client = object.__new__(TydomClient)
        client.get_reply_to_request = AsyncMock(return_value=[document])

        self.assertEqual(await client.get_moments_file_document(), document)

    async def test_retries_cached_missing_endpoint_and_reads_fresh_data(self) -> None:
        """Explicit reads bypass the polling cache without changing that cache."""
        client = object.__new__(TydomClient)
        client._unsupported_optional_paths = {"/moments/file"}
        client.get_reply_to_request = AsyncMock(
            side_effect=[[{"mom": []}], [{"mom": [{"id": 8}]}]]
        )

        self.assertEqual(await client.get_moments_file_document(), {"mom": []})
        self.assertEqual(await client.get_moments_file_document(), {"mom": [{"id": 8}]})
        self.assertEqual(client._unsupported_optional_paths, {"/moments/file"})
        self.assertEqual(
            client.get_reply_to_request.await_args_list,
            [call("GET", "/moments/file"), call("GET", "/moments/file")],
        )

    async def test_missing_or_non_document_reply_is_not_an_empty_plan(self) -> None:
        """Missing or unexpected responses must fail rather than look valid."""
        for reply in (None, [], [None], [[{"id": 1}]], ["invalid"]):
            with self.subTest(reply=reply):
                client = object.__new__(TydomClient)
                client.get_reply_to_request = AsyncMock(return_value=reply)
                with self.assertRaises(TydomClientApiClientCommunicationError):
                    await client.get_moments_file_document()

    async def test_http_errors_and_timeouts_do_not_trigger_fallback_or_writes(
        self,
    ) -> None:
        """Neither a rejection nor a timeout justifies a destructive retry."""
        for error in ("HTTP 404: Not Found", "HTTP 403: Forbidden", "Timeout"):
            with self.subTest(error=error):
                client = object.__new__(TydomClient)
                client.get_reply_to_request = AsyncMock(
                    side_effect=TydomClientApiClientCommunicationError(error)
                )
                with self.assertRaises(TydomClientApiClientCommunicationError):
                    await client.get_moments_file_document()
                client.get_reply_to_request.assert_awaited_once_with(
                    "GET", "/moments/file"
                )

    async def test_background_polling_still_skips_known_missing_file(self) -> None:
        """The explicit action must not reintroduce background 404 noise."""
        client = object.__new__(TydomClient)
        client._unsupported_optional_paths = {"/moments/file"}
        client.send_message = AsyncMock()

        await client.get_moments()

        client.send_message.assert_not_awaited()


class TestDevicePolling(IsolatedAsyncioTestCase):
    """Exercise adaptive polling URL construction."""

    def _client(self) -> TydomClient:
        return TydomClient(None, "test", "001122334455", "password", host="local")

    async def test_explicit_protocol_ids_use_correct_url_positions(self) -> None:
        """Canonical device and endpoint ids must retain their URL positions."""
        client = self._client()
        client.get_poll_device_data = AsyncMock()

        await client.poll_device_data(8, 0)

        client.get_poll_device_data.assert_awaited_once_with(
            "/devices/8/endpoints/0/data"
        )

    async def test_composite_key_uses_endpoint_then_device_order(self) -> None:
        """A legacy registry-key call must use endpoint-then-device order."""
        client = self._client()
        client.get_poll_device_data = AsyncMock()

        await client.poll_device_data("3_42")

        client.get_poll_device_data.assert_awaited_once_with(
            "/devices/42/endpoints/3/data"
        )

    async def test_plain_device_id_uses_same_endpoint_id(self) -> None:
        """A plain device id must retain the legacy device endpoint form."""
        client = self._client()
        client.get_poll_device_data = AsyncMock()

        await client.poll_device_data("8")

        client.get_poll_device_data.assert_awaited_once_with(
            "/devices/8/endpoints/8/data"
        )

    async def test_cdata_poll_waits_for_stream_completion(self) -> None:
        """A cdata GET must stay pending until the handler receives its EOR."""
        client = self._client()
        client._message_handler = MagicMock()
        completion_event = asyncio.Event()
        client._message_handler.prepare_request.return_value = (
            "request-1",
            b"request",
        )
        client._message_handler.register_cdata_poll.return_value = completion_event
        request_sent = asyncio.Event()
        client.send_bytes = AsyncMock(side_effect=lambda _request: request_sent.set())

        poll = asyncio.create_task(
            client.get_poll_device_data(
                "/devices/10/endpoints/20/cdata?name=energyIndex"
            )
        )
        await request_sent.wait()
        await asyncio.sleep(0)
        self.assertFalse(poll.done())

        completion_event.set()
        await poll
        client._message_handler.remove_cdata_poll.assert_called_once_with("request-1")

    async def test_cdata_poll_timeout_cleans_pending_waiter(self) -> None:
        """A missing EOR must not leave a stale transaction waiter behind."""
        client = self._client()
        client._message_handler = MagicMock()
        completion_event = asyncio.Event()
        client._message_handler.prepare_request.return_value = (
            "request-1",
            b"request",
        )
        client._message_handler.register_cdata_poll.return_value = completion_event
        client.send_bytes = AsyncMock()

        with patch.object(client_module, "_CDATA_POLL_RESPONSE_TIMEOUT", 0.001):
            await client.get_poll_device_data(
                "/devices/10/endpoints/20/cdata?name=energyIndex"
            )

        self.assertFalse(completion_event.is_set())
        client._message_handler.remove_cdata_poll.assert_called_once_with("request-1")

    async def test_cdata_poll_can_target_one_energy_endpoint(self) -> None:
        """An entity refresh button must poll only its own TYWATT endpoint."""
        client = self._client()
        client.get_poll_device_data = AsyncMock()
        client.poll_device_urls_5m = [
            "/devices/10/endpoints/20/cdata?name=energyInstant&unit=ELEC_A",
            "/devices/11/endpoints/21/cdata?name=energyInstant&unit=ELEC_A",
        ]

        await client.poll_devices_data_5m("10", "20")

        client.get_poll_device_data.assert_awaited_once_with(
            "/devices/10/endpoints/20/cdata?name=energyInstant&unit=ELEC_A"
        )

    async def test_cdata_poll_continues_after_one_endpoint_fails(self) -> None:
        """One rejected cdata request must not prevent later URLs from polling."""
        client = self._client()
        first_url = "/devices/10/endpoints/20/cdata?name=energyIndex"
        second_url = "/devices/11/endpoints/21/cdata?name=energyIndex"
        client.poll_device_urls_5m = [first_url, second_url]
        client.get_poll_device_data = AsyncMock(
            side_effect=[RuntimeError("rejected"), None]
        )

        await client.poll_devices_data_5m()

        self.assertEqual(
            client.get_poll_device_data.await_args_list,
            [call(first_url), call(second_url)],
        )
