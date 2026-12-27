"""Support for Tydom classes."""

from __future__ import annotations

import copy
from dataclasses import dataclass
import itertools
import math
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from ..const import LOGGER, validate_value_with_metadata

if TYPE_CHECKING:
    from .tydom_client import TydomClient


_CONFIRMED_TUTORIAL_MODELS = {
    "25_tymoov": "TYMOOV",
    "35_se2000": "Tysense Thermo",
    "4_dvi_kline": "DVI K-Line",
    "6_pod_kline": "POD K-Line",
    "7_dvi_kline_fenetre_coul_battant": "DVI K-Line",
    "8_dvi_kline_fenetre_coul": "DVI K-Line",
    "8_tyxia6610": "TYXIA 6610",
    "sensor_dfr": "DFR TYXAL+",
    "smart_plug_dd": "Delta Dore Easy Plug",
    "split_takao_type_1": "Atlantic Naviclim 875311",
    "split_takao_type_2": "Atlantic Naviclim 875311",
    "tysense_sun": "Tysense Sun",
    "tybox_210_rf": "Tybox Home RF 210",
    "tywatt_serie1000": "TYWATT 1000",
    "tywell_control": "Tywell Control",
    "tywell_control_2050": "Tywell 2050",
    "volet_roulant_wellcom": "Well'com roller shutter",
}

_TUTORIAL_PREFIX_MODELS = {
    "cle8000": "CLE 8000",
    "rcu_tyxia1410": "TYXIA 1410",
    "switch_tyxia2310": "TYXIA 2310",
    "switch_tyxia2600": "TYXIA 2600",
    "switch_tyxia2700": "TYXIA 2700",
    "tl2000": "TL 2000 Tyxal+",
}

_TYWELL_CONTROL_TYPES = {
    "re2020controlboiler",
    "re2020controlpassive",
    "re2020controller",
}

_TYWELL_CONTROL_MODELS = {
    "tywell 2050",
    "tywell control",
}

_TYWELL_CONTROL_TUTORIALS = {
    "tywell_control",
    "tywell_control_2050",
}

_TYWELL_CONTROL_SENSOR_ATTRIBUTES = {
    "hygroIn",
    "isReference",
    "shutterCmd",
    "synchroRadio",
}


def is_tywell_control_type(device_type: str | None) -> bool:
    """Return whether the endpoint is one of TYDOM's RE2020 controllers."""
    return str(device_type or "").strip().casefold() in _TYWELL_CONTROL_TYPES


def is_physical_tywell_control_profile(
    tutorial_id: str | None,
    device_type: str | None,
    metadata: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
) -> bool:
    """Return whether descriptors identify a physical Tywell wall controller.

    TYDOM may describe the same wall controller with different endpoint types
    depending on its configuration. Prefer explicit Delta Dore model metadata,
    then retain the capability fallback for older installations.
    """
    tutorial = str(tutorial_id or "").strip().casefold()
    if tutorial in _TYWELL_CONTROL_TUTORIALS:
        return True

    product_name = str((data or {}).get("productName", "")).strip().casefold()
    if product_name in _TYWELL_CONTROL_MODELS:
        return True

    normalized_type = str(device_type or "").strip().casefold()
    if normalized_type not in _TYWELL_CONTROL_TYPES:
        return False

    if normalized_type in {"re2020controlpassive", "re2020controller"}:
        return True

    attributes = set(metadata or {}) | set(data or {})
    return bool(attributes & _TYWELL_CONTROL_SENSOR_ATTRIBUTES)


def get_twc_scene_action(scene_name: str) -> str | None:
    """Return the cover action encoded by a Tywell shutter scenario name."""
    normalized_name = str(scene_name).upper().replace("-", "_")
    normalized_name = "_".join(normalized_name.split())
    if "TWC_UP" in normalized_name:
        return "open"
    if "TWC_DOWN" in normalized_name:
        return "close"
    if "TWC_STOP" in normalized_name:
        return "stop"
    return None


def is_binary_tyxia_receiver_profile(metadata: dict[str, Any] | None) -> bool:
    """Return whether metadata identifies a fixed-output TYXIA receiver."""
    if not isinstance(metadata, dict):
        return False

    level = metadata.get("level")
    level_cmd = metadata.get("levelCmd")
    if not isinstance(level, dict) or not isinstance(level_cmd, dict):
        return False

    commands = level_cmd.get("enum_values")
    if not isinstance(commands, list) or not {"ON", "OFF"}.issubset(commands):
        return False

    try:
        return (
            float(level.get("min")) == 0
            and float(level.get("max")) == 100
            and float(level.get("step")) == 100
        )
    except (TypeError, ValueError):
        return False


def is_tymoov_profile(data: dict[str, Any] | None) -> bool:
    """Return whether firmware descriptors identify the TYMOOV range."""
    if not isinstance(data, dict):
        return False
    return (
        data.get("softPlan0") == "24.28.00.20"
        and data.get("softPlan2") == "24.28.00.31"
        and data.get("softPlan3") == "22.10.00.30"
    )


def is_trv_1_profile(data: dict[str, Any] | None) -> bool:
    """Return whether issue #259's firmware descriptors identify a TRV 1.0."""
    if not isinstance(data, dict):
        return False
    return (
        data.get("softPlan0") == "24.22.00.14"
        and data.get("softPlan1") == "24.22.00.30"
        and data.get("softPlan2") == "24.22.00.20"
    )


def is_tyxia_dimmer_profile(metadata: dict[str, Any] | None) -> bool:
    """Return whether metadata identifies a variable-output TYXIA receiver."""
    if not isinstance(metadata, dict):
        return False

    level = metadata.get("level")
    level_cmd = metadata.get("levelCmd")
    if not isinstance(level, dict) or not isinstance(level_cmd, dict):
        return False

    commands = level_cmd.get("enum_values")
    if not isinstance(commands, list):
        return False

    try:
        return (
            float(level.get("min")) == 0
            and float(level.get("max")) == 100
            and float(level.get("step")) == 1
            and {"ON", "OFF", "STOP", "ON_SLOW", "OFF_SLOW"}.issubset(commands)
        )
    except (TypeError, ValueError):
        return False


def is_tybox_1137_profile(metadata: dict[str, Any] | None) -> bool:
    """Return whether issue #355's metadata identifies a TYBOX 1137."""
    if not isinstance(metadata, dict):
        return False

    required_attributes = {
        "authorization",
        "heatSetpoint",
        "overrideSetpoint",
        "overrideThermicLevel",
        "useMode",
        "antiSeizurePeriod",
        "invertOutput",
    }
    if not required_attributes.issubset(metadata):
        return False

    use_mode = metadata.get("useMode")
    authorization = metadata.get("authorization")
    if not isinstance(use_mode, dict) or not isinstance(authorization, dict):
        return False

    use_modes = use_mode.get("enum_values")
    authorizations = authorization.get("enum_values")
    return (
        isinstance(use_modes, list)
        and {"SCHED", "OVERRIDE", "MANUAL"}.issubset(use_modes)
        and isinstance(authorizations, list)
        and {"STOP", "HEATING"}.issubset(authorizations)
    )


def resolve_device_model(
    tutorial_id: str | None,
    usage: str,
    metadata: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
) -> str | None:
    """Return the most specific model justified by TYDOM descriptors.

    Only descriptors proven to identify an exact product or an explicitly
    named product range are accepted. Broad capability profiles retain Home
    Assistant's existing fallback instead of being presented as device models.
    """
    if usage in {"awning", "klineShutter", "shutter", "swingShutter"}:
        manufacturer = str((data or {}).get("manufacturer", "")).strip()
        model_identifier = str((data or {}).get("modelIdentifier", "")).strip()
        if manufacturer.casefold() == "profalux" and model_identifier:
            return f"Profalux {model_identifier}"

    tutorial = str(tutorial_id or "").strip().casefold()
    if not tutorial:
        if usage == "shutter" and is_tymoov_profile(data):
            return "TYMOOV"
        if usage == "sh_hvac" and is_trv_1_profile(data):
            return "TRV 1.0"
        if usage in {"boiler", "hvac"} and is_tybox_1137_profile(metadata):
            return "TYBOX 1137"
        return None

    for prefix, model in _TUTORIAL_PREFIX_MODELS.items():
        if tutorial.startswith(prefix):
            return model

    if tutorial == "7_tyxia_serie4000":
        if usage in {"garage_door", "gate"}:
            return "TYXIA 4620"
        return None

    if tutorial == "9_tyxia_modulaire_serie4900":
        if is_tyxia_dimmer_profile(metadata):
            return "TYXIA 4940"
        if is_binary_tyxia_receiver_profile(metadata):
            return "TYXIA 4910"
        return None

    return _CONFIRMED_TUTORIAL_MODELS.get(tutorial)


class DeviceCallback(Protocol):
    """Protocol for device callbacks that can be called without arguments."""

    def __call__(self) -> None:
        """Call the callback."""


class TydomAlarmCommandError(Exception):
    """Exception raised when a TYDOM alarm command returns a negative result."""

    def __init__(self, command: str, result: str) -> None:
        """Store the rejected command and gateway result."""
        self.command = command
        self.result = result
        super().__init__(f"TYDOM rejected {command} with result {result}")


class TydomOpenIssuesNotReadyError(Exception):
    """Raised when the central has not yet recorded its open-issues history."""


class TydomProductDefectsError(Exception):
    """Raised when a product defect list cannot be read completely."""


# Import TydomGroup at the end to avoid circular import


