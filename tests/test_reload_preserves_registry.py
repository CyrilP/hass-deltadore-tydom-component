"""Tests for safe inventory refresh and scoped dissociation cleanup."""

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.helpers import device_registry as dr, entity_registry as er
from custom_components.deltadore_tydom import hub as hub_module


class _Remote:
    def __init__(self, uid):
        self.device_id = uid
        self.physical_device_id = "shared"
        self.remove_callback = MagicMock()


class _Registry:
    def __init__(self, entries):
        self.entities = entries
        self.removed = []

    def async_remove(self, entity_id):
        self.removed.append(entity_id)
        del self.entities[entity_id]


def _entry(uid, device_id="physical", config_entry_id="entry"):
    return SimpleNamespace(
        unique_id=uid, device_id=device_id, config_entry_id=config_entry_id
    )


class DissociationCleanupTests(IsolatedAsyncioTestCase):
    """Clean up only endpoints that were confirmed removed."""

    def setUp(self):
        """Set up two channels and unrelated registry entries."""
        self.hub = object.__new__(hub_module.Hub)
        self.hub._hass = MagicMock()
        self.hub._entry = SimpleNamespace(entry_id="entry")
        self.first, self.second = _Remote("1_42"), _Remote("2_42")
        self.hub.devices = {"1_42": self.first, "2_42": self.second}
        self.hub.ha_devices = {"1_42": object(), "2_42": object()}
        self.hub._device_association_buttons_created = {
            ("1_42", "remove"),
            ("2_42", "remove"),
        }
        self.hub._tydom_client = SimpleNamespace(
            _message_handler=SimpleNamespace(
                _removed_configured_radio_endpoint_uids=set()
            )
        )
        self.callback1, self.callback2 = MagicMock(), MagicMock()
        battery = SimpleNamespace(
            _devices={"1_42": self.first, "2_42": self.second},
            _callbacks={"1_42": self.callback1, "2_42": self.callback2},
        )
        self.hub._remote_battery_entities = {"shared": battery}
        self.hub._interrupter_battery_entities = {}
        self.registry = _Registry(
            {
                "event.first": _entry("1_42_remote_event"),
                "button.first": _entry("1_42_button_remove_association"),
                "event.second": _entry("2_42_remote_event"),
                "binary_sensor.battery": _entry("remote_control_shared_battery_defect"),
                "climate.other": _entry("9_99_climate", "heater"),
                "event.other_gateway": _entry(
                    "1_42_remote_event", "other", "other_entry"
                ),
            }
        )
        self.device_registry = SimpleNamespace(
            async_get=MagicMock(return_value=SimpleNamespace(config_entries={"entry"})),
            async_remove_device=MagicMock(),
        )

    def cleanup(self, ids):
        """Run cleanup with isolated registries."""
        with (
            patch.object(er, "async_get", return_value=self.registry),
            patch.object(dr, "async_get", return_value=self.device_registry),
            patch.object(hub_module, "TydomRemoteControl", _Remote),
        ):
            self.hub._remove_dissociated_entities(ids)

    async def test_one_button_removes_only_its_entities(self):
        """Sibling event, shared battery, other gateway and heater remain intact."""
        self.cleanup({"1_42"})
        self.assertEqual(set(self.registry.removed), {"event.first", "button.first"})
        self.assertIn("event.second", self.registry.entities)
        self.assertIn("binary_sensor.battery", self.registry.entities)
        self.assertIn("event.other_gateway", self.registry.entities)
        self.assertIn("climate.other", self.registry.entities)
        self.first.remove_callback.assert_called_once_with(self.callback1)
        self.assertEqual(
            set(self.hub._remote_battery_entities["shared"]._devices), {"2_42"}
        )
        self.assertEqual(
            self.hub._tydom_client._message_handler._removed_configured_radio_endpoint_uids,
            {"1_42"},
        )
        self.device_registry.async_remove_device.assert_not_called()

    async def test_last_button_removes_shared_battery_and_empty_device(self):
        """Removing all buttons removes their shared diagnostic and device."""
        self.cleanup({"1_42", "2_42"})
        self.assertNotIn("binary_sensor.battery", self.registry.entities)
        self.assertEqual(self.hub._remote_battery_entities, {})
        self.device_registry.async_remove_device.assert_called_once_with("physical")
        self.assertIn("climate.other", self.registry.entities)

    async def test_failed_gateway_removal_never_cleans_registry(self):
        """A refused dissociation leaves all local entities untouched."""
        self.hub.reload_devices_with_status = AsyncMock()
        with (
            patch.object(
                hub_module,
                "remove_product_association",
                AsyncMock(side_effect=RuntimeError("failure")),
            ),
            self.assertRaises(RuntimeError),
        ):
            await self.hub._remove_product_association_and_reload(self.first)
        self.assertEqual(self.registry.removed, [])
        self.hub.reload_devices_with_status.assert_not_awaited()
