"""Regression tests for the re-authentication step of the config flow.

The production config flow is loaded in isolation (Home Assistant is not a test
dependency of this project), the same way as the other config flow tests.
"""

from __future__ import annotations

import __future__
import ast
import ipaddress
from pathlib import Path
import re
from types import SimpleNamespace
from typing import cast
from unittest import IsolatedAsyncioTestCase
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


class ConfigFlowTests(IsolatedAsyncioTestCase):
    """Re-authentication works in cloud and manual mode."""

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

    async def test_reauth_form_opens(self) -> None:
        """The form is shown on first display instead of crashing."""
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