class TydomDevice:
    """represents a generic device."""

    _ha_device: Any = None

    def __init__(
        self,
        tydom_client: TydomClient,
        uid: str,
        device_id: str,
        name: str,
        device_type: str,
        endpoint: str | None,
        metadata: dict | None,
        data: dict | None,
    ):
        """Initialize a TydomDevice."""
        self._tydom_client = tydom_client
        self._uid = uid
        self._id = device_id
        self._name = name
        self._type = device_type
        self._endpoint = endpoint
        self._metadata = metadata
        self._callbacks: set[DeviceCallback] = set()
        if data is not None:
            for key in data:
                if isinstance(data[key], dict):
                    LOGGER.debug("type of %s : %s", key, type(data[key]))
                    LOGGER.debug("%s => %s", key, data[key])
                    setattr(self, key, data[key])
                elif isinstance(data[key], list):
                    LOGGER.debug("type of %s : %s", key, type(data[key]))
                    LOGGER.debug("%s => %s", key, data[key])
                    setattr(self, key, data[key])
                else:
                    setattr(self, key, data[key])

    def register_callback(self, callback: DeviceCallback) -> None:
        """Register callback, called when state changes."""
        self._callbacks.add(callback)

    def remove_callback(self, callback: DeviceCallback) -> None:
        """Remove previously registered callback."""
        self._callbacks.discard(callback)

    @property
    def device_id(self) -> str:
        """Return ID for device."""
        return self._uid

    @property
    def device_name(self) -> str:
        """Return name for device."""
        return self._name

    @property
    def device_type(self) -> str:
        """Return type for device."""
        return self._type

    @property
    def device_endpoint(self) -> str | None:
        """Return endpoint for device."""
        return self._endpoint

    @property
    def source_device_id(self) -> str:
        """Return the physical device identifier represented by this endpoint."""
        return self.device_id

    @property
    def source_device_name(self) -> str:
        """Return the physical device name represented by this endpoint."""
        return self.device_name

    @property
    def registry_device_id(self) -> str:
        """Return the physical device identifier used by Home Assistant."""
        return str(getattr(self, "_registry_device_id", self.source_device_id))

    @property
    def registry_device_name(self) -> str:
        """Return the physical device name used by Home Assistant."""
        return str(getattr(self, "_registry_device_name", self.source_device_name))

    @property
    def registry_device_targets(self) -> tuple[tuple[str, str], ...]:
        """Return all HA devices this protocol endpoint should be grouped with."""
        targets = getattr(self, "_registry_device_targets", None)
        if targets is not None:
            return tuple(targets)
        if self.registry_device_id != self.device_id:
            return ((self.registry_device_id, self.registry_device_name),)
        return ()

    @property
    def is_physical_tywell_control(self) -> bool:
        """Return whether this endpoint represents a Tywell wall controller."""
        return is_physical_tywell_control_profile(
            None,
            self._type,
            self._metadata,
            self.__dict__,
        )

    def group_with_registry_device(self, device_id: str, device_name: str) -> None:
        """Group this protocol endpoint with another physical HA device."""
        self.group_with_registry_devices([(device_id, device_name)])

    def group_with_registry_devices(
        self, devices: list[tuple[str, str]] | tuple[tuple[str, str], ...]
    ) -> None:
        """Group this shared protocol endpoint with one or more physical devices."""
        targets = tuple(
            (str(device_id), str(device_name)) for device_id, device_name in devices
        )
        if not targets:
            return
        self._registry_device_targets = targets
        self._registry_device_id, self._registry_device_name = targets[0]

    @property
    def battery_level_attributes(self) -> set[str]:
        """Return battery values owned by this physical endpoint.

        ``battLevel`` on a ``re2020ControlPassive`` or direct
        ``re2020ControlBoiler`` is the battery level of the Tywell Control wall
        unit itself. It must not be inferred from, or applied to, an ordinary
        boiler/Tybox/TY-PASS endpoint, shutter, weather source, or other entity
        grouped with that HA device.
        """
        if self._type in {
            "re2020ControlPassive",
            "re2020ControlBoiler",
        } and (hasattr(self, "battLevel") or "battLevel" in (self._metadata or {})):
            return {"battLevel"}
        return set()

    async def update_device(self, device):
        """Update the device values from another device."""
        LOGGER.debug("Update device %s", device.device_id)
        for attribute, value in device.__dict__.items():
            # Mettre à jour tous les attributs publics, même s'ils sont None
            # Cela permet de mettre à jour correctement les valeurs qui passent à None
            if attribute == "_uid" or attribute[:1] != "_":
                # Ne pas mettre à jour les attributs internes comme _tydom_client, _callbacks, etc.
                if attribute not in [
                    "_tydom_client",
                    "_callbacks",
                    "_ha_device",
                    "_metadata",
                ]:
                    setattr(self, attribute, value)
        await self.publish_updates()

    async def publish_updates(self) -> None:
        """Schedule call all registered callbacks."""
        for callback in self._callbacks:
            try:
                callback()
            except Exception:
                LOGGER.exception("Device callback failed for %s", self.device_id)


GATEWAY_LED_OFF = "off"
"""LED colour value meaning "switched off" in ``/configs/gateway/led``."""

GATEWAY_LED_DEFAULT_COLOR = "white"
"""Colour the official app applies when switching the LED back on."""

GATEWAY_LED_COLORS: tuple[str, ...] = (
    "white",
    "light_green",
    "green",
    "light_blue",
    "cyan",
    "ocean",
    "purple",
    "pink",
    "custom_pink",
    "coral",
    "red",
    "orange",
    "yellow",
    "custom_DD",
)
"""Named colours known by the official app for the gateway LED."""

GATEWAY_UPDATE_MODES: tuple[str, ...] = ("MANUAL", "AUTO")
"""Firmware update modes advertised by ``/configs/gateway/capabilities``."""

_IDLE_PROCESS_STATES = {None, "", "idle", "IDLE"}

# Keys of the colour map that hold the "connected" state.  Gateways without a
# cellular modem use ``OK``; LTE-capable gateways use the combined key.
_GATEWAY_LED_ONLINE_KEYS = ("OK", "IpOk LteOk")


_GATEWAY_REPORT_ORDER = itertools.count(1)
"""Arrival order of gateway reports, shared by every ``Tydom`` fragment."""

_UPDATE_AVAILABILITY_SOURCES = ("updateAvailable", "gateway_update_status")
"""Attributes that report gateway update availability: ``/info`` and
``/configs/gateway/update/status``."""


class Tydom(TydomDevice):
    """Tydom Gateway."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the gateway and remember which update reports it carries."""
        super().__init__(*args, **kwargs)
        self._update_report_order: dict[str, int] = {
            source: next(_GATEWAY_REPORT_ORDER)
            for source in _UPDATE_AVAILABILITY_SOURCES
            if source in self.__dict__
        }

    async def update_device(self, device) -> None:
        """Merge a gateway fragment, keeping the arrival order of its reports."""
        self._update_report_order.update(
            getattr(device, "_update_report_order", None) or {}
        )
        await super().update_device(device)

    @property
    def update_available(self) -> Any:
        """Return the update availability from the most recent report.

        ``/info`` and ``/configs/gateway/update/status`` both carry
        ``updateAvailable`` and are refreshed independently, so neither one
        takes precedence: the value reported last wins, and a stale value
        from one endpoint never hides a fresh one from the other.
        """
        reports = []
        info_value = getattr(self, "updateAvailable", None)
        if info_value is not None:
            reports.append(
                (self._update_report_order.get("updateAvailable", 0), info_value)
            )
        status_value = self.update_status.get("updateAvailable")
        if status_value is not None:
            reports.append(
                (
                    self._update_report_order.get("gateway_update_status", 0),
                    status_value,
                )
            )
        if not reports:
            return None
        return max(reports, key=lambda report: report[0])[1]

    async def async_trigger_firmware_update(self) -> None:
        """Trigger firmware update."""
        LOGGER.debug("Installing firmware update...")
        await self._tydom_client.update_firmware()
        await self._tydom_client.get_gateway_update_status()

    # ------------------------------------------------------------------
    # Status LED (/configs/gateway/led)
    # ------------------------------------------------------------------

    @property
    def led_config(self) -> dict[str, Any] | None:
        """Return the last LED document reported by the gateway."""
        config = getattr(self, "gateway_led", None)
        if not isinstance(config, dict) or not isinstance(config.get("color"), dict):
            return None
        return config

    def _led_online_key(self) -> str | None:
        config = self.led_config
        if config is None:
            return None
        colors = config["color"]
        for key in _GATEWAY_LED_ONLINE_KEYS:
            if isinstance(colors.get(key), str):
                return key
        return None

    @property
    def led_color(self) -> str | None:
        """Return the colour shown while the gateway is connected."""
        key = self._led_online_key()
        if key is None:
            return None
        return self.led_config["color"][key]

    @property
    def led_is_on(self) -> bool | None:
        """Return whether the connected-state LED is lit."""
        color = self.led_color
        if color is None:
            return None
        return color != GATEWAY_LED_OFF

    def led_document(self, color: str) -> dict[str, Any]:
        """Return the complete LED document with only the online colour changed.

        The gateway expects the whole document back: the other states
        (``local``, ``error``…) and ``power`` are preserved untouched.
        """
        key = self._led_online_key()
        if key is None:
            raise ValueError("The gateway has not reported its LED configuration")
        document = copy.deepcopy(self.led_config)
        document["color"][key] = color
        return document

    async def async_set_led_color(self, color: str) -> None:
        """Set the connected-state LED colour (or ``off``)."""
        if color != GATEWAY_LED_OFF and color not in GATEWAY_LED_COLORS:
            raise ValueError(f"Unsupported LED colour: {color}")
        current = self.led_color
        if current not in (None, GATEWAY_LED_OFF):
            self._last_led_color = current
        await self._tydom_client.put_gateway_led(self.led_document(color))

    async def async_turn_led_on(self) -> None:
        """Light the LED again with the last known (or default) colour."""
        color = getattr(self, "_last_led_color", None) or GATEWAY_LED_DEFAULT_COLOR
        await self.async_set_led_color(color)

    async def async_turn_led_off(self) -> None:
        """Switch the connected-state LED off."""
        await self.async_set_led_color(GATEWAY_LED_OFF)

    # ------------------------------------------------------------------
    # Gateway maintenance
    # ------------------------------------------------------------------

    async def async_reboot(self) -> None:
        """Restart the gateway."""
        await self._tydom_client.reboot_gateway()

    @property
    def network_status(self) -> dict[str, Any]:
        """Return ``/configs/gateway/network/status`` (empty when unknown)."""
        status = getattr(self, "gateway_network_status", None)
        return status if isinstance(status, dict) else {}

    # ------------------------------------------------------------------
    # Gateway firmware (/configs/gateway/update/status)
    # ------------------------------------------------------------------

    @property
    def update_status(self) -> dict[str, Any]:
        """Return the detailed gateway update status (empty when unknown)."""
        status = getattr(self, "gateway_update_status", None)
        return status if isinstance(status, dict) else {}

    @property
    def update_in_progress(self) -> bool:
        """Return whether a gateway firmware download or install is running."""
        status = self.update_status
        return any(
            status.get(key) not in _IDLE_PROCESS_STATES
            for key in ("installStatus", "downloadProcess")
        )

    @staticmethod
    def _versions_by_target(entries: Any) -> dict[str, str]:
        if not isinstance(entries, list):
            return {}
        return {
            str(entry["target"]): str(entry["versionSW"])
            for entry in entries
            if isinstance(entry, dict)
            and entry.get("target")
            and entry.get("versionSW") not in (None, "")
        }

    @property
    def running_firmware_versions(self) -> dict[str, str]:
        """Return the installed version of each gateway component."""
        return self._versions_by_target(self.update_status.get("running"))

    @property
    def target_firmware_version(self) -> str | None:
        """Return the application version the gateway is about to install.

        TYDOM lists the pending versions in ``wish`` (requested) and
        ``downloaded`` (ready).  Both are null while no update is offered.
        """
        status = self.update_status
        for key in ("wish", "downloaded"):
            version = self._versions_by_target(status.get(key)).get("appli")
            if version is not None:
                return version
        return None

    @property
    def update_mode(self) -> str | None:
        """Return the gateway firmware update mode (``MANUAL`` or ``AUTO``)."""
        setup = getattr(self, "gateway_update_setup", None)
        if not isinstance(setup, dict):
            setup = self.update_status.get("setup")
        mode = setup.get("mode") if isinstance(setup, dict) else None
        return mode if mode in GATEWAY_UPDATE_MODES else None

    async def async_set_update_mode(self, mode: str) -> None:
        """Choose between manual and automatic gateway firmware updates."""
        if mode not in GATEWAY_UPDATE_MODES:
            raise ValueError(f"Unsupported update mode: {mode}")
        await self._tydom_client.put_gateway_update_setup(mode)

    # ------------------------------------------------------------------
    # Radio product firmware (/devices/update/status)
    # ------------------------------------------------------------------

    @property
    def devices_update_status(self) -> dict[str, Any]:
        """Return the radio product firmware status (empty when unknown)."""
        status = getattr(self, "gateway_devices_update_status", None)
        return status if isinstance(status, dict) else {}

    @property
    def device_firmwares(self) -> dict[str, dict[str, Any]]:
        """Return the firmware entries managed by the gateway, by ``fwId``."""
        entries = self.devices_update_status.get("fwList")
        if not isinstance(entries, list):
            return {}
        return {
            str(entry["fwId"]): entry
            for entry in entries
            if isinstance(entry, dict) and entry.get("fwId") not in (None, "")
        }


