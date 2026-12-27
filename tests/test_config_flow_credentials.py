"""Regression tests for the credential steps of the config flow.

The production config flow and migration code are loaded in isolation (Home
Assistant is not a test dependency of this project). The Delta Dore account
password is only needed to fetch the gateway password from the Delta Dore API:
it must never be written to the config entry nor sent back to the browser as a
form default. The re-authentication and reconfigure forms must open in cloud
and manual mode.
"""

from __future__ import annotations

import __future__
import ast
import ipaddress
import json
from pathlib import Path
import re
from types import SimpleNamespace
from typing import cast
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, MagicMock

ROOT = Path(__file__).parents[1]
COMPONENT = ROOT / "custom_components" / "deltadore_tydom"
ACCOUNT_PASSWORD = "account-secret"
GATEWAY_PASSWORD = "gateway-secret"

CONSTANTS = {
    "CONF_HOST": "host",
    "CONF_MAC": "mac",
    "CONF_EMAIL": "email",
    "CONF_PASSWORD": "password",
    "CONF_TYDOM_PASSWORD": "tydom_password",
    "CONF_REFRESH_INTERVAL": "refresh_interval",
    "CONF_PIN": "pin",
    "CONF_ZONES_HOME": "zones_home",
    "CONF_ZONES_AWAY": "zones_away",
    "CONF_ZONES_NIGHT": "zones_night",
    "CONF_ENTITY_MODE": "entity_mode",
    "ENTITY_MODE_ALL": "all",
}

FLOW_METHODS = (
    "async_step_user_cloud",
    "async_step_discovery_confirm_manual",
    "async_step_discovery_confirm_cloud",
    "async_step_reauth_confirm",
    "async_step_reconfigure",
    "_async_step_credentials",
    "_get_reauth_entry",
)


class _ClientError(Exception):
    """Stand-in for the Tydom client errors caught by the flow."""


def _compile(tree: ast.Module, filename: str):
    """Compile an isolated module with postponed annotations."""
    ast.fix_missing_locations(tree)
    return compile(tree, filename, "exec", flags=__future__.annotations.compiler_flag)


def _load_migration():
    """Load the real ``async_migrate_entry`` from the integration package."""
    source = COMPONENT / "__init__.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    tree.body = [
        node
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_migrate_entry"
    ]
    namespace = {"CONF_PASSWORD": "password", "LOGGER": MagicMock()}
    exec(_compile(tree, str(source)), namespace)
    return namespace.get("async_migrate_entry")


class _FormRecorder:
    """Record the defaults offered by each form field."""

    def __init__(self) -> None:
        self.defaults: dict[str, object] = {}

    def field(self, name, **kwargs):
        """Mimic ``vol.Required`` / ``vol.Optional``."""
        self.defaults[name] = kwargs.get("default")
        return name


def _load_config_flow(recorder: _FormRecorder):
    """Load the validation helpers and the credential steps of the flow."""
    source = COMPONENT / "config_flow.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    body = []
    methods = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id.endswith("_regex") for t in node.targets
        ):
            body.append(node)
        elif isinstance(node, ast.ClassDef) and node.name.startswith(
            ("Invalid", "CannotConnect")
        ):
            body.append(node)
        elif isinstance(node, ast.ClassDef) and node.name == "ConfigFlow":
            for item in node.body:
                if (
                    isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and item.name in FLOW_METHODS
                ):
                    methods[item.name] = item
                elif isinstance(item, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "MINOR_VERSION"
                    for t in item.targets
                ):
                    methods["MINOR_VERSION"] = item
    body.append(
        ast.ClassDef(
            name="FlowMethods",
            bases=[],
            keywords=[],
            body=list(methods.values()) or [ast.Pass()],
            decorator_list=[],
        )
    )
    tree.body = body
    namespace = {
        **CONSTANTS,
        "Any": object,
        "ConfigEntry": object,
        "HomeAssistant": object,
        "cast": cast,
        "re": re,
        "ipaddress": ipaddress,
        "LOGGER": MagicMock(),
        "AbortFlow": type("AbortFlow", (Exception,), {}),
        "exceptions": SimpleNamespace(HomeAssistantError=Exception),
        "TydomClientApiClientError": _ClientError,
        "TydomClientApiClientCommunicationError": type(
            "CommunicationError", (_ClientError,), {}
        ),
        "TydomClientApiClientAuthenticationError": type(
            "AuthenticationError", (_ClientError,), {}
        ),
        "vol": SimpleNamespace(
            Required=recorder.field,
            Optional=recorder.field,
            Schema=lambda schema: schema,
            In=lambda values: values,
        ),
        "selector": MagicMock(),
        "ENTITY_MODE_SELECTOR": "entity-mode-selector",
        "async_create_clientsession": lambda *args: None,
    }
    exec(_compile(tree, str(source)), namespace)
    return namespace