class TydomShutter(TydomDevice):
    """Represents a shutter."""

    @property
    def position_commands(self) -> frozenset[str]:
        """Return writable position commands advertised by the gateway."""
        if not isinstance(self._metadata, dict):
            return frozenset()

        metadata = self._metadata.get("positionCmd")
        if not isinstance(metadata, dict):
            return frozenset()
        if "w" not in str(metadata.get("permission", "")).lower():
            return frozenset()

        values = metadata.get("enum_values")
        if not isinstance(values, (list, tuple, set)):
            return frozenset()
        return frozenset(str(value) for value in values)

    @property
    def favourite_commands(self) -> frozenset[str]:
        """Return advertised favourite-position recall commands."""
        return self.position_commands.intersection({"FAVORIT1", "FAVORIT2"})

    async def recall_favourite_position(self, number: int) -> None:
        """Recall one supported favourite position."""
        command = {1: "FAVORIT1", 2: "FAVORIT2"}.get(number)
        if command is None or command not in self.favourite_commands:
            raise ValueError(
                f"Device {self.device_id} does not support favourite position {number}"
            )
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "positionCmd", command
        )

    @property
    def is_awning(self) -> bool:
        """Return whether Delta Dore identifies this cover as an awning."""
        return self._type == "awning"

    def position_from_tydom(self, position: int) -> int:
        """Translate a Delta Dore position into Home Assistant semantics."""
        return 100 - position if self.is_awning else position

    def position_to_tydom(self, position: int) -> int:
        """Translate a Home Assistant position into Delta Dore semantics."""
        return 100 - position if self.is_awning else position

    async def open(self) -> None:
        """Open the cover using semantics appropriate to its usage."""
        if self.is_awning:
            await self.down()
        else:
            await self.up()

    async def close(self) -> None:
        """Close the cover using semantics appropriate to its usage."""
        if self.is_awning:
            await self.up()
        else:
            await self.down()

    async def down(self) -> None:
        """Tell cover to go down."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "positionCmd", "DOWN"
        )

    async def up(self) -> None:
        """Tell cover to go up."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "positionCmd", "UP"
        )

    async def stop(self) -> None:
        """Tell cover to stop moving."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "positionCmd", "STOP"
        )

    async def set_position(self, position: int) -> None:
        """Set cover to the given position."""
        # Cover positions are percentage targets. A coarse gateway step (for
        # example, 100) must not prevent intermediate targets such as 25%.
        # Keep the metadata type and min/max checks, but ignore its step here.
        is_valid, error_msg = validate_value_with_metadata(
            self, "position", position, ignore_step=True
        )
        if not is_valid:
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError(error_msg or f"Valeur invalide: {position}")

        # Delta Dore reports an awning at 100 when it is retracted, whereas
        # Home Assistant cover semantics use 0 for closed and 100 for open.
        native_position = self.position_to_tydom(position)
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "position", str(native_position)
        )

    # FIXME replace command
    async def slope_open(self) -> None:
        """Tell the cover to tilt open."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "slopeCmd", "DOWN"
        )

    # FIXME replace command
    async def slope_close(self) -> None:
        """Tell the cover to tilt closed."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "slopeCmd", "UP"
        )

    # FIXME replace command
    async def slope_stop(self) -> None:
        """Tell the cover to stop tilt."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "slopeCmd", "STOP"
        )

    # FIXME replace command
    async def set_slope_position(self, position: int) -> None:
        """Set cover to the given position."""
        LOGGER.debug("set roller tilt position (device) to : %s", position)

        # Validate value with metadata
        is_valid, error_msg = validate_value_with_metadata(self, "slope", position)
        if not is_valid:
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError(error_msg or f"Valeur invalide: {position}")

        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "slope", str(position)
        )


class TydomEnergy(TydomDevice):
    """Represents an energy sensor (for example TYWATT)."""


class TydomSmoke(TydomDevice):
    """Represents an smoke detector sensor."""


class TydomRemoteControl(TydomDevice):
    """Represent one button endpoint of a physical remote control."""

    def __init__(
        self,
        tydom_client: TydomClient,
        uid: str,
        device_id: str,
        name: str,
        device_type: str,
        endpoint: str | None,
        metadata: dict | None,
        data: dict | None,
        remote_info: dict | None = None,
    ) -> None:
        """Initialise a remote-control button endpoint."""
        super().__init__(
            tydom_client,
            uid,
            device_id,
            name,
            device_type,
            endpoint,
            metadata,
            data,
        )
        info = remote_info or {}
        self._physical_device_id = str(info.get("physical_device_id", device_id))
        self._association_group_id = info.get("group_id")
        self._remote_name = str(
            info.get("name", f"Remote control {self._physical_device_id}")
        )
        self._remote_model = str(info.get("model", "Delta Dore remote control"))
        self._button_number = info.get("button_number")
        self._configured_action = str(info.get("configured_action", "TOGGLE"))
        self._event_sequence = 0

    @property
    def physical_device_id(self) -> str:
        """Return the identifier shared by every button on the remote."""
        return self._physical_device_id

    @property
    def association_group_id(self) -> str | None:
        """Return the dedicated related-endpoints group, when TYDOM provides it."""
        if self._association_group_id is None:
            return None
        return str(self._association_group_id)

    @property
    def remote_name(self) -> str:
        """Return the configured name of the physical remote."""
        return self._remote_name

    @property
    def remote_model(self) -> str:
        """Return the remote-control model inferred from TYDOM configuration."""
        return self._remote_model

    @property
    def button_number(self) -> int | None:
        """Return the physical button number represented by this endpoint."""
        return self._button_number

    @property
    def event_sequence(self) -> int:
        """Return a monotonically increasing sequence for fresh button actions."""
        return self._event_sequence

    async def update_device(self, device) -> None:
        """Record fresh remote actions before publishing the endpoint update."""
        action = getattr(device, "action", None)
        if action is not None and action != "IDLE":
            self._event_sequence += 1
        await super().update_device(device)


class TydomBoiler(TydomDevice):
    """Represents a Boiler."""

    async def retain_hvac_sensor_state(self, previous: TydomDevice) -> None:
        """Share a late-promoted hvac endpoint's state with its existing sensors.

        The previous generic entities hold a reference to the old object. Both
        objects must see the same values and callback set after promotion so
        those entities keep updating while the climate uses TydomBoiler methods.
        """
        await previous.update_device(self)
        previous._metadata = self._metadata
        self.__dict__ = previous.__dict__

    @property
    def is_area_controlled(self) -> bool:
        """Return whether thermostat commands should target its linked area."""
        return hasattr(self, "area_id") and not getattr(
            self, "_endpoint_controls_own_thermostat", False
        )

    @property
    def uses_area_local_mode(self) -> bool:
        """Return whether zone commands belong to a RE2020 controller's area."""
        return self.is_area_controlled and (
            self.is_derived_area_climate or is_tywell_control_type(self.device_type)
        )

    @property
    def is_area_trv(self) -> bool:
        """Return whether this is a radiator thermostat linked to an area."""
        return self._type == "sh_hvac" and self.is_area_controlled

    @property
    def boost_active(self) -> bool:
        """Return whether the area-backed TRV currently has Boost enabled."""
        return str(getattr(self, "boost", "OFF")).upper() == "ON"

    @property
    def is_derived_area_climate(self) -> bool:
        """Return whether this climate proxies a passive controller's area."""
        return self.device_id.endswith("_area_climate")

    @property
    def source_device_id(self) -> str:
        """Return the physical device identifier represented by this climate."""
        if self.is_derived_area_climate:
            return self.device_id.removesuffix("_area_climate")
        return self.device_id

    @property
    def source_device_name(self) -> str:
        """Return the physical device name represented by this climate."""
        if self.is_derived_area_climate:
            return self.device_name.removesuffix(" Thermostat")
        return self.device_name

    def area_setpoint_attribute(self) -> str:
        """Return the setpoint register advertised for the current area mode."""
        authorization = getattr(self, "authorization", None)
        if self.is_area_trv:
            candidates = (
                "currentSetpoint",
                "localSetpoint",
                "masterAbsSetpoint",
                "masterSchedSetpoint",
            )
        elif authorization == "COOLING":
            candidates = ("coolSetpoint", "setpoint", "heatSetpoint")
        elif authorization == "HEATING":
            candidates = (
                ("heatSetpoint", "setpoint", "coolSetpoint")
                if self.uses_area_local_mode
                or self._temperature_command_name() != "heatingSetpoint"
                else (
                    "heatSetpoint",
                    "heatingSetpoint",
                    "setpoint",
                    "coolSetpoint",
                )
            )
        else:
            candidates = ("setpoint", "heatSetpoint", "coolSetpoint")

        metadata = self._metadata or {}
        return next(
            (
                attribute
                for attribute in candidates
                if hasattr(self, attribute) or attribute in metadata
            ),
            "setpoint",
        )

    def area_temperature_limits(self) -> tuple[float | None, float | None]:
        """Keep the area-only helper available for existing callers."""
        if not self.is_area_controlled:
            return (None, None)
        return self.temperature_limits()

    def temperature_limits(self) -> tuple[float | None, float | None]:
        """Return current setpoint limits for endpoint and area thermostats."""
        if self.is_area_trv:
            local_setpoint = (self._metadata or {}).get("localSetpoint", {})
            return (
                float(local_setpoint["min"])
                if local_setpoint.get("min") is not None
                else None,
                float(local_setpoint["max"])
                if local_setpoint.get("max") is not None
                else None,
            )

        if (local_mode_setpoint := self._active_local_mode_setpoint()) is not None:
            setpoint_metadata = (self._metadata or {}).get(local_mode_setpoint, {})
            minimum = setpoint_metadata.get("min")
            maximum = setpoint_metadata.get("max")
            if minimum is not None or maximum is not None:
                return (
                    float(minimum) if minimum is not None else None,
                    float(maximum) if maximum is not None else None,
                )

        authorization = getattr(self, "authorization", None) or getattr(
            self, "hvacMode", None
        )
        if authorization == "COOLING":
            live_names = (
                ("minCoolSetpoint", "minSetpoint"),
                ("maxCoolSetpoint", "maxSetpoint"),
            )
            metadata_names = ("coolSetpoint", "setpoint")
        elif authorization in ("HEATING", "NORMAL"):
            live_names = (
                ("minHeatSetpoint", "minSetpoint"),
                ("maxHeatSetpoint", "maxSetpoint"),
            )
            metadata_names = (
                ("heatSetpoint", "setpoint")
                if self.uses_area_local_mode
                or self._temperature_command_name() != "heatingSetpoint"
                else ("heatSetpoint", "heatingSetpoint", "setpoint")
            )
        else:
            live_names = (
                ("minSetpoint", "minHeatSetpoint", "minCoolSetpoint"),
                ("maxSetpoint", "maxHeatSetpoint", "maxCoolSetpoint"),
            )
            metadata_names = ("setpoint", "heatSetpoint", "coolSetpoint")

        limits: list[float | None] = []
        metadata = self._metadata or {}
        for attribute_names, bound in zip(live_names, ("min", "max"), strict=True):
            live_value = next(
                (
                    getattr(self, attribute_name)
                    for attribute_name in attribute_names
                    if getattr(self, attribute_name, None) is not None
                ),
                None,
            )
            if live_value is not None:
                limits.append(float(live_value))
                continue

            metadata_value = next(
                (
                    metadata[attribute_name].get(bound)
                    for attribute_name in metadata_names
                    if metadata.get(attribute_name, {}).get(bound) is not None
                ),
                None,
            )
            limits.append(float(metadata_value) if metadata_value is not None else None)

        return (limits[0], limits[1])

    def area_temperature_step(self) -> float | None:
        """Return the target-temperature step advertised for this area."""
        if not self.is_area_controlled:
            return None

        if self.is_area_trv:
            step = (self._metadata or {}).get("localSetpoint", {}).get("step")
            return float(step) if step is not None else None

        authorization = getattr(self, "authorization", None)
        if authorization == "COOLING":
            metadata_names = ("coolSetpoint", "setpoint")
        elif authorization == "HEATING":
            metadata_names = (
                ("heatSetpoint", "setpoint")
                if self.uses_area_local_mode
                or self._temperature_command_name() != "heatingSetpoint"
                else ("heatSetpoint", "heatingSetpoint", "setpoint")
            )
        else:
            metadata_names = ("setpoint", "heatSetpoint", "coolSetpoint")

        metadata = self._metadata or {}
        step = next(
            (
                metadata[attribute_name].get("step")
                for attribute_name in metadata_names
                if metadata.get(attribute_name, {}).get("step") is not None
            ),
            None,
        )
        return float(step) if step is not None else None

    def area_hvac_modes(self) -> set[str]:
        """Return the HVAC modes advertised by an area-backed thermostat."""
        if not self.is_area_controlled:
            return set()

        if self.is_area_trv:
            return {"HEATING"}

        # A linked thermal receiver always provides stop and heating. Cooling is
        # exposed only when TYDOM reports it in metadata or live state.
        modes = {"STOP", "HEATING"}
        metadata = self._metadata or {}
        for attribute in ("authorization", "comfortMode", "hvacMode", "thermicLevel"):
            attribute_metadata = metadata.get(attribute, {})
            if isinstance(attribute_metadata, dict):
                modes.update(attribute_metadata.get("enum_values", []))

            value = getattr(self, attribute, None)
            if isinstance(value, str):
                modes.add(value)

        return modes

    def _uses_zone_authorization(self) -> bool:
        """Return True when heat/cool is driven by zone authorization."""
        return (
            self._metadata is not None and "authorization" in self._metadata
        ) or hasattr(self, "authorization")

    def _is_writable(self, name: str) -> bool:
        """Return whether metadata advertises a writable register."""
        if self._metadata is None:
            return False
        register = self._metadata.get(name)
        return isinstance(register, dict) and "w" in register.get("permission", "")

    def _supports_command_value(self, name: str, value: str) -> bool:
        """Return whether metadata advertises a writable command value."""
        command = (self._metadata or {}).get(name)
        return (
            self._is_writable(name)
            and isinstance(command, dict)
            and value in command.get("enum_values", [])
        )

    def _active_local_mode_setpoint(self) -> str | None:
        """Return an independent zone's writable absence/frost setpoint."""
        if self.uses_area_local_mode:
            return None
        local_mode = getattr(self, "localMode", None)
        if local_mode == "ABSENCE":
            name = "absenceSetpoint"
        elif local_mode == "ANTI_FROST" or (
            getattr(self, "openingDetected", False) is True
            and getattr(self, "antiFrostWhenOff", None) is True
        ):
            name = "antiFrostSetpoint"
        else:
            return None

        return name if self._is_writable(name) else None

    def _temperature_command_name(self) -> str:
        """Select the writable setpoint register for the current HVAC direction."""
        if (
            not self.uses_area_local_mode
            and (local_mode_setpoint := self._active_local_mode_setpoint()) is not None
        ):
            return local_mode_setpoint

        if self.uses_area_local_mode:
            if getattr(self, "useMode", None) in {
                "MANUAL",
                "OVERRIDE",
            } and self._is_writable("overrideSetpoint"):
                return "overrideSetpoint"
            return "setpoint"
        if self._uses_zone_authorization():
            if getattr(self, "authorization", None) == "COOLING" and self._is_writable(
                "coolSetpoint"
            ):
                return "coolSetpoint"
            if getattr(self, "useMode", None) in {
                "MANUAL",
                "OVERRIDE",
            } and self._is_writable("overrideSetpoint"):
                return "overrideSetpoint"
            if self._is_writable("heatSetpoint"):
                return "heatSetpoint"
            if self._is_writable("heatingSetpoint"):
                return "heatingSetpoint"
        return "setpoint"

    async def set_hvac_mode(self, mode):
        """Set hvac mode (ANTI_FROST/NORMAL/STOP)."""
        self.validate_general_hvac_mode()
        LOGGER.debug("setting hvac mode to %s", mode)
        # Mode changes must not clear or replace the setpoint. TYDOM retains
        # the user's last setpoint and restores it when heating resumes.
        if self.is_area_trv:
            if mode not in ("NORMAL", "HEATING"):
                LOGGER.warning(
                    "Area TRV %s does not support individual HVAC mode %s",
                    self.device_id,
                    mode,
                )
            return

        if self.uses_area_local_mode and mode in ("NORMAL", "HEATING", "STOP"):
            await self.set_local_hvac_mode("STOP" if mode == "STOP" else "NORMAL")
            return

        if self.is_area_controlled:
            area_modes = {
                "NORMAL": "HEATING",
                "HEATING": "HEATING",
                "COOLING": "COOLING",
                "STOP": "STOP",
            }
            area_mode = area_modes.get(mode)
            if area_mode is None:
                LOGGER.error("Unknown area HVAC mode: %s", mode)
                return

            # Some area-linked thermostats expose the HVAC command
            # through the writable comfortMode attribute.
            if self._supports_command_value("comfortMode", area_mode):
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "comfortMode", area_mode
                )
                return

            # Fallback for controllers using area authorization.
            await self._tydom_client.put_area_data(
                self.area_id, "authorization", area_mode
            )
            return

        if self._uses_zone_authorization():
            command_mode = "HEATING" if mode == "NORMAL" else mode
            if self._supports_command_value("comfortMode", command_mode):
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "comfortMode", command_mode
                )
                return

            if mode == "STOP":
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "thermicLevel", "STOP"
                )
            elif mode == "COOLING":
                await self._tydom_client.put_home_hvac_mode("COOLING")
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "thermicLevel", ""
                )
            elif mode in ("NORMAL", "HEATING"):
                await self._tydom_client.put_home_hvac_mode("HEATING")
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "thermicLevel", ""
                )
            elif mode == "ANTI_FROST":
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "thermicLevel", "ANTI_FROST"
                )
            else:
                LOGGER.error("Unknown hvac mode: %s", mode)
            return

        if mode == "ANTI_FROST":
            if hasattr(self, "hvacMode"):
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "thermicLevel", "STOP"
                )
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "hvacMode", "ANTI_FROST"
                )
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "antifrostOn", True
                )
            else:
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "thermicLevel", "ANTI_FROST"
                )
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "comfortMode", "HEATING"
                )
        elif mode == "NORMAL":
            if hasattr(self, "hvacMode"):
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "hvacMode", "NORMAL"
                )
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "antifrostOn", False
                )
            else:
                if (
                    self._metadata is not None
                    and "thermicLevel" in self._metadata
                    and "enum_values" in self._metadata["thermicLevel"]
                ):
                    if "COMFORT" in self._metadata["thermicLevel"]["enum_values"]:
                        await self._tydom_client.put_devices_data(
                            self._id, self._endpoint, "thermicLevel", "COMFORT"
                        )
                    elif "HEATING" in self._metadata["thermicLevel"]["enum_values"]:
                        await self._tydom_client.put_devices_data(
                            self._id, self._endpoint, "thermicLevel", "HEATING"
                        )

                if (
                    self._metadata is not None
                    and "comfortMode" in self._metadata
                    and "enum_values" in self._metadata["comfortMode"]
                    and "HEATING" in self._metadata["comfortMode"]["enum_values"]
                ):
                    await self._tydom_client.put_devices_data(
                        self._id, self._endpoint, "comfortMode", "HEATING"
                    )

        elif mode == "STOP":
            if hasattr(self, "hvacMode"):
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "hvacMode", "STOP"
                )
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "antifrostOn", True
                )
            else:
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "thermicLevel", "STOP"
                )
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "comfortMode", "STOP"
                )
        elif mode == "COOLING":
            await self._tydom_client.put_devices_data(
                self._id, self._endpoint, "comfortMode", "COOLING"
            )
        else:
            LOGGER.error("Unknown hvac mode: %s", mode)

    def validate_temperature(self, temperature) -> None:
        """Reject invalid or out-of-range requests before recording or sending them."""
        self.validate_general_hvac_mode()
        try:
            numeric_temperature = float(temperature)
        except (TypeError, ValueError):
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError(
                translation_domain="deltadore_tydom",
                translation_key="invalid_target_temperature",
            ) from None
        if not math.isfinite(numeric_temperature):
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError(
                translation_domain="deltadore_tydom",
                translation_key="invalid_target_temperature",
            )
        minimum, maximum = self.temperature_limits()
        if (minimum is not None and numeric_temperature < minimum) or (
            maximum is not None and numeric_temperature > maximum
        ):
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError(
                translation_domain="deltadore_tydom",
                translation_key="target_temperature_out_of_range",
                translation_placeholders={
                    "temperature": str(numeric_temperature),
                    "minimum": str(minimum) if minimum is not None else "-",
                    "maximum": str(maximum) if maximum is not None else "-",
                },
            )

        setpoint_attribute = (
            "localSetpoint"
            if self.is_area_trv
            else self._temperature_command_name()
            if self.uses_area_local_mode
            else self.area_setpoint_attribute()
            if self.is_area_controlled
            else self._temperature_command_name()
        )
        # Validate value with metadata
        is_valid, error_msg = validate_value_with_metadata(
            self, setpoint_attribute, temperature
        )
        if not is_valid:
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError(
                error_msg or f"Température invalide: {temperature}"
            )

    async def set_temperature(self, temperature):
        """Set target temperature."""
        self.validate_temperature(temperature)
        if self.is_area_trv:
            await self._tydom_client.put_area_data_attributes(
                self.area_id,
                {
                    "localSetpoint": temperature,
                    "localSetpRemainingTimeStr": "UNTIL_SCHED",
                    "localMode": "LOCAL_SETPOINT",
                },
            )
            return

        setpoint_attribute = (
            self._temperature_command_name()
            if self.uses_area_local_mode
            else self.area_setpoint_attribute()
            if self.is_area_controlled
            else self._temperature_command_name()
        )
        if self.is_area_controlled:
            await self._tydom_client.put_area_data(
                self.area_id, setpoint_attribute, temperature
            )
        else:
            await self._tydom_client.put_devices_data(
                self._id, self._endpoint, setpoint_attribute, temperature
            )

    async def set_scheduled_override_temperature(self, temperature) -> None:
        """Apply a temporary target until the next scheduled program change."""
        self.validate_temperature(temperature)
        if not self._is_writable(
            "overrideSetpoint"
        ) or not self._supports_command_value("useMode", "OVERRIDE"):
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError("Scheduled temperature override is unsupported.")

        is_valid, error_msg = validate_value_with_metadata(
            self, "overrideSetpoint", temperature
        )
        if not is_valid:
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError(
                error_msg or f"Temperature override is invalid: {temperature}"
            )

        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "overrideSetpoint", str(temperature)
        )
        # TYDOM owns the end of the override at the next schedule transition.
        await self.set_use_mode("OVERRIDE")

    async def cancel_boost(self) -> None:
        """Cancel the active Boost on an area-backed radiator thermostat."""
        if not self.is_area_trv:
            LOGGER.warning("Boost cancellation is not supported for %s", self.device_id)
            return

        await self._tydom_client.put_area_data_attributes(
            self.area_id,
            {"boost": "OFF"},
        )

    async def set_thermic_level(self, level):
        """Set the pilot-wire order directly (fil-pilote zones)."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "thermicLevel", level
        )

    @property
    def general_control_lock(self) -> str | None:
        """Return a known general Off/Absence lock, without guessing from a model."""
        home = getattr(self._tydom_client, "general_climate", None)
        reason = getattr(home, "lock_reason", None)
        if isinstance(reason, str) and reason in ("off", "absence"):
            return reason
        if isinstance(getattr(home, "mode", None), str):
            return None
        # Before the general resource arrives, local-mode profiles advertise
        # the same seasonal stop through their authorization register.
        if getattr(self, "authorization", None) == "STOP" and (
            self.uses_area_local_mode or self._is_writable("localMode")
        ):
            return "off"
        return None

    def validate_general_hvac_mode(self) -> None:
        """Reject zone requests locked by the installation's general mode."""
        if (reason := self.general_control_lock) is not None:
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError(
                translation_domain="deltadore_tydom",
                translation_key="general_hvac_stopped"
                if reason == "off"
                else "general_hvac_absence",
            )

    async def set_local_hvac_mode(self, mode: str) -> None:
        """Change only the zone; general HVAC commands belong to the gateway."""
        await self.set_local_mode(mode)

    async def set_local_mode(self, mode):
        """Set the local order without changing or bypassing the general mode."""
        self.validate_general_hvac_mode()
        if self.uses_area_local_mode:
            await self._tydom_client.put_area_data(self.area_id, "localMode", mode)
            return
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "localMode", mode
        )

    async def set_use_mode(self, mode):
        """Set the thermostat schedule/manual mode when TYDOM allows it."""
        if not self._supports_command_value("useMode", mode):
            LOGGER.error("Unsupported useMode %s for %s", mode, self.device_id)
            return
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "useMode", mode
        )

    async def set_fan_speed(self, speed) -> None:
        """Set a manual fan speed on a Naviclim (X3D) HVAC zone.

        Writes the numeric ``speed`` register (1..3 on a Naviclim). The value is
        validated against the device metadata first so an out-of-range speed is
        rejected before it reaches the Tydom box.
        """
        is_valid, error_msg = validate_value_with_metadata(self, "speed", speed)
        if not is_valid:
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError(
                error_msg or f"Vitesse de ventilation invalide: {speed}"
            )

        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "speed", speed
        )

    async def set_fan_auto(self) -> None:
        """Set automatic fan speed on a Naviclim (X3D) HVAC zone.

        Writes ``speedString`` = ``"AUTO"``; the box then drives the fan speed
        automatically and reports the numeric ``speed`` register as null.
        """
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "speedString", "AUTO"
        )