def _cloud_entry(**data):
    """Build a cloud-mode entry as stored before or after the change."""
    return SimpleNamespace(
        entry_id="entry-id",
        title="Tydom",
        version=1,
        minor_version=2,
        data={
            "host": "mediation.tydom.com",
            "mac": "001A25000000",
            "email": "user@example.com",
            "tydom_password": GATEWAY_PASSWORD,
            "refresh_interval": "30",
            **data,
        },
    )


class MigrationTests(IsolatedAsyncioTestCase):
    """Existing entries lose the stored account password on upgrade."""

    def setUp(self) -> None:
        """Load the migration with an observable entry update."""
        self.migrate = _load_migration()
        self.assertIsNotNone(self.migrate, "async_migrate_entry is missing")
        self.update = MagicMock()
        self.hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_update_entry=self.update)
        )

    async def test_minor_1_entry_drops_password_and_keeps_the_rest(self) -> None:
        """A 1.1 entry loses the password only and moves to 1.2."""
        entry = _cloud_entry(password=ACCOUNT_PASSWORD)
        entry.minor_version = 1

        self.assertTrue(await self.migrate(self.hass, entry))

        self.update.assert_called_once()
        kwargs = self.update.call_args.kwargs
        self.assertEqual(kwargs["minor_version"], 2)
        self.assertNotIn("password", kwargs["data"])
        expected = dict(entry.data)
        expected.pop("password")
        self.assertEqual(kwargs["data"], expected)

    async def test_current_entry_is_left_untouched(self) -> None:
        """A 1.2 entry is not rewritten."""
        self.assertTrue(await self.migrate(self.hass, _cloud_entry()))
        self.update.assert_not_called()

    async def test_entry_from_a_newer_major_version_is_refused(self) -> None:
        """A downgrade from an unknown major version is refused."""
        entry = _cloud_entry()
        entry.version = 2
        self.assertFalse(await self.migrate(self.hass, entry))
        self.update.assert_not_called()


class ConfigFlowTests(IsolatedAsyncioTestCase):
    """The flow uses the account password but never keeps or echoes it."""

    def setUp(self) -> None:
        """Load the flow with a mocked Delta Dore API and gateway."""
        self.recorder = _FormRecorder()
        self.ns = _load_config_flow(self.recorder)
        self.get_credentials = AsyncMock(return_value=GATEWAY_PASSWORD)
        self.hub_instance = SimpleNamespace(test_credentials=AsyncMock())
        hub_class = MagicMock(return_value=self.hub_instance)
        hub_class.get_tydom_credentials = self.get_credentials
        self.ns["hub"] = SimpleNamespace(Hub=hub_class)
        self.update = MagicMock()
        self.entry = _cloud_entry()
        self.hass = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_update_entry=self.update,
                async_reload=AsyncMock(),
                async_get_entry=lambda entry_id: self.entry,
            )
        )

    def _flow(self):
        """Create a flow bound to the production methods."""
        flow = self.ns["FlowMethods"]()
        flow.hass = self.hass
        flow.context = {"entry_id": self.entry.entry_id}
        flow._discovered_host = "192.0.2.1"
        flow._discovered_mac = "001A25000000"
        flow._name = "Tydom"
        flow.async_show_form = lambda **kwargs: {"type": "form", **kwargs}
        flow.async_abort = lambda **kwargs: {"type": "abort", **kwargs}
        flow.async_create_entry = lambda **kwargs: {"type": "create", **kwargs}
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = MagicMock()
        return flow

    def test_config_flow_minor_version_is_2(self) -> None:
        """New entries are created as 1.2, so they are never migrated."""
        self.assertEqual(getattr(self.ns["FlowMethods"], "MINOR_VERSION", 1), 2)

    async def test_validate_input_uses_but_does_not_return_password(self) -> None:
        """The password fetches the gateway password, then is dropped."""
        data = {
            "host": "mediation.tydom.com",
            "mac": "001A25000000",
            "email": "user@example.com",
            "password": ACCOUNT_PASSWORD,
            "refresh_interval": 30,
        }
        result = await self.ns["validate_input"](None, True, dict(data))

        self.get_credentials.assert_awaited_once()
        self.assertIn(ACCOUNT_PASSWORD, self.get_credentials.await_args.args)
        self.assertNotIn("password", result)
        self.assertNotIn(ACCOUNT_PASSWORD, result.values())
        self.assertEqual(result["tydom_password"], GATEWAY_PASSWORD)
        self.assertEqual(result["email"], "user@example.com")

    async def test_cloud_forms_never_prefill_the_password(self) -> None:
        """A form shown again after an error must not echo the password."""
        rejected = {
            "host": "mediation.tydom.com",
            "mac": "001A25000000",
            "email": "user@example.com",
            "password": "ab",  # too short: the form is shown again
            "refresh_interval": 30,
        }
        for step in ("user_cloud", "discovery_confirm_cloud"):
            with self.subTest(step=step):
                self.recorder.defaults.clear()
                result = await getattr(self._flow(), f"async_step_{step}")(
                    dict(rejected)
                )
                self.assertEqual(result["type"], "form")
                self.get_credentials.assert_not_awaited()
                self.assertIn("password", self.recorder.defaults)
                self.assertIsNone(self.recorder.defaults["password"])

    async def test_discovery_forms_show_their_errors(self) -> None:
        """Discovered gateways report why the form is shown again."""
        valid = {
            "host": "192.0.2.1",
            "mac": "001A25000000",
            "email": "user@example.com",
            "password": ACCOUNT_PASSWORD,
            "tydom_password": GATEWAY_PASSWORD,
            "refresh_interval": 30,
        }
        for step, password in (
            ("discovery_confirm_manual", "tydom_password"),
            ("discovery_confirm_cloud", "password"),
        ):
            for field, value, error in (
                ("mac", "invalid", "invalid_macaddress"),
                (password, "ab", "invalid_password"),
            ):
                with self.subTest(step=step, field=field):
                    result = await getattr(self._flow(), f"async_step_{step}")(
                        {**valid, field: value}
                    )
                    self.assertEqual(result["errors"], {field: error})
            with self.subTest(step=step, field="base"):
                self.hub_instance.test_credentials.side_effect = self.ns[
                    "TydomClientApiClientAuthenticationError"
                ]
                result = await getattr(self._flow(), f"async_step_{step}")(dict(valid))
                self.assertEqual(result["errors"], {"base": "authentication_error"})
                self.hub_instance.test_credentials.side_effect = None

    async def test_credential_forms_open_without_password(self) -> None:
        """Re-authentication and reconfigure forms open and stay blank."""
        for step in ("reauth_confirm", "reconfigure"):
            for entry in (_cloud_entry(), _cloud_entry(email="")):
                with self.subTest(step=step, cloud=bool(entry.data["email"])):
                    self.entry = entry
                    self.recorder.defaults.clear()
                    method = getattr(self._flow(), f"async_step_{step}", None)
                    self.assertIsNotNone(method, f"step {step} is missing")
                    result = await method()
                    self.assertEqual(result["type"], "form")
                    self.assertEqual(result["step_id"], step)
                    for field in ("password", "tydom_password"):
                        self.assertIsNone(self.recorder.defaults.get(field))

    async def test_credential_steps_do_not_store_password(self) -> None:
        """Submitting re-authentication or reconfigure stores no password."""
        for step, reason in (
            ("reauth_confirm", "reauth_successful"),
            ("reconfigure", "reconfigure_successful"),
        ):
            with self.subTest(step=step):
                self.update.reset_mock()
                self.entry = _cloud_entry(password=ACCOUNT_PASSWORD)
                method = getattr(self._flow(), f"async_step_{step}", None)
                self.assertIsNotNone(method, f"step {step} is missing")
                result = await method(
                    {"email": "user@example.com", "password": ACCOUNT_PASSWORD}
                )
                self.assertEqual(result, {"type": "abort", "reason": reason})
                stored = self.update.call_args.kwargs["data"]
                self.assertNotIn("password", stored)
                self.assertNotIn(ACCOUNT_PASSWORD, stored.values())
                self.assertEqual(stored["tydom_password"], GATEWAY_PASSWORD)

    async def test_optional_zones_do_not_break_submission(self) -> None:
        """Absent, empty and None zones are accepted in both modes."""
        zones = ("zones_home", "zones_away", "zones_night")
        for step in ("reauth_confirm", "reconfigure"):
            for email in ("user@example.com", ""):
                for stored_zones in (
                    {},
                    dict.fromkeys(zones, ""),
                    dict.fromkeys(zones),
                ):
                    with self.subTest(step=step, cloud=bool(email), zones=stored_zones):
                        self.update.reset_mock()
                        self.entry = _cloud_entry(email=email, **stored_zones)
                        user_input = (
                            {"email": email, "password": ACCOUNT_PASSWORD}
                            if email
                            else {"tydom_password": "new-gateway-secret"}
                        )
                        result = await getattr(self._flow(), f"async_step_{step}")(
                            user_input
                        )
                        self.assertEqual(result["type"], "abort")
                        stored = self.update.call_args.kwargs["data"]
                        for zone in zones:
                            self.assertEqual(stored[zone], "")

    async def test_manual_reconfigure_preserves_the_other_settings(self) -> None:
        """Only the gateway password changes in manual mode."""
        settings = {
            "pin": "1234",
            "zones_home": "1",
            "zones_away": "1,2",
            "zones_night": "2",
            "refresh_interval": "45",
            "entity_mode": "simplified",
        }
        self.entry = _cloud_entry(email="", host="192.0.2.1", **settings)
        result = await self._flow().async_step_reconfigure(
            {"tydom_password": "new-gateway-secret"}
        )
        self.assertEqual(result, {"type": "abort", "reason": "reconfigure_successful"})
        self.get_credentials.assert_not_awaited()
        self.assertEqual(
            self.update.call_args.kwargs["data"],
            {**self.entry.data, "tydom_password": "new-gateway-secret"},
        )

    async def test_cloud_lookup_errors_are_reported(self) -> None:
        """Rejected credentials and network failures stay distinct."""
        for error, expected in (
            ("TydomClientApiClientAuthenticationError", "authentication_error"),
            ("TydomClientApiClientCommunicationError", "communication_error"),
        ):
            with self.subTest(error=error):
                self.get_credentials.side_effect = self.ns[error]
                result = await self._flow().async_step_reconfigure(
                    {"email": "user@example.com", "password": ACCOUNT_PASSWORD}
                )
                self.assertEqual(result["errors"], {"base": expected})
                self.update.assert_not_called()

    async def test_reauth_form_opens(self) -> None:
        """The re-authentication form opens without errors in both modes."""
        for entry in (_cloud_entry(), _cloud_entry(email="")):
            with self.subTest(cloud=bool(entry.data["email"])):
                self.entry = entry
                result = await self._flow().async_step_reauth_confirm()
                self.assertEqual(result["type"], "form")
                self.assertEqual(result["step_id"], "reauth_confirm")
                self.assertEqual(result["errors"], {})

    async def test_reauth_submission_updates_the_entry(self) -> None:
        """Submitting new credentials updates and reloads the entry."""
        result = await self._flow().async_step_reauth_confirm(
            {"email": "user@example.com", "password": ACCOUNT_PASSWORD}
        )
        self.assertEqual(result, {"type": "abort", "reason": "reauth_successful"})
        stored = self.update.call_args.kwargs["data"]
        self.assertEqual(stored["tydom_password"], GATEWAY_PASSWORD)
        self.hass.config_entries.async_reload.assert_awaited_once_with("entry-id")