class TydomWindow(TydomDevice):
    """represents a window."""


class TydomInterrupter(TydomDevice):
    """Represent one button endpoint of a physical wall switch."""

    def __init__(
        self,
        tydom_client: TydomClient,
        uid: str,
        device_id: str,
        name: str,
        device_type: str,
        endpoint: str | None,
        metadata: dict | None,
        data: dict | None,
        interrupter_info: dict | None = None,
    ) -> None:
        """Initialise a wall-switch button endpoint."""
        super().__init__(
            tydom_client,
            uid,
            device_id,
            name,
            device_type,
            endpoint,
            metadata,
            data,
        )
        info = interrupter_info or {}
        self._physical_device_id = str(info.get("physical_device_id", device_id))
        self._association_group_id = info.get("group_id")
        self._interrupter_name = str(
            info.get("name", f"Wall switch {self._physical_device_id}")
        )
        self._interrupter_model = str(info.get("model", "Delta Dore wall switch"))
        self._button = info.get("button")
        self._configured_action = str(info.get("configured_action", "TOGGLE"))
        self._event_sequence = 0

    @property
    def physical_device_id(self) -> str:
        """Return the identifier shared by both wall-switch buttons."""
        return self._physical_device_id

    @property
    def association_group_id(self) -> str | None:
        """Return the dedicated related-endpoints group, when TYDOM provides it."""
        if self._association_group_id is None:
            return None
        return str(self._association_group_id)

    @property
    def interrupter_name(self) -> str:
        """Return the configured name of the physical wall switch."""
        return self._interrupter_name

    @property
    def interrupter_model(self) -> str:
        """Return the wall-switch model inferred from TYDOM configuration."""
        return self._interrupter_model

    @property
    def button(self) -> str | None:
        """Return the physical button represented by this endpoint."""
        return self._button

    @property
    def event_sequence(self) -> int:
        """Return a monotonically increasing sequence for fresh button actions."""
        return self._event_sequence

    async def update_device(self, device) -> None:
        """Record fresh switch actions before publishing the endpoint update."""
        action = getattr(device, "action", None)
        if action is not None and action != "IDLE":
            self._event_sequence += 1
        await super().update_device(device)


class TydomDoor(TydomDevice):
    """represents a door."""

    async def open(self) -> None:
        """Tell door to open."""
        await self._tydom_client.put_devices_data_validated(
            self._id, self._endpoint, "podPosition", "OPEN", device=self
        )

    async def close(self) -> None:
        """Tell door to close (unlocked)."""
        await self._tydom_client.put_devices_data_validated(
            self._id, self._endpoint, "podPosition", "CLOSE", device=self
        )

    async def lock(self) -> None:
        """Tell door to close and lock (KLINE doors only, no unlock)."""
        await self._tydom_client.put_devices_data_validated(
            self._id, self._endpoint, "podPosition", "LOCK", device=self
        )


@dataclass(frozen=True)
class TydomCoverCapabilities:
    """Commands and feedback exposed by a level-command cover receiver."""

    open: bool
    close: bool
    stop: bool
    toggle: bool
    set_position: bool


class TydomLevelCommandCover(TydomDevice):
    """Cover controlled through the Tydom levelCmd register."""

    @property
    def level_commands(self) -> frozenset[str]:
        """Return commands explicitly advertised by the gateway."""
        if not isinstance(self._metadata, dict):
            return frozenset()
        level_command = self._metadata.get("levelCmd")
        if not isinstance(level_command, dict):
            return frozenset()
        enum_values = level_command.get("enum_values")
        if not isinstance(enum_values, (list, tuple, set)):
            return frozenset()
        return frozenset(str(value) for value in enum_values)

    @property
    def cover_capabilities(self) -> TydomCoverCapabilities:
        """Return cover capabilities derived from gateway metadata."""
        commands = self.level_commands
        has_command_metadata = bool(commands)

        level_metadata = (
            self._metadata.get("level", {}) if isinstance(self._metadata, dict) else {}
        )
        permission = (
            str(level_metadata.get("permission", ""))
            if isinstance(level_metadata, dict)
            else ""
        )

        return TydomCoverCapabilities(
            # Preserve the historical open-only fallback when old gateways do
            # not describe levelCmd at all.
            open=not has_command_metadata or "ON" in commands,
            close="OFF" in commands,
            stop="STOP" in commands,
            toggle="TOGGLE" in commands,
            set_position=hasattr(self, "level") and "w" in permission.lower(),
        )

    @property
    def is_toggle_only(self) -> bool:
        """Return whether the receiver only offers a stateless movement pulse."""
        commands = self.level_commands
        return "TOGGLE" in commands and not commands.intersection({"ON", "OFF", "STOP"})

    def _command_for(self, preferred: str) -> str:
        """Return a command only when the receiver explicitly advertises it."""
        commands = self.level_commands
        if not commands or preferred in commands:
            return preferred
        raise ValueError(f"Device {self.device_id} does not support {preferred}")

    async def _send_level_command(self, command: str) -> None:
        """Send a capability-checked level command."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "levelCmd", command
        )

    async def open(self) -> None:
        """Open the cover when a directional command is available."""
        await self._send_level_command(self._command_for("ON"))

    async def close(self) -> None:
        """Close the cover when a directional command is available."""
        await self._send_level_command(self._command_for("OFF"))

    async def stop(self) -> None:
        """Stop the cover when the receiver advertises STOP."""
        await self._send_level_command(self._command_for("STOP"))

    async def toggle(self) -> None:
        """Pulse the receiver without deriving direction from cover state."""
        await self._send_level_command(self._command_for("TOGGLE"))


class TydomGate(TydomLevelCommandCover):
    """represents a gate."""


class TydomGarage(TydomLevelCommandCover):
    """represents a garage door."""

    async def set_level(self, level: int) -> None:
        """Set garage door to the given level."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "level", str(level)
        )


class TydomLight(TydomDevice):
    """represents a light."""

    _COLOR_XY_SCALE: ClassVar[int] = 65535
    # Largest colorXY the gateway accepts: x=y=1 packs to one above it.
    _COLOR_XY_MAX: ClassVar[int] = 4294967294
    _COLOR_MODE_NAMES: ClassVar[dict[str, str]] = {
        "TEMP. MIRED": "temp",
        "XY": "xy",
        "HUE_SAT": "xy",
    }

    def _permission(self, attribute: str) -> str:
        """Return an attribute's permission in lower case, empty when it has none."""
        if not isinstance(self._metadata, dict):
            return ""
        metadata = self._metadata.get(attribute)
        if not isinstance(metadata, dict):
            return ""
        return str(metadata.get("permission") or "").lower()

    def _is_writable(self, attribute: str) -> bool:
        """Return whether metadata explicitly marks an attribute writable."""
        return "w" in self._permission(attribute)

    def _positive_attribute(self, attribute: str) -> int | None:
        """Return a numeric data attribute, or None when missing or not positive."""
        try:
            value = int(float(getattr(self, attribute, None)))
        except (OverflowError, TypeError, ValueError):
            return None
        return value if value > 0 else None

    def _is_read_only(self, attribute: str) -> bool:
        """Return whether metadata explicitly marks an attribute read-only."""
        permission = self._permission(attribute)
        return "r" in permission and "w" not in permission

    @property
    def _supports_writable_brightness(self) -> bool:
        """Return whether the colour path may write level, as lighting a bulb does."""
        return self.supports_brightness and not self._is_read_only("level")

    @property
    def _has_on_command(self) -> bool:
        """Return whether levelCmd, unless read-only, advertises an explicit ON."""
        if not isinstance(self._metadata, dict) or self._is_read_only("levelCmd"):
            return False
        level_cmd = self._metadata.get("levelCmd")
        if not isinstance(level_cmd, dict):
            return False
        return "ON" in (level_cmd.get("enum_values") or ())

    def _fit_mired(self, mired: int) -> int | float:
        """Return the mired to write: inside the limits, on the metadata step."""
        metadata = self._metadata["miredTemperatureW"]

        def number(key: str, default: float) -> float:
            try:
                return float(metadata.get(key, default))
            except (TypeError, ValueError):
                return default

        base = number("min", 0)
        low, high = base, number("max", math.inf)
        limits = self.mired_limits
        if limits is not None:
            low, high = max(low, limits[0]), min(high, limits[1])
        if not low <= high:
            return mired
        fitted = min(high, max(low, float(mired)))
        step = number("step", 0)
        if 0 < step < math.inf:
            # The validator counts steps from the metadata minimum.
            fitted = base + round((fitted - base) / step) * step
            if fitted > high:
                fitted -= step
            elif fitted < low:
                fitted += step
        return int(fitted) if fitted.is_integer() else fitted

    @property
    def supports_color_xy(self) -> bool:
        """Return whether metadata exposes a writable xy colour and dimming."""
        return self._supports_writable_brightness and self._is_writable("colorXY")

    @property
    def supports_color_temp(self) -> bool:
        """Return whether metadata exposes a writable temperature, limits and dimming."""
        return (
            self._supports_writable_brightness
            and self._is_writable("miredTemperatureW")
            and "minMiredTemperatureW" in self._metadata
            and "maxMiredTemperatureW" in self._metadata
        )

    @property
    def color_xy(self) -> tuple[float, float] | None:
        """Return the decoded xy colour, high 16 bits x and low 16 bits y."""
        packed = self._positive_attribute("colorXY")
        if packed is None or packed > 0xFFFFFFFF:
            return None
        return (
            (packed >> 16) / self._COLOR_XY_SCALE,
            (packed & 0xFFFF) / self._COLOR_XY_SCALE,
        )

    @property
    def color_temp_mired(self) -> int | None:
        """Return the current colour temperature in mired."""
        return self._positive_attribute("miredTemperatureW")

    @property
    def mired_limits(self) -> tuple[int, int] | None:
        """Return this bulb's (coldest, warmest) mired, when it reports both."""
        minimum = self._positive_attribute("minMiredTemperatureW")
        maximum = self._positive_attribute("maxMiredTemperatureW")
        if minimum is None or maximum is None or minimum > maximum:
            return None
        return minimum, maximum

    @property
    def color_mode_name(self) -> str | None:
        """Return "temp" or "xy" from colorMode, or None when it is not known."""
        color_mode = getattr(self, "colorMode", None)
        if not isinstance(color_mode, str):
            return None
        return self._COLOR_MODE_NAMES.get(color_mode)

    @classmethod
    def _pack_color_xy(cls, xy: tuple[float, float]) -> int:
        """Pack an xy colour into the gateway's colorXY value."""
        x, y = (round(component * cls._COLOR_XY_SCALE) for component in xy)
        return min((x << 16) | y, cls._COLOR_XY_MAX)

    @property
    def supports_brightness(self) -> bool:
        """Return whether level metadata exposes intermediate light levels."""
        if not isinstance(self._metadata, dict):
            return False

        level_metadata = self._metadata.get("level")
        if not isinstance(level_metadata, dict):
            return False

        try:
            minimum = float(level_metadata.get("min", 0))
            maximum = float(level_metadata.get("max", 100))
            step = float(level_metadata["step"])
        except (KeyError, TypeError, ValueError):
            # Preserve brightness support for gateways that advertise level
            # without complete numeric constraints.
            return True

        return step > 0 and maximum - minimum > step

    def _remember_level(self, level: int) -> None:
        """Keep a written level on colour bulbs, whose next write depends on it."""
        if self.supports_color_xy or self.supports_color_temp:
            self.level = level

    def _remember_command(self, command: str) -> None:
        """Keep the level a levelCmd leaves; TOGGLE flips the cached state."""
        level = getattr(self, "level", None)
        if command == "TOGGLE":
            if level is not None:
                self._remember_level(0 if level else 100)
        elif command == "ON":
            # ON names no level; any lit value will do until a report.
            self._remember_level(level or 100)
        else:
            self._remember_level(0)

    async def _write_level(self, value: int | str) -> None:
        """Write level, unless metadata explicitly marks it read-only."""
        if self._is_read_only("level"):
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError("Le niveau de cet éclairage est en lecture seule")
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "level", str(value)
        )

    async def turn_on(self, brightness) -> None:
        """Turn on the light with specified brightness."""
        await self._send_on(brightness)
        self._tydom_client.add_poll_device_url_1s(
            f"/devices/{self._id}/endpoints/{self._endpoint}/data"
        )

    async def _send_on(self, brightness) -> None:
        """Send the writes that turn on the light, without queueing a poll."""
        # Validate brightness value with metadata
        if brightness is not None:
            is_valid, error_msg = validate_value_with_metadata(
                self, "level", brightness
            )
            if not is_valid:
                from homeassistant.exceptions import HomeAssistantError

                raise HomeAssistantError(
                    error_msg or f"Luminosité invalide: {brightness}"
                )
        """Tell light to turn on."""
        if brightness is None:
            command = "TOGGLE"
            if (
                self._metadata is not None
                and "levelCmd" in self._metadata
                and "enum_values" in self._metadata["levelCmd"]
            ):
                if "ON" in self._metadata["levelCmd"]["enum_values"]:
                    command = "ON"

                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, "levelCmd", command
                )
                self._remember_command(command)
            else:
                await self._write_level(100)
                self._remember_level(100)

        else:
            await self._write_level(brightness)
            self._remember_level(brightness)

    async def set_light_state(
        self,
        brightness: int | None = None,
        xy: tuple[float, float] | None = None,
        mired: int | None = None,
    ) -> None:
        """Turn on the light with an optional brightness and colour."""
        if xy is None and mired is None:
            await self.turn_on(brightness)
            return

        writes: list[tuple[str, int | float]] = []
        if xy is not None:
            writes.append(("colorXY", self._pack_color_xy(xy)))
        if mired is not None:
            writes.append(("miredTemperatureW", self._fit_mired(mired)))

        lit = bool(getattr(self, "level", None))

        # Validate first so a bad colour cannot leave a partial write.
        for attribute, value in writes:
            is_valid, error_msg = validate_value_with_metadata(self, attribute, value)
            if not is_valid:
                from homeassistant.exceptions import HomeAssistantError

                raise HomeAssistantError(
                    error_msg or f"Valeur invalide pour {attribute}: {value}"
                )

        try:
            # A lit bulb keeps its level. An off one is lit by ON, else by a
            # level: its cached level may be stale, and TOGGLE would turn it off.
            if brightness is not None or (not lit and self._has_on_command):
                await self._send_on(brightness)
            elif not lit:
                await self._write_level(100)
                self._remember_level(100)
            for attribute, value in writes:
                await self._tydom_client.put_devices_data(
                    self._id, self._endpoint, attribute, str(value)
                )
        finally:
            self._tydom_client.add_poll_device_url_1s(
                f"/devices/{self._id}/endpoints/{self._endpoint}/data"
            )

    async def turn_off(self) -> None:
        """Tell light to turn off."""

        command = "TOGGLE"
        if (
            self._metadata is not None
            and "levelCmd" in self._metadata
            and "enum_values" in self._metadata["levelCmd"]
        ):
            if "OFF" in self._metadata["levelCmd"]["enum_values"]:
                command = "OFF"

            await self._tydom_client.put_devices_data(
                self._id, self._endpoint, "levelCmd", command
            )
            self._remember_command(command)
        else:
            await self._write_level(0)
            self._remember_level(0)

        self._tydom_client.add_poll_device_url_1s(
            f"/devices/{self._id}/endpoints/{self._endpoint}/data"
        )