class ReconfigureTranslationTests(TestCase):
    """The new step is described in every supported language."""

    def test_reconfigure_step_is_translated(self) -> None:
        """Every locale describes the form, its fields and the result."""
        for path in sorted((COMPONENT / "translations").glob("*.json")):
            with self.subTest(language=path.stem):
                config = json.loads(path.read_text(encoding="utf-8"))["config"]
                step = config["step"]["reconfigure"]
                self.assertTrue(step["title"])
                self.assertIn("{name}", step["description"])
                self.assertEqual(
                    set(step["data"]), {"email", "password", "host", "tydom_password"}
                )
                self.assertTrue(config["abort"]["reconfigure_successful"])


class MessageTranslationTests(TestCase):
    """Every error and abort reason of the flows has a text."""

    def test_every_error_and_abort_reason_is_translated(self) -> None:
        """A missing text would show the raw key to the user."""
        tree = ast.parse((COMPONENT / "config_flow.py").read_text(encoding="utf-8"))
        flows = {"ConfigFlow": "config", "OptionsFlowHandler": "options"}
        for language in ("en", "fr"):
            translations = json.loads(
                (COMPONENT / "translations" / f"{language}.json").read_text(
                    encoding="utf-8"
                )
            )
            for flow in tree.body:
                if not isinstance(flow, ast.ClassDef) or flow.name not in flows:
                    continue
                used = {"error": set(), "abort": set()}
                for node in ast.walk(flow):
                    if (
                        isinstance(node, ast.Assign)
                        and isinstance(node.value, ast.Constant)
                        and isinstance(node.targets[0], ast.Subscript)
                        and isinstance(node.targets[0].value, ast.Name)
                        and node.targets[0].value.id in ("errors", "_errors")
                    ):
                        used["error"].add(node.value.value)
                    elif (
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "async_abort"
                    ):
                        used["abort"].update(
                            keyword.value.value
                            for keyword in node.keywords
                            if keyword.arg == "reason"
                            and isinstance(keyword.value, ast.Constant)
                        )
                section = translations[flows[flow.name]]
                for kind, keys in used.items():
                    with self.subTest(language=language, flow=flow.name, kind=kind):
                        self.assertTrue(keys)
                        self.assertEqual(keys - set(section.get(kind, {})), set())