class TydomAlarm(TydomDevice):
    """represents an alarm."""

    def __init__(
        self, *args, command_metadata: dict[str, Any] | None = None, **kwargs
    ) -> None:
        """Initialise an alarm and its dashboard event cache."""
        super().__init__(*args, **kwargs)
        self._pending_events: list[dict[str, Any]] | None = None
        self._open_issues: list[dict[str, Any]] | None = None
        self._command_metadata = command_metadata or {}
        self._alarm_event_sequence = 0
        self._latest_alarm_actor: str | None = None
        self._latest_alarm_actor_type: str | None = None
        self._latest_alarm_event_target: str | None = None

    def _alarm_command_name(self, zone_id: str | None) -> str:
        """Return the command used by this alarm and zone selection."""
        if zone_id in (None, ""):
            return "alarmCmd"
        return "partCmd" if self.is_legacy_alarm() else "zoneCmd"

    def _supports_alarm_command_value(self, command: str, value: str) -> bool:
        """Return whether cmetadata explicitly advertises a command value."""
        metadata = self._command_metadata.get(command)
        if not isinstance(metadata, dict) or "w" not in metadata.get("permission", ""):
            return False
        for parameter in metadata.get("parameters", []):
            if parameter.get("name") == "value":
                return value in parameter.get("enum_values", [])
        return False

    @property
    def pending_events(self) -> list[dict[str, Any]] | None:
        """Return the most recently fetched unacknowledged events."""
        return self._pending_events

    def clear_pending_events(self) -> None:
        """Clear the local event cache after acknowledgement or a clear state."""
        self._pending_events = []

    @property
    def open_issues(self) -> list[dict[str, Any]] | None:
        """Return the latest products reported as blocking alarm arming."""
        return self._open_issues

    def clear_open_issues(self) -> None:
        """Clear the local cache once the central reports no open issue."""
        self._open_issues = []

    @staticmethod
    def _actor_from_alarm_event(
        event: dict[str, Any],
    ) -> tuple[str, str] | None:
        """Return the named actor and source carried by an alarm event."""
        access_code = event.get("accessCode") or {}
        actor = str(access_code.get("nameCustom") or "").strip()
        if actor:
            return actor, "access_code"

        product = event.get("product") or {}
        actor = str(product.get("nameCustom") or "").strip()
        if actor:
            return actor, "product"

        standard_name = str(product.get("nameStd") or "").strip()
        product_number = product.get("number")
        if standard_name and product_number is not None:
            return f"{standard_name} {product_number}", "product"
        actor = standard_name or str(product.get("typeLong") or "").strip()
        return (actor, "product") if actor else None

    @staticmethod
    def _alarm_event_target(event: dict[str, Any]) -> str | None:
        """Return the state targeted by a completed alarm event."""
        name = str(event.get("name") or "").strip().casefold()
        if name == "arret":
            return "disarmed"
        if name == "marchetotale":
            return "armed_away"
        if name.startswith("marche"):
            return "armed"
        return None

    @property
    def alarm_event_sequence(self) -> int:
        """Return a sequence incremented for each named arm/disarm event."""
        return self._alarm_event_sequence

    @property
    def latest_alarm_actor(self) -> str | None:
        """Return the actor from the newest spontaneous arm/disarm event."""
        return self._latest_alarm_actor

    @property
    def latest_alarm_actor_type(self) -> str | None:
        """Return the source type from the newest alarm actor event."""
        return self._latest_alarm_actor_type

    @property
    def latest_alarm_event_target(self) -> str | None:
        """Return the alarm state targeted by the newest actor event."""
        return self._latest_alarm_event_target

    async def update_device(self, device) -> None:
        """Capture spontaneous alarm actors before publishing the update."""
        event = getattr(device, "eventAlarm", None)
        target = self._alarm_event_target(event) if isinstance(event, dict) else None
        if target:
            actor_details = self._actor_from_alarm_event(event)
            if actor_details:
                self._latest_alarm_actor, self._latest_alarm_actor_type = actor_details
                self._latest_alarm_event_target = target
                self._alarm_event_sequence += 1
        await super().update_device(device)

    def is_legacy_alarm(self) -> bool:
        """Check if alarm is legacy."""
        if hasattr(self, "part1State"):
            return True
        return False

    @staticmethod
    def _parse_alarm_zones(value: Any) -> set[int]:
        """Return the configured comma-separated alarm zones."""
        if not value:
            return set()
        return {int(zone.strip()) for zone in str(value).split(",") if zone.strip()}

    def _supports_regular_alarm_command(self, value: str) -> bool:
        """Return whether a legacy alarm advertises a regular alarmCmd write."""
        if not self.is_legacy_alarm() or not isinstance(self._metadata, dict):
            return False

        command = self._metadata.get("alarmCmd")
        if (
            not isinstance(command, dict)
            or "w" not in str(command.get("permission", "")).lower()
        ):
            return False

        values = command.get("enum_values")
        return not isinstance(values, list) or value in values

    async def _send_alarm_mode(
        self,
        value: str,
        code: str | None,
        zones: str | None,
    ) -> bool:
        """Select regular data or cdata from the alarm's advertised capability."""
        if zones in (None, "") and self._supports_regular_alarm_command(value):
            await self._tydom_client.put_devices_data(
                self._id,
                self._endpoint,
                "alarmCmd",
                value,
            )
            return True

        return await self._tydom_client.put_alarm_cdata(
            self._id,
            self._endpoint,
            code,
            value,
            zones,
            self.is_legacy_alarm(),
        )

    def _active_alarm_zones(self) -> set[int]:
        """Return the zones currently reported as armed by the central unit."""
        if getattr(self, "alarmMode", None) == "OFF":
            return set()
        return {
            zone
            for zone in range(1, 9)
            if getattr(self, f"part{zone}State", "OFF") == "ON"
            or getattr(self, f"zone{zone}State", "OFF") == "ON"
        }

    async def _set_alarm_profile(self, code: str | None, configured_zones: Any) -> bool:
        """Transition to one configured profile without globally disarming."""
        target_zones = self._parse_alarm_zones(configured_zones)
        legacy = self.is_legacy_alarm()

        # An empty profile retains the existing global alarmCmd behaviour. It
        # means "all zones" on installations which do not configure explicit
        # Away/Home/Night zone lists, rather than an empty desired zone set.
        if not target_zones:
            return await self._send_alarm_mode("ON", code, configured_zones)

        active_zones = self._active_alarm_zones()
        zones_to_enable = target_zones - active_zones
        zones_to_disable = active_zones - target_zones

        # Extend protection before removing surplus coverage so zones shared
        # by both profiles remain armed throughout the transition.
        confirmed = True
        if zones_to_enable:
            confirmed = await self._tydom_client.put_alarm_cdata(
                self._id,
                self._endpoint,
                code,
                "ON",
                ",".join(str(zone) for zone in sorted(zones_to_enable)),
                legacy,
            )
        if zones_to_disable:
            confirmed = (
                await self._tydom_client.put_alarm_cdata(
                    self._id,
                    self._endpoint,
                    code,
                    "OFF",
                    ",".join(str(zone) for zone in sorted(zones_to_disable)),
                    legacy,
                )
                and confirmed
            )
        return confirmed

    def get_alarm_mode_from_zones(self) -> str | None:
        """Identify the configured alarm mode from the active zones."""
        active_zones = self._active_alarm_zones()

        configured_modes = (
            ("night", self._parse_alarm_zones(self._tydom_client._zone_night)),
            ("home", self._parse_alarm_zones(self._tydom_client._zone_home)),
            ("away", self._parse_alarm_zones(self._tydom_client._zone_away)),
        )

        for mode, configured_zones in configured_modes:
            if configured_zones and configured_zones == active_zones:
                return mode

        return None

    async def alarm_disarm(self, code) -> bool:
        """Disarm alarm."""
        return await self._send_alarm_mode("OFF", code, None)
        # self._tydom_client.add_poll_device_url_1s(f"/devices/{self._id}/endpoints/{self._endpoint}/cdata")

    async def alarm_arm_away(self, code=None) -> bool:
        """Arm away alarm."""
        return await self._set_alarm_profile(code, self._tydom_client._zone_away)
        # self._tydom_client.add_poll_device_url_1s(f"/devices/{self._id}/endpoints/{self._endpoint}/cdata")

    async def alarm_arm_home(self, code=None) -> bool:
        """Arm home alarm."""
        return await self._set_alarm_profile(code, self._tydom_client._zone_home)
        # self._tydom_client.add_poll_device_url_1s(f"/devices/{self._id}/endpoints/{self._endpoint}/cdata")

    async def alarm_arm_night(self, code=None) -> bool:
        """Arm night alarm."""
        return await self._set_alarm_profile(code, self._tydom_client._zone_night)

    async def force_arm(self, mode: str, code: str) -> None:
        """Explicitly force arming in one configured Home Assistant mode."""
        zones_by_mode = {
            "away": self._tydom_client._zone_away,
            "home": self._tydom_client._zone_home,
            "night": self._tydom_client._zone_night,
        }
        if mode not in zones_by_mode:
            raise ValueError(f"Unsupported force-arm mode: {mode}")

        zone_id = zones_by_mode[mode]
        command = self._alarm_command_name(zone_id)
        if not self._supports_alarm_command_value(command, "FORCED_ON"):
            raise ValueError(f"The gateway does not advertise FORCED_ON for {command}")

        await self._tydom_client.put_alarm_cdata(
            self._id,
            self._endpoint,
            code,
            "FORCED_ON",
            zone_id,
            self.is_legacy_alarm(),
        )

    async def alarm_trigger(self, code=None) -> None:
        """Trigger the alarm.

        This will trigger a SOS alarm for 90 seconds.
        """
        await self._send_alarm_mode("PANIC", code, None)

    async def acknowledge_events(self, code=None) -> None:
        """Acknowledge alarm events without blocking on unsupported history."""
        await self._tydom_client.put_ackevents_cdata(self._id, self._endpoint, code)
        # The central unit publishes ``unackedEvent`` after a successful
        # acknowledgement.  Some TYDOM2 gateways never answer the optional
        # history endpoint; querying it here turned a completed action into a
        # 60-second Home Assistant failure.

    _KEPT_KEYS: ClassVar = {
        "": {"name", "date", "zones", "accessCode", "product"},
        "product": {"nameCustom", "nameStd", "number", "typeLong"},
        "accessCode": {
            "nameCustom",
        },
    }

    def _format_alarm_event(self, event: Any, key: str = "") -> Any:
        """Format raw event."""
        if isinstance(event, dict):
            keys_list = self._KEPT_KEYS.get(key, set(event))
            return {
                k: self._format_alarm_event(v, k)
                for k, v in event.items()
                if k in keys_list
            }
        elif isinstance(event, list):
            return [self._format_alarm_event(i, key) for i in event]
        else:
            return event

    async def get_events(
        self,
        event_type: str | None,
        *,
        timeout: float | None = None,
        log_timeout: bool = True,
    ) -> list[dict[str, Any]]:
        """Get alarm events."""
        if self._endpoint is None:
            LOGGER.error("Cannot get events: endpoint is None for device %s", self._id)
            return []
        kwargs: dict[str, Any] = {"log_timeout": log_timeout}
        if timeout is not None:
            kwargs["timeout"] = timeout
        events = await self._tydom_client.get_historic_cdata(
            self._id, self._endpoint, event_type, **kwargs
        )

        LOGGER.debug("Raw messages: %s", events)
        # Raw message struct: {
        #   "name":"histo",
        #   "parameters":{"type":"<event_type>","nbElem":10,"indexStart":0},
        #   "values":{"step":0,"nbElemTot":1,"index":0,"event":{...}}
        # }
        formatted_events = [
            self._format_alarm_event(m["values"]["event"])
            for m in (events or [])
            if m.get("values", {}).get("event") is not None
        ]
        if event_type == "UNACKED_EVENTS":
            self._pending_events = formatted_events
            await self.publish_updates()
        return formatted_events

    async def get_open_issues(
        self,
        *,
        timeout: float | None = None,
        log_timeout: bool = True,
    ) -> list[dict[str, Any]]:
        """Return products currently preventing the alarm from being armed.

        ``OPEN_ISSUES`` is the same history view used by the official TYDOM
        application.  It is intentionally not inferred from local HA sensors:
        the alarm central remains the authority for an arming refusal.
        """
        if self._endpoint is None:
            LOGGER.error(
                "Cannot get open issues: endpoint is None for device %s", self._id
            )
            return []
        # CS8000 advertises a maximum of 50 history records.  Requesting more
        # can yield an ``error detected`` cdata reply on some firmware.
        kwargs: dict[str, Any] = {"nbElement": 50, "log_timeout": log_timeout}
        if timeout is not None:
            kwargs["timeout"] = timeout
        messages = await self._tydom_client.get_historic_cdata(
            self._id, self._endpoint, "OPEN_ISSUES", **kwargs
        )
        if any(
            isinstance(message, dict)
            and (message.get("values") or {}).get("error") is not None
            for message in messages or []
        ):
            # A refusal may be published before the central commits its
            # associated OPEN_ISSUES history record. Do not turn that
            # temporary error response into a misleading empty issue list.
            raise TydomOpenIssuesNotReadyError(
                "The central has not yet recorded OPEN_ISSUES"
            )
        issues = []
        for message in messages or []:
            values = message.get("values", {}) if isinstance(message, dict) else {}
            product = values.get("product")
            if not isinstance(product, dict):
                continue
            issue = {
                key: value
                for key, value in {
                    "id": product.get("id"),
                    "name": product.get("nameCustom") or product.get("nameStd"),
                    "name_custom": product.get("nameCustom"),
                    "name_standard": product.get("nameStd"),
                    "number": product.get("number"),
                    "type_short": product.get("typeShort"),
                    "type_long": product.get("typeLong"),
                    "zone": product.get("zone"),
                    "defects": values.get("defects"),
                    "error": values.get("error"),
                }.items()
                if value is not None
            }
            issues.append(issue)
        self._open_issues = issues
        await self.publish_updates()
        return issues

    PRODUCT_DEFECT_HISTORY_TYPES: ClassVar[tuple[str, ...]] = (
        "CURRENT_DEFECTS",
        "AUTOPROTECTION",
        "INACTIVE_PRODUCTS",
    )

    async def get_product_defects(
        self,
        defect_type: str = "CURRENT_DEFECTS",
        *,
        timeout: float | None = None,
        log_timeout: bool = True,
    ) -> list[dict[str, Any]]:
        """Return per-product records of a CS8000 defect history view.

        The record layout of these views is not documented. Product metadata
        is normalised like OPEN_ISSUES and every other value is kept under
        ``details`` so the real layout stays visible.
        """
        if defect_type not in self.PRODUCT_DEFECT_HISTORY_TYPES:
            raise ValueError(f"Unsupported alarm defect history type: {defect_type}")
        if self._endpoint is None:
            raise TydomProductDefectsError(
                f"Cannot get product defects: alarm device {self._id} has no endpoint"
            )
        messages: list[dict[str, Any]] = []
        total: int | None = None
        received = 0
        seen_indexes: set[int] = set()
        unindexed = False
        # The CS 8000 TYXAL+ accepts at most 50 products, so one page normally
        # holds the whole list. nbElemTot is still honoured so that a longer
        # list is read page by page instead of being silently truncated.
        while True:
            kwargs: dict[str, Any] = {"nbElement": 50, "log_timeout": log_timeout}
            if received:
                kwargs["indexStart"] = received
            if timeout is not None:
                kwargs["timeout"] = timeout
            page = await self._tydom_client.get_historic_cdata(
                self._id, self._endpoint, defect_type, **kwargs
            )
            LOGGER.debug("Raw %s messages: %s", defect_type, page)
            if page is None:
                raise TydomProductDefectsError(
                    f"No reply from the alarm central to {defect_type}"
                )
            page_records = 0
            for message in page:
                if not isinstance(message, dict) or message.get("EOR", False):
                    continue
                values = message.get("values")
                if isinstance(values, dict):
                    index = values.get("index")
                    if isinstance(index, int):
                        # A repeated page must not count as progress.
                        if index in seen_indexes:
                            continue
                        seen_indexes.add(index)
                    else:
                        unindexed = True
                    page_records += 1
                    if isinstance(values.get("nbElemTot"), int):
                        total = max(total or 0, values["nbElemTot"])
                messages.append(message)
            received += page_records
            if total is None:
                break
            if received >= total:
                if not unindexed and seen_indexes != set(range(total)):
                    raise TydomProductDefectsError(
                        f"Incomplete {defect_type} list: indexes "
                        f"{sorted(set(range(total)) - seen_indexes)} missing"
                    )
                break
            if page_records == 0:
                raise TydomProductDefectsError(
                    f"Incomplete {defect_type} list: {received} of {total} records"
                )
        records: list[dict[str, Any]] = []
        for message in messages:
            values = message.get("values")
            if not isinstance(values, dict):
                continue
            # Une éventuelle erreur de la centrale reste visible dans details :
            # on ne sait pas encore si une liste vide est signalée par une erreur.
            product = values.get("product")
            record: dict[str, Any] = {}
            if isinstance(product, dict):
                record = {
                    key: value
                    for key, value in {
                        "id": product.get("id"),
                        "name": product.get("nameCustom") or product.get("nameStd"),
                        "name_custom": product.get("nameCustom"),
                        "name_standard": product.get("nameStd"),
                        "number": product.get("number"),
                        "type_short": product.get("typeShort"),
                        "type_long": product.get("typeLong"),
                        "zone": product.get("zone"),
                    }.items()
                    if value is not None
                }
            # Champs de pagination du flux histo : sans intérêt pour l'utilisateur.
            details = {
                key: value
                for key, value in values.items()
                if key not in ("product", "step", "index", "nbElemTot")
            }
            if not record and not details:
                continue
            if details:
                record["details"] = details
            records.append(record)
        return records

    def _require_endpoint(self) -> str:
        """Return the alarm endpoint or fail before building a request."""
        if self._endpoint is None:
            raise ValueError(f"Alarm device {self._id} has no endpoint")
        return self._endpoint

    async def get_alarm_products(self) -> dict[str, list[dict[str, Any]]]:
        """Return the TYXAL product inventory and configured zones."""
        messages = await self._tydom_client.get_alarm_products_cdata(
            self._id, self._require_endpoint()
        )
        label_values = (messages.get("label") or {}).get("values") or {}
        info_values = (messages.get("productInfo") or {}).get("values") or {}

        technical_products = {
            product.get("id"): product
            for product in info_values.get("products", [])
            if isinstance(product, dict) and product.get("id") is not None
        }
        products = []
        for product in label_values.get("products", []):
            if not isinstance(product, dict) or product.get("id") is None:
                continue
            technical = technical_products.get(product["id"], {})
            products.append(
                {
                    key: value
                    for key, value in {
                        "id": product["id"],
                        "name_custom": product.get("nameCustom"),
                        "name_standard": product.get("nameStd"),
                        "number": product.get("number"),
                        "type_short": product.get("typeShort"),
                        "type_long": product.get("typeLong"),
                        "zone": product.get("zone"),
                        "uuid": technical.get("uuid"),
                        "battery_level": technical.get("batteryLevel"),
                    }.items()
                    if value is not None
                }
            )

        zones = [
            {
                key: value
                for key, value in {
                    "id": zone.get("id"),
                    "name_custom": zone.get("nameCustom"),
                    "name_standard": zone.get("nameStd"),
                    "number": zone.get("number"),
                }.items()
                if value is not None
            }
            for zone in label_values.get("zones", [])
            if isinstance(zone, dict) and zone.get("id") is not None
        ]
        return {"zones": zones, "products": products}

    async def get_alarm_product_configuration(
        self, code: str, product_id: int
    ) -> dict[str, Any]:
        """Return only the safe, common settings of one TYXAL product."""
        message = await self._tydom_client.get_alarm_product_configuration_cdata(
            self._id, self._require_endpoint(), code, product_id
        )
        if message is None:
            raise ValueError("The CS8000 returned no product configuration")
        values = message.get("values") or {}
        common = values.get("common") or {}
        response: dict[str, Any] = {"id": values.get("id", product_id)}
        if common.get("inactive") is not None:
            response["active"] = not common["inactive"]
        if common.get("zone") is not None:
            response["zone"] = common["zone"]
        if common.get("autoProtectActive") is not None:
            response["auto_protect_active"] = common["autoProtectActive"]
        return response

    async def configure_alarm_product(
        self,
        code: str,
        product_id: int,
        *,
        active: bool | None = None,
        zone: int | None = None,
    ) -> None:
        """Enable, disable or reassign one TYXAL product."""
        endpoint = self._require_endpoint()
        if active is not None:
            await self._tydom_client.put_alarm_product_active_cdata(
                self._id, endpoint, code, product_id, active
            )
        if zone is not None:
            await self._tydom_client.put_alarm_product_configuration_cdata(
                self._id, endpoint, code, product_id, zone=zone
            )

    async def enter_alarm_maintenance(self, code: str) -> None:
        """Put the TYXAL central unit into maintenance mode."""
        endpoint = self._require_endpoint()
        await self._tydom_client.put_alarm_remote_control_cdata(
            self._id, endpoint, code, "lock"
        )
        try:
            await self._tydom_client.put_alarm_mode_cdata(
                self._id, endpoint, code, "MAINTENANCE"
            )
        except Exception:
            await self._tydom_client.put_alarm_remote_control_cdata(
                self._id, endpoint, code, "unlock"
            )
            raise

    async def exit_alarm_maintenance(self, code: str) -> None:
        """Take the TYXAL central unit out of maintenance mode."""
        endpoint = self._require_endpoint()
        try:
            await self._tydom_client.put_alarm_mode_cdata(
                self._id, endpoint, code, "OFF"
            )
        finally:
            await self._tydom_client.put_alarm_remote_control_cdata(
                self._id, endpoint, code, "unlock"
            )

    async def rename_alarm_zone(self, code: str, zone_id: int, name: str) -> None:
        """Rename one TYXAL zone."""
        await self._tydom_client.put_alarm_zone_label_cdata(
            self._id, self._require_endpoint(), code, zone_id, name
        )


class TydomWeather(TydomDevice):
    """Represents a weather sensor."""


class TydomWater(TydomDevice):
    """Represents a water leak sensor."""


class TydomThermo(TydomDevice):
    """Represents a thermometer."""


class TydomSun(TydomDevice):
    """Represents a Tysense Sun irradiance sensor."""


class TydomPlug(TydomDevice):
    """Represents a generic third-party smart plug (e.g. Zigbee Philips Hue plug).

    These devices report their state via a ``plugCmd`` attribute (ON/OFF)
    instead of the more common ``on``/``level``/``state`` attributes used by
    native Delta Dore devices, so they need dedicated handling.
    """

    @property
    def on(self) -> bool:
        """Return True if the plug is currently on."""
        return getattr(self, "plugCmd", None) == "ON"

    async def turn_on(self) -> None:
        """Turn the plug on."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "plugCmd", "ON"
        )

    async def turn_off(self) -> None:
        """Turn the plug off."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "plugCmd", "OFF"
        )


class TydomSwitch(TydomDevice):
    """Represent a binary TYXIA output configured under the 'others' usage."""

    @property
    def productName(self) -> str:
        """Return the model inferred from the binary series-4900 profile."""
        return getattr(self, "_product_name", "TYXIA 4910")

    @productName.setter
    def productName(self, value: str) -> None:
        """Retain a model explicitly supplied by TYDOM."""
        self._product_name = value

    async def turn_on(self) -> None:
        """Turn the binary output on."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "levelCmd", "ON"
        )
        self._schedule_state_refresh()

    async def turn_off(self) -> None:
        """Turn the binary output off."""
        await self._tydom_client.put_devices_data(
            self._id, self._endpoint, "levelCmd", "OFF"
        )
        self._schedule_state_refresh()

    def _schedule_state_refresh(self) -> None:
        """Poll the regular data endpoint after a command."""
        self._tydom_client.add_poll_device_url_1s(
            f"/devices/{self._id}/endpoints/{self._endpoint}/data"
        )


class TydomScene(TydomDevice):
    """Represents a scene/scenario."""

    def __init__(
        self,
        tydom_client: TydomClient,
        uid: str,
        device_id: str,
        name: str,
        device_type: str,
        endpoint: str | None,
        metadata: dict | None,
        data: dict | None,
    ):
        """Initialize a TydomScene with special handling for epAct and grpAct."""
        # Stocker epAct et grpAct comme attributs privés pour éviter l'exposition automatique
        if data is not None:
            # Faire une copie pour ne pas modifier le dictionnaire original
            data_copy = data.copy()
            grp_act = data_copy.pop("grpAct", None)
            ep_act = data_copy.pop("epAct", None)
            super().__init__(
                tydom_client,
                uid,
                device_id,
                name,
                device_type,
                endpoint,
                metadata,
                data_copy,
            )
            # Stocker comme attributs privés (commençant par _)
            if grp_act is not None:
                self._grp_act = grp_act
            if ep_act is not None:
                self._ep_act = ep_act
        else:
            super().__init__(
                tydom_client,
                uid,
                device_id,
                name,
                device_type,
                endpoint,
                metadata,
                data,
            )

    @property
    def grpAct(self):
        """Get grpAct as a property to maintain compatibility."""
        return getattr(self, "_grp_act", None)

    @property
    def epAct(self):
        """Get epAct as a property to maintain compatibility."""
        return getattr(self, "_ep_act", None)

    async def activate(self) -> None:
        """Activate the scene.

        Raises:
            Exception: If activation fails, with detailed error information.

        """
        scene_id = getattr(self, "scene_id", None) or self._id
        scene_name = getattr(self, "device_name", "Unknown")

        LOGGER.info(
            "Activating scene: id=%s, name=%s, device_id=%s",
            scene_id,
            scene_name,
            self.device_id,
        )

        try:
            # Scenarios are activated via PUT /scenarios/{id}
            await self._tydom_client.activate_scenario(scene_id)
            LOGGER.debug(
                "Scene activation request sent successfully: id=%s, name=%s",
                scene_id,
                scene_name,
            )
        except Exception as e:
            LOGGER.error(
                "Failed to activate scene: id=%s, name=%s, device_id=%s, error=%s",
                scene_id,
                scene_name,
                self.device_id,
                e,
                exc_info=True,
            )
            # Re-raise to allow Home Assistant to handle the error
            raise


class TydomGroup(TydomDevice):
    """Represents a Tydom group."""

    def __init__(
        self,
        tydom_client: TydomClient,
        group_id: str,
        name: str,
        device_ids: list[str],
        usage: str | None = None,
    ):
        """Initialize a TydomGroup."""
        super().__init__(
            tydom_client=tydom_client,
            uid=group_id,
            device_id=group_id,
            name=name,
            device_type="group",
            endpoint=None,
            metadata=None,
            data=None,
        )
        self.group_id = group_id
        self.device_ids = device_ids
        self.group_usage = usage  # Store usage for translation key
        # Note: device_name is already set by parent class TydomDevice via the 'name' parameter

    @property
    def device_id(self) -> str:
        """Return the group ID as device_id."""
        return self.group_id

    async def activate_scenario(self, scenario_id: str) -> None:
        """Activate a scenario on this group.

        Args:
            scenario_id: The scenario ID to activate

        Raises:
            Exception: If the activation request fails

        """
        LOGGER.debug("Activating scenario %s on group %s", scenario_id, self.group_id)
        try:
            # Use the same activate_scenario method from tydom_client
            # Scenarios are global, so we can activate them directly
            await self._tydom_client.activate_scenario(scenario_id)
            LOGGER.debug(
                "Scenario %s activated on group %s", scenario_id, self.group_id
            )
        except Exception as e:
            LOGGER.error(
                "Failed to activate scenario %s on group %s: %s",
                scenario_id,
                self.group_id,
                e,
                exc_info=True,
            )
            raise


class TydomMoment(TydomDevice):
    """Represents a Tydom moment/program."""

    def __init__(
        self,
        tydom_client: TydomClient,
        moment_id: str,
        name: str,
        moment_data: dict,
    ):
        """Initialize a TydomMoment.

        Args:
            tydom_client: Tydom client instance
            moment_id: Moment ID
            name: Moment name
            moment_data: Moment data dict from /moments/file

        """
        super().__init__(
            tydom_client=tydom_client,
            uid=moment_id,
            device_id=moment_id,
            name=name,
            device_type="moment",
            endpoint=None,
            metadata=None,
            data=moment_data,
        )
        self.moment_id = moment_id
        self.device_name = name
        self.moment_data = moment_data
        # Extract suspend info
        self.suspend = moment_data.get("suspend", {})
        self.suspend_to = (
            self.suspend.get("to", -1) if isinstance(self.suspend, dict) else -1
        )

    @property
    def device_id(self) -> str:
        """Return the moment ID as device_id."""
        return self.moment_id

    @property
    def is_suspended(self) -> bool:
        """Check if the moment is suspended."""
        # If suspend_to is -1, it means suspended indefinitely
        # If suspend_to is a timestamp, it means suspended until that time
        return self.suspend_to != 0

    async def suspend_moment(self, suspend: bool, suspend_to: int = -1) -> None:
        """Suspend or resume a moment.

        Args:
            suspend: True to suspend, False to resume
            suspend_to: Timestamp until which to suspend (-1 for indefinite)

        Raises:
            TydomClientApiClientCommunicationError: If the request fails

        """
        # Calculer suspend_to : 0 pour reprendre, -1 ou timestamp pour suspendre
        if not suspend:
            suspend_to = 0

        LOGGER.debug(
            "Suspending moment %s: suspend=%s, suspend_to=%s",
            self.moment_id,
            suspend,
            suspend_to,
        )

        try:
            await self._tydom_client.suspend_moment(self.moment_id, suspend_to)
            # Mettre à jour l'état local après succès
            self.suspend_to = suspend_to
            if hasattr(self, "suspend"):
                self.suspend = {"to": suspend_to}
            LOGGER.debug(
                "Moment %s state updated: suspend_to=%s",
                self.moment_id,
                suspend_to,
            )
        except Exception as e:
            LOGGER.error(
                "Failed to suspend moment %s: %s",
                self.moment_id,
                e,
                exc_info=True,
            )
            raise
