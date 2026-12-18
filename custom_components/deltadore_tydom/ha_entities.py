"""Home assistant entites."""

from typing import Any
from collections.abc import Awaitable, Callable
import asyncio
from contextlib import suppress
import inspect
import math
import unicodedata
from datetime import datetime

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    FAN_AUTO,
    HVACAction,
    HVACMode,
    PRESET_AWAY,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_NONE,
)
from homeassistant.const import (
    ATTR_TEMPERATURE,
    UnitOfTemperature,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfElectricCurrent,
    EntityCategory,
    PERCENTAGE,
)
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.components.cover import (
    ATTR_POSITION,
    ATTR_TILT_POSITION,
    CoverEntity,
    CoverDeviceClass,
    CoverEntityFeature,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorStateClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_XY_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.components.update import (
    UpdateEntity,
    UpdateEntityFeature,
    UpdateDeviceClass,
)
from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    CodeFormat,
)
from homeassistant.util.percentage import (
    percentage_to_ranged_value,
    ranged_value_to_percentage,
)
from homeassistant.util.color import (
    color_temperature_kelvin_to_mired,
    color_temperature_mired_to_kelvin,
)
from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)

from homeassistant.components.weather import (
    WeatherEntity,
    ATTR_CONDITION_CLEAR_NIGHT,
    ATTR_CONDITION_CLOUDY,
    ATTR_CONDITION_FOG,
    ATTR_CONDITION_LIGHTNING,
    ATTR_CONDITION_POURING,
    ATTR_CONDITION_RAINY,
    ATTR_CONDITION_SNOWY,
    ATTR_CONDITION_SUNNY,
)
from homeassistant.components.scene import Scene
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.text import TextEntity, TextEntityDescription, TextMode
from homeassistant.components.event import EventDeviceClass, EventEntity
from .entity_names import set_entity_name
from .climate_commands import ClimateCommandTracker
from .tydom.tydom_devices import (
    Tydom,
    TydomDevice,
    TydomEnergy,
    TydomShutter,
    TydomSmoke,
    TydomBoiler,
    TydomWindow,
    TydomDoor,
    TydomGate,
    TydomGarage,
    TydomLight,
    TydomAlarm,
    TydomWeather,
    TydomWater,
    TydomThermo,
    TydomSun,
    TydomScene,
    TydomGroup,
    TydomMoment,
    TydomRemoteControl,
    TydomInterrupter,
    TydomAlarmCommandError,
    TydomOpenIssuesNotReadyError,
    TydomProductDefectsError,
    get_twc_scene_action,
    is_tywell_control_type,
)

from .const import (
    DOMAIN,
    LOGGER,
    TYDOM_UNIT_TO_HA_UNIT,
    get_naviclim_fan_mode,
    get_naviclim_fan_modes,
)
from .tydom.MessageHandler import device_name, groups_data
from .official_association_tutorials import get_association_illustration_data_url

ASSOCIATION_GUIDE_EVENT = f"{DOMAIN}_association_guide"


_BINARY_TRUE_VALUES = frozenset({"1", "on", "true", "yes"})
_BINARY_FALSE_VALUES = frozenset({"0", "off", "false", "no"})
_PROBLEM_ATTRIBUTE_MARKERS = ("defect", "empty", "intrusion")
_BINARY_OPEN_STATES = frozenset({"LOCKED", "UNLOCKED"})
_AUTOMATIC_ALARM_HISTORY_TIMEOUT = 10.0
_REFUSED_ARMING_SETTLE_DELAY = 2.0
_UNCONFIRMED_ARMING_SETTLE_DELAY = 6.0
_OPEN_ISSUES_RETRY_DELAY = 2.0


def normalize_binary_state(value: Any, *, allow_numeric: bool = False) -> bool | None:
    """Convert values used by TYDOM for binary states to a HA boolean.

    A BinarySensorEntity must only expose a boolean (or ``None`` for an unknown
    state).  In particular, returning an unnormalised ``"ON"``/``"OFF"`` value
    makes Home Assistant publish a non-standard state.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _BINARY_TRUE_VALUES:
            return True
        if normalized in _BINARY_FALSE_VALUES:
            return False
    if allow_numeric and isinstance(value, int) and value in (0, 1):
        return bool(value)
    return None


def is_problem_attribute(attribute: str) -> bool:
    """Return whether a binary attribute denotes a reported problem."""
    normalized = attribute.casefold()
    return any(marker in normalized for marker in _PROBLEM_ATTRIBUTE_MARKERS)


def get_consumed_opening_attrs(device: Any) -> set[str]:
    """Return raw attributes already represented by an opening entity.

    ``intrusionDetect`` is a boolean alias of the primary open/closed state.
    ``openState`` is also redundant when metadata advertises only LOCKED and
    UNLOCKED, but must remain available when it distinguishes richer states
    such as a French window opened normally or in hopper mode.
    """
    consumed = {"intrusionDetect"}
    metadata = getattr(device, "_metadata", None)
    open_state_metadata = (
        metadata.get("openState") if isinstance(metadata, dict) else None
    )
    enum_values = (
        open_state_metadata.get("enum_values")
        if isinstance(open_state_metadata, dict)
        else None
    )
    if (
        isinstance(enum_values, (list, tuple, set))
        and bool(enum_values)
        and set(enum_values).issubset(_BINARY_OPEN_STATES)
    ):
        consumed.add("openState")
    return consumed


def is_binary_attribute(
    device: TydomDevice,
    attribute: str,
    value: Any,
    device_class: Any = None,
) -> bool:
    """Return whether an attribute is known to have only two possible states.

    A current value of ``"off"`` is not enough: a TYDOM enum may also expose
    ``1``, ``2`` and ``3``. Textual values are therefore considered binary only
    when the device metadata advertises an enum entirely made of binary values,
    or when the integration explicitly assigns a binary device class.
    """
    if isinstance(value, bool):
        return True

    if isinstance(device_class, BinarySensorDeviceClass):
        return normalize_binary_state(value, allow_numeric=True) is not None

    metadata = getattr(device, "_metadata", None)
    attribute_metadata = metadata.get(attribute) if isinstance(metadata, dict) else None
    enum_values = (
        attribute_metadata.get("enum_values")
        if isinstance(attribute_metadata, dict)
        else None
    )
    return (
        isinstance(enum_values, (list, tuple, set))
        and bool(enum_values)
        and all(
            normalize_binary_state(enum_value, allow_numeric=True) is not None
            for enum_value in enum_values
        )
        and normalize_binary_state(value, allow_numeric=True) is not None
    )


def _get_hub_for_tydom_device(hass: Any, device: Any):
    """Return the hub that owns one device, even with several gateways."""
    if hass is None:
        return None
    hubs = getattr(hass, "data", {}).get(DOMAIN, {})
    device_client = getattr(device, "_tydom_client", None)
    for hub in hubs.values():
        if getattr(hub, "_tydom_client", None) is device_client:
            return hub
        if any(
            candidate is device for candidate in getattr(hub, "devices", {}).values()
        ):
            return hub
    return None


def _get_entity_registry_api():
    """Import the entity registry only when generic sensor restoration needs it."""
    from homeassistant.helpers import entity_registry

    return entity_registry


class HAEntity:
    """Generic abstract HA entity."""

    sensor_classes: dict[str, Any] = {}
    state_classes: dict[str, Any] = {}
    units: dict[str, Any] = {}
    filtered_attrs: list[str] = []
    consumed_attrs: frozenset[str] = frozenset()
    _device: Any = None
    _registered_sensors: list[str]
    hass: Any = None

    def _get_hub(self):
        """Return the hub that owns this entity's TYDOM device."""
        return _get_hub_for_tydom_device(self.hass, self._device)

    def _get_tydom_gateway_device_id(self) -> str | None:
        """Get the Tydom gateway device_id to use as via_device_id."""
        hub_instance = self._get_hub()
        if hub_instance is None:
            return None
        # Look for the Tydom gateway device in hub devices
        if hasattr(hub_instance, "devices"):
            for _device_id, device in hub_instance.devices.items():
                if isinstance(device, Tydom):
                    return device.device_id
        # Also check ha_devices
        if hasattr(hub_instance, "ha_devices"):
            for _device_id, ha_device in hub_instance.ha_devices.items():
                if isinstance(ha_device, HATydom):
                    return ha_device._device.device_id
        return None

    def _enrich_device_info(self, info: DeviceInfo) -> DeviceInfo:
        """Enrich device info with a parent link to the gateway.

        Note: If area information becomes available from Tydom API
        (via /areas/data endpoint), we could add 'suggested_area' to DeviceInfo
        to automatically suggest areas for devices. This would improve
        device organization in Home Assistant's Area Registry.
        See: https://developers.home-assistant.io/docs/area_registry_index
        """
        if info.get("via_device_id") is not None:
            return info

        gateway_device_id = self._get_tydom_gateway_device_id()
        if gateway_device_id is not None and self._device is not None:
            if gateway_device_id != self._device.device_id:
                if gateway_registry_device_id := _get_tydom_gateway_registry_device_id(
                    self.hass, self._device
                ):
                    info["via_device_id"] = gateway_registry_device_id
        return info

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA.

        This lifecycle method is only called if the entity is actually added to
        Home Assistant (i.e., not disabled). This is the correct place to register
        entity references and callbacks, as per Home Assistant best practices.

        References should NOT be registered in __init__ because disabled entities
        will not have async_added_to_hass called, preventing proper cleanup.
        """
        if self._device is not None:
            # Register callback for state updates
            self._device.register_callback(self.async_write_ha_state)  # type: ignore[attr-defined]
            # Register entity reference (only if entity is actually added)
            self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Entity being removed from hass.

        Clean up entity references and callbacks when the entity is removed.
        This ensures proper cleanup even if the entity was disabled.
        """
        if self._device is not None:
            # Remove callback
            self._device.remove_callback(self.async_write_ha_state)  # type: ignore[attr-defined]
            # Clear entity reference if it points to this entity
            if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
                self._device._ha_device = None

    @property
    def available(self) -> bool:
        """Return True if device and hub are available."""
        if self._device is None:
            return False
        hub = self._get_hub()
        if hub is None:
            return False
        # Check hub online status
        if not getattr(hub, "online", False):
            return False
        # Check if tydom_client is available
        if hasattr(hub, "_tydom_client"):
            tydom_client = hub._tydom_client
            # Check if client has a connection attribute
            if hasattr(tydom_client, "_connection"):
                connection = getattr(tydom_client, "_connection", None)
                if connection is not None:
                    # Check if websocket is closed
                    if hasattr(connection, "closed"):
                        if connection.closed:
                            return False
        return True

    def get_sensors(self):
        """Get available sensors for this entity."""
        sensors = []
        # Generic sensor discovery is opt-in. Entity wrappers such as scenes,
        # groups and events must not expose their internal data as sensors.
        registered_sensors = self.__dict__.get("_registered_sensors")
        if registered_sensors is None:
            return sensors

        # Generic sensors are discovered from live values. A gateway may omit
        # a value from its first /devices/data response after a Home Assistant
        # restart even though this integration created that sensor previously.
        # Re-add known, supported attributes from this entry's registry so the
        # existing entity remains available to receive the next live update.
        restored_attributes = self.__dict__.get("_restored_sensor_attributes")
        if restored_attributes is None:
            restored_attributes = self._get_registered_sensor_attributes()
            if restored_attributes is not None:
                self._restored_sensor_attributes = restored_attributes
            else:
                # Hub setup can call sensor discovery before the config entry is
                # present in hass.data. Retry on the next device update.
                restored_attributes = set()

        registry_targets = self.__dict__.get("_sensor_registry_targets") or ()
        registrations_by_target = self.__dict__.setdefault(
            "_registered_sensors_by_target", {}
        )
        if registry_targets:
            target_registrations = [
                (
                    device_id,
                    device_name,
                    unique_id_suffix,
                    parent_device_id,
                    registered_sensors
                    if index == 0
                    else registrations_by_target.setdefault(device_id, []),
                )
                for index, (
                    device_id,
                    device_name,
                    unique_id_suffix,
                    parent_device_id,
                ) in enumerate(registry_targets)
            ]
        else:
            target_registrations = [(None, None, "", None, registered_sensors)]

        consumed_attrs = self._get_consumed_attrs()
        device_attributes = self._device.__dict__.copy()
        for attribute in restored_attributes:
            device_attributes.setdefault(attribute, None)

        for attribute, value in device_attributes.items():
            if attribute[:1] != "_" and (
                value is not None or attribute in restored_attributes
            ):
                alt_name = attribute.split("_")[0]
                if attribute in self.filtered_attrs or alt_name in self.filtered_attrs:
                    continue
                if attribute in consumed_attrs or alt_name in consumed_attrs:
                    continue
                sensor_class = None
                if attribute in self.sensor_classes:
                    sensor_class = self.sensor_classes[attribute]
                elif alt_name in self.sensor_classes:
                    sensor_class = self.sensor_classes[alt_name]

                state_class = None
                if attribute in self.state_classes:
                    state_class = self.state_classes[attribute]
                elif alt_name in self.state_classes:
                    state_class = self.state_classes[alt_name]

                unit = None
                if attribute in self.units:
                    unit = self.units[attribute]
                elif alt_name in self.units:
                    unit = self.units[alt_name]

                is_binary_sensor = is_binary_attribute(
                    self._device, attribute, value, sensor_class
                )
                created_sensor = False
                for (
                    registry_device_id,
                    registry_device_name,
                    unique_id_suffix,
                    parent_device_id,
                    target_registered_sensors,
                ) in target_registrations:
                    if attribute in target_registered_sensors:
                        continue
                    device_kwargs = {}
                    if registry_device_id is not None:
                        device_kwargs = {
                            "registry_device_id": registry_device_id,
                            "registry_device_name": registry_device_name,
                            "registry_parent_device_id": parent_device_id,
                            "unique_id_suffix": unique_id_suffix,
                        }
                        if registry_device_id == getattr(
                            self, "_registry_device_id_override", None
                        ) and (
                            translation_key := getattr(
                                self, "_registry_translation_key_override", None
                            )
                        ):
                            device_kwargs["registry_translation_key"] = translation_key
                    if is_binary_sensor:
                        binary_sensor_class = (
                            BinarySensorDeviceClass.PROBLEM
                            if is_problem_attribute(attribute)
                            else sensor_class
                        )
                        sensors.append(
                            GenericBinarySensor(
                                self._device,
                                binary_sensor_class,
                                attribute,
                                attribute,
                                **device_kwargs,
                            )
                        )
                    else:
                        sensors.append(
                            GenericSensor(
                                self._device,
                                sensor_class,
                                state_class,
                                attribute,
                                attribute,
                                unit,
                                **device_kwargs,
                            )
                        )
                    if attribute == "useMode" and not is_binary_sensor:
                        sensors.append(
                            ThermostatUseModeSensor(self._device, **device_kwargs)
                        )
                    target_registered_sensors.append(attribute)
                    created_sensor = True
                if created_sensor:
                    LOGGER.debug(
                        "Nouveau capteur créé: %s.%s (type: %s, valeur: %s)",
                        self._device.device_id,
                        attribute,
                        "binary" if is_binary_sensor else "sensor",
                        value,
                    )

        return sensors

    def _get_registered_sensor_attributes(self) -> set[str] | None:
        """Return known generic sensor attributes missing from the live payload."""
        if self.hass is None or self._device is None:
            return None

        hub = self._get_hub()
        entry = getattr(hub, "_entry", None)
        if entry is None:
            return None

        supported_attributes = (
            set(self.sensor_classes) | set(self.state_classes) | set(self.units)
        )
        if not supported_attributes:
            return set()

        prefix = f"{self._device.device_id}_"
        entity_registry = _get_entity_registry_api()
        registry = entity_registry.async_get(self.hass)
        return {
            registry_entry.unique_id.removeprefix(prefix)
            for registry_entry in entity_registry.async_entries_for_config_entry(
                registry, entry.entry_id
            )
            if registry_entry.domain == "sensor"
            and registry_entry.platform == DOMAIN
            and registry_entry.unique_id.startswith(prefix)
            and registry_entry.unique_id.removeprefix(prefix) in supported_attributes
        }

    def _get_consumed_attrs(self) -> set[str]:
        """Return raw attributes already represented by this primary entity.

        Unlike ``filtered_attrs``, these are valid TYDOM values which should
        remain available on devices where they provide independent information.
        Entity wrappers declare them consumed only when their own state already
        exposes the same value.
        """
        return set(self.consumed_attrs)

    def _get_device_info(self) -> dict[str, str]:
        """Get manufacturer and model from device attributes."""
        info: dict[str, str] = {}

        # Récupérer le fabricant depuis les attributs du device
        if hasattr(self._device, "manufacturer"):
            manufacturer = getattr(self._device, "manufacturer", None)
            if manufacturer is not None:
                info["manufacturer"] = str(manufacturer)

        # Fallback sur "Delta Dore" si le fabricant n'est pas disponible
        if "manufacturer" not in info:
            info["manufacturer"] = "Delta Dore"

        # Récupérer le modèle depuis productName
        if hasattr(self._device, "productName"):
            product_name = getattr(self._device, "productName", None)
            if product_name is not None:
                info["model"] = str(product_name)

        # Récupérer la version hardware si disponible
        if hasattr(self._device, "mainVersionHW"):
            hw_version = getattr(self._device, "mainVersionHW", None)
            if hw_version is not None:
                info["hw_version"] = str(hw_version)
        elif hasattr(self._device, "keyVersionHW"):
            hw_version = getattr(self._device, "keyVersionHW", None)
            if hw_version is not None:
                info["hw_version"] = str(hw_version)

        # Récupérer la version software si disponible
        if hasattr(self._device, "mainVersionSW"):
            sw_version = getattr(self._device, "mainVersionSW", None)
            if sw_version is not None:
                info["sw_version"] = str(sw_version)
        elif hasattr(self._device, "keyVersionSW"):
            sw_version = getattr(self._device, "keyVersionSW", None)
            if sw_version is not None:
                info["sw_version"] = str(sw_version)
        elif hasattr(self._device, "softVersion"):
            sw_version = getattr(self._device, "softVersion", None)
            if sw_version is not None:
                info["sw_version"] = str(sw_version)

        return info


def _get_tydom_gateway_registry_device_id(hass: Any, device: Any) -> str | None:
    """Resolve the owning gateway's Home Assistant device-registry ID.

    Device identifiers are scoped to a config entry in Home Assistant 2026.9.
    Resolving the parent through the owning hub therefore avoids linking a child
    from one TYDOM gateway to an identically identified gateway from another
    config entry.
    """
    hub = _get_hub_for_tydom_device(hass, device)
    entry = getattr(hub, "_entry", None)
    if hub is None or entry is None:
        return None

    gateway_device_id = next(
        (
            gateway.device_id
            for gateway in getattr(hub, "devices", {}).values()
            if isinstance(gateway, Tydom)
        ),
        None,
    )
    if gateway_device_id is None:
        gateway_device_id = next(
            (
                ha_device._device.device_id
                for ha_device in getattr(hub, "ha_devices", {}).values()
                if isinstance(ha_device, HATydom)
            ),
            None,
        )
    if gateway_device_id is None:
        return None

    try:
        return dr.async_get_device_id_by_identifier(
            hass,
            (DOMAIN, gateway_device_id),
            config_entry_id=entry.entry_id,
        )
    except ValueError:
        # The gateway entity has not been registered yet. Omitting the optional
        # parent link is safer than creating a link to another config entry.
        return None


def _get_tydom_registry_device_id(
    hass: Any, device: Any, device_identifier: str
) -> str | None:
    """Resolve a TYDOM device identifier within its owning config entry."""
    hub = _get_hub_for_tydom_device(hass, device)
    entry = getattr(hub, "_entry", None)
    if hub is None or entry is None:
        return None

    try:
        return dr.async_get_device_id_by_identifier(
            hass,
            (DOMAIN, device_identifier),
            config_entry_id=entry.entry_id,
        )
    except ValueError:
        # The parent may not be registered yet. Omitting the optional parent
        # link is safer than linking to another config entry.
        return None


class GenericSensor(SensorEntity):
    """Representation of a generic sensor."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    TRANSLATION_KEYS = {
        "energyDistrib_ELEC_HEATING": "tywatt_energy_distrib_elec_heating",
        "energyDistrib_ELEC_HOTWATER": "tywatt_energy_distrib_elec_hotwater",
        "energyDistrib_ELEC_OTHER": "tywatt_energy_distrib_elec_other",
        "energyDistrib_ELEC_OUTLET": "tywatt_energy_distrib_elec_outlet",
        "energyIndex_ELEC_HEATING": "tywatt_energy_index_elec_heating",
        "energyIndex_ELEC_HOTWATER": "tywatt_energy_index_elec_hotwater",
        "energyIndex_ELEC_OTHER": "tywatt_energy_index_elec_other",
        "energyIndex_ELEC_OUTLET": "tywatt_energy_index_elec_outlet",
        "energyIndex_ELEC_TOTAL": "tywatt_energy_index_elec_total",
        "outTemperature": "tywell_weather_outdoor_temperature",
        "dailyPower": "tywell_weather_daily_power",
        "currentPower": "tywell_weather_power",
        "maxDailyOutTemp": "tywell_weather_max_daily_outdoor_temperature",
        "weather": "tywell_weather_condition",
    }
    diagnostic_attrs = [
        "config",
        "supervisionMode",
        "bootReference",
        "bootVersion",
        "keyReference",
        "keyVersionHW",
        "keyVersionStack",
        "keyVersionSW",
        "mainId",
        "mainReference",
        "mainVersionHW",
        "productName",
        "mac",
        "jobsMP",
        "softPlan",
        "softVersion",
        # Internal counters, identifiers and service status across device families.
        "activationCpt",
        "activationIndex",
        "area_id",
        "uid",
        "jobs",
        "jobsRM",
        "indexTimeOn",
        "timeOnCpt",
        "maintenanceNeeded",
        # TYDOM gateway firmware, protocol and registration telemetry.
        "apiMode",
        "bddStatus",
        "grp_proto.json",
        "javaVersion",
        "mainVersionSW",
        "oryxVersion",
        "pltRegistered",
        "updateAvailable",
        "urlMediation",
        "zigbeeReference",
        "zigbeeVersionSW",
    ]

    def __init__(
        self,
        device: TydomDevice,
        device_class: SensorDeviceClass | None,
        state_class: SensorStateClass | None,
        name: str,
        attribute: str,
        unit_of_measurement: str | None,
        *,
        registry_device_id: str | None = None,
        registry_device_name: str | None = None,
        registry_translation_key: str | None = None,
        registry_parent_device_id: str | None = None,
        unique_id_suffix: str = "",
    ):
        """Initialize the sensor.

        The unique_id is constructed from device_id (which is based on endpoint_id + device_id
        from the Tydom API, providing a stable unique identifier) combined with the sensor name.
        This follows Home Assistant Entity Registry best practices:
        - Does not include domain or platform type (added automatically by HA)
        - Uses stable identifiers from the device API
        - Combines base unique_id with entity-specific identifier for multi-entity devices
        """
        if device_class == SensorDeviceClass.BATTERY:
            # Home Assistant battery sensors always represent a percentage.
            # Some TYDOM devices report ``unit: NA`` for their discrete battery
            # scale even though the value is converted to a percentage below.
            unit_of_measurement = PERCENTAGE

        self._device = device
        # unique_id format: {device_id}_{entity_name}
        # device_id is stable and unique (endpoint_id + "_" + device_id from Tydom API)
        self._attr_unique_id = f"{self._device.device_id}_{name}{unique_id_suffix}"
        translation_key = self.TRANSLATION_KEYS.get(attribute)
        self._attr_name = None if translation_key else name
        self._attribute = attribute
        if registry_device_id is not None:
            self._registry_device_id_override = str(registry_device_id)
            self._registry_device_name_override = str(registry_device_name)
        if registry_translation_key is not None:
            self._registry_translation_key_override = registry_translation_key
        if registry_parent_device_id is not None:
            self._registry_parent_device_id_override = str(registry_parent_device_id)
        # Create entity description with translation key
        entity_description = SensorEntityDescription(
            key=attribute,
            name=None if translation_key else name,
            device_class=device_class,
            state_class=state_class,
            native_unit_of_measurement=unit_of_measurement,
            translation_key=translation_key
            or (f"sensor_{attribute}" if attribute else None),
        )
        self.entity_description = entity_description
        self._attr_device_class = device_class
        self._attr_state_class = state_class
        self._attr_native_unit_of_measurement = unit_of_measurement
        # Every generic value exposed by the TYDOM gateway itself (firmware and
        # library versions, site identifier, internal counters, ...) is
        # diagnostic metadata rather than a user-facing measurement. Categorise
        # the gateway's generic sensors wholesale so firmware fields that are not
        # individually listed in ``diagnostic_attrs`` (e.g. ``libwebsocketsVersion``,
        # ``LwIPVersion``, ``MbedTLSVersion``, ``siteId``) are not surfaced as
        # regular sensors.
        if attribute in self.diagnostic_attrs or isinstance(device, Tydom):
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

        # Weather-specific labels must survive generic capability naming.
        # Other families reporting the same attribute keep their normal labels.
        weather_translation_key = (
            translation_key
            if translation_key
            and translation_key.startswith("tywell_weather_")
            and (
                isinstance(device, TydomWeather)
                or registry_translation_key == "tywell_weather"
            )
            else None
        )
        set_entity_name(self, weather_translation_key or attribute, fallback_name=name)

    def _get_hub(self):
        """Return the hub that owns this entity's TYDOM device."""
        return _get_hub_for_tydom_device(self.hass, self._device)

    def _get_tydom_gateway_device_id(self) -> str | None:
        """Get the Tydom gateway device_id to use as via_device_id."""
        hub_instance = self._get_hub()
        if hub_instance is None:
            return None
        if hasattr(hub_instance, "devices"):
            for _device_id, device in hub_instance.devices.items():
                if isinstance(device, Tydom):
                    return device.device_id
        if hasattr(hub_instance, "ha_devices"):
            for _device_id, ha_device in hub_instance.ha_devices.items():
                if isinstance(ha_device, HATydom):
                    return ha_device._device.device_id
        return None

    @property
    def native_value(self):
        """Return the native value of the sensor."""
        # Utiliser getattr avec une valeur par défaut pour éviter AttributeError
        value = getattr(self._device, self._attribute, None)
        if value is not None and self._attribute == "position":
            position_from_tydom = getattr(self._device, "position_from_tydom", None)
            if callable(position_from_tydom):
                with suppress(TypeError, ValueError):
                    value = position_from_tydom(int(value))
        if (
            value is not None
            and self._attr_device_class == SensorDeviceClass.BATTERY
            and self._device._metadata is not None
            and self._attribute in self._device._metadata
        ):
            min = self._device._metadata[self._attribute]["min"]
            max = self._device._metadata[self._attribute]["max"]
            value = ranged_value_to_percentage((min, max), value)

        # Handle complex values (lists, dicts) that exceed Home Assistant's 255 char limit
        if value is not None:
            # Check if value is a list or dict
            if isinstance(value, (list, dict)):
                # Convert to string to check length
                value_str = str(value)
                if len(value_str) > 255:
                    # For protocols list, return a summary
                    if self._attribute == "protocols" and isinstance(value, list):
                        # Return count of protocols
                        return len(value)
                    # For other complex types, return None to avoid state truncation
                    # The data will still be available in extra_state_attributes if needed
                    return None

        return value

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the native unit of measurement.

        Uses unit from metadata if available, otherwise falls back to
        the unit set during initialization.
        """
        if self._attr_device_class == SensorDeviceClass.BATTERY:
            return PERCENTAGE

        # First try to get unit from metadata
        if (
            self._device._metadata is not None
            and self._attribute in self._device._metadata
        ):
            metadata = self._device._metadata[self._attribute]
            if "unit" in metadata:
                tydom_unit = metadata["unit"]
                # Map Tydom unit to Home Assistant unit
                ha_unit = TYDOM_UNIT_TO_HA_UNIT.get(tydom_unit, tydom_unit)
                if ha_unit:
                    return ha_unit

        # Fall back to the unit set during initialization
        return self._attr_native_unit_of_measurement

    def _get_device_info_dict(self) -> dict[str, str]:
        """Get device info as dict (helper for GenericSensor)."""
        info: dict[str, str] = {}
        if hasattr(self._device, "manufacturer"):
            manufacturer = getattr(self._device, "manufacturer", None)
            if manufacturer is not None:
                info["manufacturer"] = str(manufacturer)
        if "manufacturer" not in info:
            info["manufacturer"] = "Delta Dore"
        if hasattr(self._device, "productName"):
            product_name = getattr(self._device, "productName", None)
            if product_name is not None:
                info["model"] = str(product_name)
        if hasattr(self._device, "mainVersionHW"):
            hw_version = getattr(self._device, "mainVersionHW", None)
            if hw_version is not None:
                info["hw_version"] = str(hw_version)
        if hasattr(self._device, "mainVersionSW"):
            sw_version = getattr(self._device, "mainVersionSW", None)
            if sw_version is not None:
                info["sw_version"] = str(sw_version)
        return info

    @property
    def device_info(self):
        """Return information to link this entity with the correct device."""
        device_info_dict = self._get_device_info_dict()
        registry_device_id = getattr(
            self,
            "_registry_device_id_override",
            self._device.registry_device_id,
        )
        registry_device_name = getattr(
            self,
            "_registry_device_name_override",
            self._device.registry_device_name,
        )
        grouped_with_parent = registry_device_id != self._device.device_id
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, registry_device_id)},
        }
        registry_translation_key = getattr(
            self, "_registry_translation_key_override", None
        )
        if registry_translation_key:
            info["translation_key"] = registry_translation_key

        # Add name if available
        # Avoid using generic names like "Produit 1" from productName
        generic_names = [
            "produit 1",
            "produit",
            "product 1",
            "product",
            "device",
            "appareil",
        ]

        if not registry_translation_key:
            if grouped_with_parent:
                info["name"] = registry_device_name
            elif hasattr(self._device, "device_name") and self._device.device_name:
                info["name"] = self._device.device_name
            elif "model" in device_info_dict:
                model_name = device_info_dict["model"]
                # Check if model name is generic - if so, use device ID instead
                if model_name and model_name.lower().strip() not in generic_names:
                    info["name"] = model_name
                else:
                    # Use device ID for generic names
                    info["name"] = f"Tydom Device {self._device.device_id[-6:]}"
            else:
                info["name"] = f"Tydom Device {self._device.device_id[-6:]}"

        # Add manufacturer
        if "manufacturer" in device_info_dict:
            info["manufacturer"] = device_info_dict["manufacturer"]
        else:
            info["manufacturer"] = "Delta Dore"

        # Add model
        if "model" in device_info_dict and not grouped_with_parent:
            info["model"] = device_info_dict["model"]

        # Add hardware version
        if "hw_version" in device_info_dict and not grouped_with_parent:
            info["hw_version"] = device_info_dict["hw_version"]

        # Add software version
        if "sw_version" in device_info_dict and not grouped_with_parent:
            info["sw_version"] = device_info_dict["sw_version"]

        if parent_device_id := getattr(
            self, "_registry_parent_device_id_override", None
        ):
            if parent_registry_device_id := _get_tydom_registry_device_id(
                self.hass, self._device, parent_device_id
            ):
                info["via_device_id"] = parent_registry_device_id
        else:
            # Link device to the owning Tydom gateway.
            gateway_device_id = self._get_tydom_gateway_device_id()
            if (
                gateway_device_id is not None
                and gateway_device_id != registry_device_id
            ):
                if gateway_registry_device_id := _get_tydom_gateway_registry_device_id(
                    self.hass, self._device
                ):
                    info["via_device_id"] = gateway_registry_device_id

        return info

    @property
    def available(self) -> bool:
        """Return True if hub is available."""
        if self._device is None:
            return False
        # Use the same availability logic as HAEntity
        if hasattr(self, "hass") and self.hass is not None:
            from .const import DOMAIN

            if DOMAIN in self.hass.data:
                hubs = self.hass.data[DOMAIN]
                if hubs:
                    hub = next(iter(hubs.values()))
                    if not getattr(hub, "online", False):
                        return False
                    # Check tydom_client connection
                    if hasattr(hub, "_tydom_client"):
                        tydom_client = hub._tydom_client
                        if hasattr(tydom_client, "_connection"):
                            connection = getattr(tydom_client, "_connection", None)
                            if connection is not None and hasattr(connection, "closed"):
                                if connection.closed:
                                    return False
        return True

    async def async_added_to_hass(self):
        """Run when this Entity has been added to HA.

        This lifecycle method is only called if the entity is actually added to
        Home Assistant (i.e., not disabled). Register callbacks and entity
        references here, not in __init__.
        """
        # Sensors should also register callbacks to HA when their state changes
        self._device.register_callback(self.async_write_ha_state)
        # Register entity reference (only if entity is actually added)
        if self._device is not None:
            self._device._ha_device = self

    async def async_will_remove_from_hass(self):
        """Entity being removed from hass."""
        # The opposite of async_added_to_hass. Remove any registered call backs here.
        self._device.remove_callback(self.async_write_ha_state)
        # Clear entity reference if it points to this entity
        if (
            self._device is not None
            and hasattr(self._device, "_ha_device")
            and self._device._ha_device is self
        ):
            self._device._ha_device = None


class ThermostatUseModeSensor(GenericSensor):
    """Translated view of useMode without changing the historic raw sensor."""

    def __init__(self, device: TydomDevice, **device_kwargs):
        """Share the raw sensor's physical owner with a distinct stable ID."""
        super().__init__(
            device,
            SensorDeviceClass.ENUM,
            None,
            "useMode",
            "useMode",
            None,
            **device_kwargs,
        )
        self._attr_unique_id += "_enum"
        set_entity_name(self, "thermostat_use_mode")

    @property
    def options(self) -> list[str]:
        """Normalise live metadata options for HA's lowercase state keys."""
        metadata = (self._device._metadata or {}).get("useMode", {})
        advertised = metadata.get("enum_values") if isinstance(metadata, dict) else None
        options = (
            [value.lower() for value in advertised if isinstance(value, str) and value]
            if isinstance(advertised, (list, tuple))
            else []
        )
        if not options:
            options = ["sched", "override", "manual"]
        # A new real value must remain visible rather than break HA validation.
        if (reported := self.native_value) is not None and reported not in options:
            options.append(reported)
        return list(dict.fromkeys(options))

    @property
    def native_value(self) -> str | None:
        """Translate only this new view; leave the TYDOM register untouched."""
        value = getattr(self._device, "useMode", None)
        return value.lower() if isinstance(value, str) and value else None

    @property
    def native_unit_of_measurement(self) -> None:
        """An Enum cannot expose a numeric unit, including TYDOM's NA marker."""
        return None


class BinarySensorBase(BinarySensorEntity):
    """Base representation of a Sensor."""

    _attr_should_poll = False
    hass: Any = None

    def __init__(self, device: TydomDevice):
        """Initialize the sensor."""
        self._device = device

    def _get_hub(self):
        """Return the hub that owns this entity's TYDOM device."""
        return _get_hub_for_tydom_device(self.hass, self._device)

    def _get_tydom_gateway_device_id(self) -> str | None:
        """Get the Tydom gateway device_id to use as via_device_id."""
        hub_instance = self._get_hub()
        if hub_instance is None:
            return None
        if hasattr(hub_instance, "devices"):
            for _device_id, device in hub_instance.devices.items():
                if isinstance(device, Tydom):
                    return device.device_id
        if hasattr(hub_instance, "ha_devices"):
            for _device_id, ha_device in hub_instance.ha_devices.items():
                if isinstance(ha_device, HATydom):
                    return ha_device._device.device_id
        return None

    @property
    def device_info(self):
        """Return information to link this entity with the correct device."""
        registry_device_id = getattr(
            self,
            "_registry_device_id_override",
            self._device.registry_device_id,
        )
        registry_device_name = getattr(
            self,
            "_registry_device_name_override",
            self._device.registry_device_name,
        )
        grouped_with_parent = registry_device_id != self._device.device_id
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, registry_device_id)},
        }
        registry_translation_key = getattr(
            self, "_registry_translation_key_override", None
        )
        if registry_translation_key:
            info["translation_key"] = registry_translation_key
        # Add name if available
        # Avoid using generic names like "Produit 1" from productName
        generic_names = [
            "produit 1",
            "produit",
            "product 1",
            "product",
            "device",
            "appareil",
        ]

        if not registry_translation_key:
            if grouped_with_parent:
                info["name"] = registry_device_name
            elif hasattr(self._device, "device_name") and self._device.device_name:
                info["name"] = self._device.device_name
            elif hasattr(self._device, "productName"):
                product_name = getattr(self._device, "productName", None)
                if product_name is not None:
                    product_str = str(product_name)
                    # Check if product name is generic - if so, use device ID instead
                    if product_str.lower().strip() not in generic_names:
                        info["name"] = product_str
                    else:
                        # Use device ID for generic names
                        info["name"] = f"Tydom Device {self._device.device_id[-6:]}"
                else:
                    info["name"] = f"Tydom Device {self._device.device_id[-6:]}"
            else:
                info["name"] = f"Tydom Device {self._device.device_id[-6:]}"
        # Try to get manufacturer and model
        if hasattr(self._device, "manufacturer"):
            manufacturer = getattr(self._device, "manufacturer", None)
            if manufacturer is not None:
                info["manufacturer"] = str(manufacturer)
        if "manufacturer" not in info:
            info["manufacturer"] = "Delta Dore"
        if hasattr(self._device, "productName") and not grouped_with_parent:
            product_name = getattr(self._device, "productName", None)
            if product_name is not None:
                info["model"] = str(product_name)
        if parent_device_id := getattr(
            self, "_registry_parent_device_id_override", None
        ):
            if parent_registry_device_id := _get_tydom_registry_device_id(
                self.hass, self._device, parent_device_id
            ):
                info["via_device_id"] = parent_registry_device_id
        else:
            # Link to gateway if available.
            gateway_device_id = self._get_tydom_gateway_device_id()
            if (
                gateway_device_id is not None
                and gateway_device_id != registry_device_id
            ):
                if gateway_registry_device_id := _get_tydom_gateway_registry_device_id(
                    self.hass, self._device
                ):
                    info["via_device_id"] = gateway_registry_device_id
        return info

    async def async_added_to_hass(self):
        """Run when this Entity has been added to HA.

        This lifecycle method is only called if the entity is actually added to
        Home Assistant (i.e., not disabled). Register callbacks and entity
        references here, not in __init__.
        """
        # Sensors should also register callbacks to HA when their state changes
        self._device.register_callback(self.async_write_ha_state)
        # Register entity reference (only if entity is actually added)
        if self._device is not None:
            self._device._ha_device = self

    async def async_will_remove_from_hass(self):
        """Entity being removed from hass."""
        # The opposite of async_added_to_hass. Remove any registered call backs here.
        self._device.remove_callback(self.async_write_ha_state)
        # Clear entity reference if it points to this entity
        if (
            self._device is not None
            and hasattr(self._device, "_ha_device")
            and self._device._ha_device is self
        ):
            self._device._ha_device = None


class GenericBinarySensor(BinarySensorBase):
    """Generic representation of a Binary Sensor."""

    _attr_has_entity_name = True

    def __init__(
        self,
        device: TydomDevice,
        device_class: BinarySensorDeviceClass | None,
        name: str,
        attribute: str,
        *,
        registry_device_id: str | None = None,
        registry_device_name: str | None = None,
        registry_translation_key: str | None = None,
        registry_parent_device_id: str | None = None,
        unique_id_suffix: str = "",
    ):
        """Initialize the sensor."""
        super().__init__(device)
        self._attr_unique_id = f"{self._device.device_id}_{name}{unique_id_suffix}"
        self._attr_name = name
        self._attribute = attribute
        if registry_device_id is not None:
            self._registry_device_id_override = str(registry_device_id)
            self._registry_device_name_override = str(registry_device_name)
        if registry_translation_key is not None:
            self._registry_translation_key_override = registry_translation_key
        if registry_parent_device_id is not None:
            self._registry_parent_device_id_override = str(registry_parent_device_id)
        # Create entity description with translation key
        entity_description = BinarySensorEntityDescription(
            key=attribute,
            name=name,
            device_class=device_class,
            translation_key=f"binary_sensor_{attribute}" if attribute else None,
        )
        self.entity_description = entity_description
        self._attr_device_class = device_class
        # Apply the same raw-attribute category for scalar and binary readings,
        # and treat every generic reading of the gateway itself as diagnostic.
        if (
            attribute in GenericSensor.diagnostic_attrs
            or isinstance(device, Tydom)
            or device_class
            in (
                BinarySensorDeviceClass.PROBLEM,
                BinarySensorDeviceClass.UPDATE,
            )
        ):
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

        set_entity_name(self, attribute, fallback_name=name)

    def _get_hub(self):
        """Return the hub that owns this entity's TYDOM device."""
        return _get_hub_for_tydom_device(self.hass, self._device)

    def _get_tydom_gateway_device_id(self) -> str | None:
        """Get the Tydom gateway device_id to use as via_device_id."""
        hub_instance = self._get_hub()
        if hub_instance is None:
            return None
        if hasattr(hub_instance, "devices"):
            for _device_id, device in hub_instance.devices.items():
                if isinstance(device, Tydom):
                    return device.device_id
        if hasattr(hub_instance, "ha_devices"):
            for _device_id, ha_device in hub_instance.ha_devices.items():
                if isinstance(ha_device, HATydom):
                    return ha_device._device.device_id
        return None

    @property
    def available(self) -> bool:
        """Return True if hub is available."""
        if self._device is None:
            return False
        # Use the same availability logic as HAEntity
        if hasattr(self, "hass") and self.hass is not None:
            from .const import DOMAIN

            if DOMAIN in self.hass.data:
                hubs = self.hass.data[DOMAIN]
                if hubs:
                    hub = next(iter(hubs.values()))
                    if not getattr(hub, "online", False):
                        return False
                    # Check tydom_client connection
                    if hasattr(hub, "_tydom_client"):
                        tydom_client = hub._tydom_client
                        if hasattr(tydom_client, "_connection"):
                            connection = getattr(tydom_client, "_connection", None)
                            if connection is not None and hasattr(connection, "closed"):
                                if connection.closed:
                                    return False
        return True

    # The value of this sensor.
    @property
    def is_on(self):
        """Return the state of the sensor."""
        return normalize_binary_state(
            getattr(self._device, self._attribute, None), allow_numeric=True
        )


class ClockSensor(SensorEntity):
    """Sensor for clock/timezone data from Tydom gateway."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        device: Tydom,
        attribute: str,
        hass: Any,
    ):
        """Initialize clock sensor.

        Args:
            device: Tydom gateway device
            attribute: Attribute name (clock, source, timezone, summerOffset)
            hass: Home Assistant instance

        """
        self.hass = hass
        self._device = device
        self._attribute = attribute
        self._attr_unique_id = f"{self._device.device_id}_clock_{attribute}"

        # Set appropriate name and device class
        if attribute == "clock":
            self._attr_name = "Gateway Time"
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        elif attribute == "source":
            self._attr_name = "Clock Source"
        elif attribute == "timezone":
            self._attr_name = "Timezone"
        elif attribute == "summerOffset":
            self._attr_name = "Summer Offset"
        else:
            self._attr_name = attribute.title()

        # Create entity description
        entity_description = SensorEntityDescription(
            key=f"clock_{attribute}",
            name=self._attr_name,
            device_class=self._attr_device_class if attribute == "clock" else None,
            translation_key=f"clock_{attribute}",
        )
        self.entity_description = entity_description

        set_entity_name(self, "clock_source" if attribute == "source" else attribute)

    @property
    def native_value(self) -> datetime | str | int | None:
        """Return the clock value."""
        clock = getattr(self._device, "clock", None)
        if clock is not None and isinstance(clock, dict):
            value = clock.get(self._attribute)
            if value is not None:
                if self._attribute == "clock":
                    # Return datetime object for TIMESTAMP device class
                    try:
                        # Try to parse the value as ISO format datetime
                        if isinstance(value, str):
                            # Parse ISO format string (e.g., "2025-12-06T01:27:43+01:00")
                            # Try datetime.fromisoformat first (Python 3.7+)
                            try:
                                return datetime.fromisoformat(
                                    value.replace("Z", "+00:00")
                                )
                            except (ValueError, AttributeError):
                                # Fallback: try to parse manually or use strptime
                                # Handle common ISO formats
                                for fmt in [
                                    "%Y-%m-%dT%H:%M:%S%z",
                                    "%Y-%m-%dT%H:%M:%S.%f%z",
                                    "%Y-%m-%d %H:%M:%S%z",
                                ]:
                                    try:
                                        return datetime.strptime(value, fmt)
                                    except ValueError:
                                        continue
                                # Last resort: try to parse as timestamp if it's numeric
                                try:
                                    return datetime.fromtimestamp(float(value))
                                except (ValueError, TypeError):
                                    raise ValueError(
                                        f"Unable to parse datetime string: {value}"
                                    )
                        elif isinstance(value, (int, float)):
                            # If it's a timestamp, convert to datetime
                            return datetime.fromtimestamp(value)
                        else:
                            # Fallback: try to convert to string and parse
                            return datetime.fromisoformat(
                                str(value).replace("Z", "+00:00")
                            )
                    except (ValueError, TypeError, OverflowError) as e:
                        LOGGER.warning(
                            "Failed to parse clock value '%s' as datetime: %s",
                            value,
                            e,
                        )
                        return None
                elif self._attribute == "timezone":
                    # Return timezone offset in minutes
                    try:
                        return int(value)
                    except (ValueError, TypeError):
                        return None
                else:
                    return str(value)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        attrs = {}
        clock = getattr(self._device, "clock", None)
        if clock is not None and isinstance(clock, dict):
            if "source" in clock:
                attrs["source"] = clock["source"]
            if "timezone" in clock:
                attrs["timezone"] = clock["timezone"]
            if "summerOffset" in clock:
                attrs["summer_offset"] = clock["summerOffset"]
        return attrs

    def _get_hub(self):
        """Return the hub that owns this entity's TYDOM device."""
        return _get_hub_for_tydom_device(self.hass, self._device)

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the gateway device."""
        return {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": "Delta Dore",
            "model": getattr(self._device, "productName", "Tydom Gateway"),
        }

    @property
    def available(self) -> bool:
        """Return True if hub is available."""
        if self._device is None:
            return False
        if hasattr(self, "hass") and self.hass is not None:
            if DOMAIN in self.hass.data:
                hubs = self.hass.data[DOMAIN]
                if hubs:
                    hub = next(iter(hubs.values()))
                    if not getattr(hub, "online", False):
                        return False
        return True

    async def async_added_to_hass(self):
        """Run when this Entity has been added to HA.

        This lifecycle method is only called if the entity is actually added to
        Home Assistant (i.e., not disabled). Register callbacks and entity
        references here, not in __init__.
        """
        self._device.register_callback(self.async_write_ha_state)
        # Register entity reference (only if entity is actually added)
        if self._device is not None:
            self._device._ha_device = self

    async def async_will_remove_from_hass(self):
        """Entity being removed from hass."""
        self._device.remove_callback(self.async_write_ha_state)
        # Clear entity reference if it points to this entity
        if (
            self._device is not None
            and hasattr(self._device, "_ha_device")
            and self._device._ha_device is self
        ):
            self._device._ha_device = None


class GeolocationSensor(SensorEntity):
    """Sensor for geolocation data from Tydom gateway."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        device: Tydom,
        attribute: str,
        hass: Any,
    ):
        """Initialize geolocation sensor.

        Args:
            device: Tydom gateway device
            attribute: Attribute name (longitude or latitude)
            hass: Home Assistant instance

        """
        self.hass = hass
        self._device = device
        self._attribute = attribute
        self._attr_unique_id = f"{self._device.device_id}_geoloc_{attribute}"
        self._attr_name = attribute.title()

        # Create entity description
        entity_description = SensorEntityDescription(
            key=f"geoloc_{attribute}",
            name=attribute.title(),
            translation_key=f"geoloc_{attribute}",
        )
        self.entity_description = entity_description

        set_entity_name(self, attribute)

    @property
    def native_value(self) -> float | None:
        """Return the geolocation value."""
        geoloc = getattr(self._device, "geoloc", None)
        if geoloc is not None and isinstance(geoloc, dict):
            value = geoloc.get(self._attribute)
            if value is not None:
                # Tydom returns coordinates in a special format (e.g., -1895574 for longitude)
                # These need to be divided by 100000 to get actual degrees
                try:
                    return float(value) / 100000.0
                except (ValueError, TypeError):
                    return None
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        attrs = {}
        geoloc = getattr(self._device, "geoloc", None)
        if geoloc is not None and isinstance(geoloc, dict):
            if "longitude" in geoloc:
                attrs["raw_longitude"] = geoloc["longitude"]
            if "latitude" in geoloc:
                attrs["raw_latitude"] = geoloc["latitude"]
        return attrs

    def _get_hub(self):
        """Return the hub that owns this entity's TYDOM device."""
        return _get_hub_for_tydom_device(self.hass, self._device)

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the gateway device."""
        return {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": "Delta Dore",
            "model": getattr(self._device, "productName", "Tydom Gateway"),
        }

    @property
    def available(self) -> bool:
        """Return True if hub is available."""
        if self._device is None:
            return False
        if hasattr(self, "hass") and self.hass is not None:
            if DOMAIN in self.hass.data:
                hubs = self.hass.data[DOMAIN]
                if hubs:
                    hub = next(iter(hubs.values()))
                    if not getattr(hub, "online", False):
                        return False
        return True

    async def async_added_to_hass(self):
        """Run when this Entity has been added to HA.

        This lifecycle method is only called if the entity is actually added to
        Home Assistant (i.e., not disabled). Register callbacks and entity
        references here, not in __init__.
        """
        self._device.register_callback(self.async_write_ha_state)
        # Register entity reference (only if entity is actually added)
        if self._device is not None:
            self._device._ha_device = self

    async def async_will_remove_from_hass(self):
        """Entity being removed from hass."""
        self._device.remove_callback(self.async_write_ha_state)
        # Clear entity reference if it points to this entity
        if (
            self._device is not None
            and hasattr(self._device, "_ha_device")
            and self._device._ha_device is self
        ):
            self._device._ha_device = None


class ProtocolBinarySensor(BinarySensorBase):
    """Binary sensor for a Tydom protocol status."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        device: Tydom,
        protocol_name: str,
        protocol_data: dict,
        attribute: str,
        hass: Any,
    ):
        """Initialize protocol binary sensor.

        Args:
            device: Tydom gateway device
            protocol_name: Name of the protocol (e.g., "X3D", "ZIGBEE")
            protocol_data: Protocol data dict from /info message
            attribute: Attribute to monitor (available, installed, ready, status)
            hass: Home Assistant instance

        """
        super().__init__(device)
        self.hass = hass
        self._device = device
        self._protocol_name = protocol_name
        self._protocol_data = protocol_data
        self._attribute = attribute
        self._attr_unique_id = (
            f"{self._device.device_id}_protocol_{protocol_name.lower()}_{attribute}"
        )
        self._attr_name = f"{protocol_name} {attribute.title()}"
        self._attr_device_class = None

        # Create entity description
        entity_description = BinarySensorEntityDescription(
            key=f"protocol_{protocol_name.lower()}_{attribute}",
            name=f"{protocol_name} {attribute.title()}",
            translation_key=f"protocol_{protocol_name.lower()}_{attribute}",
        )
        self.entity_description = entity_description

        set_entity_name(
            self,
            f"protocol_{attribute}",
            fallback_name=self._attr_name,
            placeholders={"protocol": protocol_name},
        )

    @property
    def is_on(self) -> bool:
        """Return True if protocol attribute is active."""
        value = self._protocol_data.get(self._attribute, False)
        normalized = normalize_binary_state(value)
        if normalized is not None:
            return normalized
        if isinstance(value, str):
            # For status, check if it's "running" or "idle"
            return value.lower() in ("running", "idle")
        return bool(value)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        attrs = {
            "protocol": self._protocol_name,
            "available": self._protocol_data.get("available", False),
            "installed": self._protocol_data.get("installed", False),
            "ready": self._protocol_data.get("ready", False),
            "status": self._protocol_data.get("status", "unknown"),
            "install_status": self._protocol_data.get("installStatus", "unknown"),
        }
        return attrs

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the gateway device."""
        return {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": "Delta Dore",
            "model": getattr(self._device, "productName", "Tydom Gateway"),
        }


class HATydom(UpdateEntity, HAEntity):
    """Representation of a Tydom Gateway."""

    _attr_title = "Tydom"

    _ha_device = None
    # Show the entity as "Firmware" (via translation_key) prefixed by the device
    # name, like ZHA. has_entity_name keeps the already-registered entity_id
    # stable for existing installs.
    _attr_has_entity_name = True
    _attr_translation_key = "firmware"
    # Place the firmware "Up-to-date" entity in the Configuration section of the
    # device page (like ZHA/Zigbee) instead of Controls.
    _attr_entity_category = EntityCategory.CONFIG
    entity_description: str

    _attr_should_poll = False
    _attr_device_class: UpdateDeviceClass | None = None
    _attr_supported_features: UpdateEntityFeature | None = None
    _attr_icon = "mdi:update"

    sensor_classes = {"update_available": BinarySensorDeviceClass.UPDATE}

    # Binary sensor classes for system status
    binary_sensor_classes = {
        "apiMode": None,  # No specific device class
        "pltRegistered": None,
    }

    filtered_attrs = [
        "absence.json",
        "anticip.json",
        "bdd_mig.json",
        "bdd.json",
        "bioclim.json",
        "collect.json",
        "config.json",
        "data_config.json",
        "gateway.dat",
        "gateway.dat",
        "groups.json",
        "info_col.json",
        "info_mig.json",
        "mom_api.json",
        "mom.json",
        "scenario.json",
        "site.json",
        "trigger.json",
        "TYDOM.dat",
        "protocols",  # Filter protocols list, we create separate sensors
        "geoloc",  # Filter geoloc dict, we create separate sensors
        "clock",  # Filter clock dict, we create separate sensors
        "maintenance",  # Filter maintenance dict
        "moments",  # Filter moments dict
        "local_claim",  # Filter local_claim dict
        "weather",  # Filter weather dict
        # Maintenance documents exposed by dedicated entities (gateway_entities)
        "gateway_led",
        "gateway_network_status",
        "gateway_update_status",
        "gateway_update_setup",
        "gateway_devices_update_status",
    ]

    def __init__(self, device: Tydom, hass) -> None:
        """Initialize HATydom."""
        self.hass = hass
        self._device = device
        # Note: _ha_device is set in async_added_to_hass (not in __init__)
        # to comply with Home Assistant best practices for disabled entities
        self._attr_supported_features = UpdateEntityFeature.INSTALL
        self._attr_device_class = UpdateDeviceClass.FIRMWARE
        self._attr_unique_id = f"{self._device.device_id}"
        self._registered_sensors = []
        # Track which protocol/geoloc/clock sensors have been created to avoid duplicates
        self._created_protocol_sensors: set[str] = set()
        self._created_geoloc_sensors: set[str] = set()
        self._created_clock_sensors: set[str] = set()

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name
            if hasattr(self._device, "device_name") and self._device.device_name
            else f"Tydom Gateway {self._device.device_id[-6:]}",
            "manufacturer": device_info["manufacturer"],
        }
        if (
            hasattr(self._device, "mainVersionSW")
            and self._device.mainVersionSW is not None
        ):
            info["sw_version"] = str(self._device.mainVersionSW)
        if "model" in device_info:
            info["model"] = device_info["model"]

        # Add MAC address if available (using Home Assistant constant)
        if hasattr(self._device, "mac") and self._device.mac:
            info["connections"] = {(dr.CONNECTION_NETWORK_MAC, str(self._device.mac))}

        # Gateway doesn't need via_device (it's the root device)
        return info

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes for the gateway."""
        attrs: dict[str, Any] = {}

        # MAC address
        if hasattr(self._device, "mac") and self._device.mac:
            attrs["mac_address"] = str(self._device.mac)

        # All versions
        version_attrs = [
            "mainVersionSW",
            "mainVersionHW",
            "keyVersionSW",
            "keyVersionHW",
            "keyVersionStack",
            "zigbeeVersionSW",
            "javaVersion",
            "oryxVersion",
            "bootVersion",
        ]
        for attr in version_attrs:
            if hasattr(self._device, attr):
                value = getattr(self._device, attr, None)
                if value is not None:
                    attrs[attr] = str(value)

        # References
        if hasattr(self._device, "mainReference") and self._device.mainReference:
            attrs["main_reference"] = str(self._device.mainReference)
        if hasattr(self._device, "keyReference") and self._device.keyReference:
            attrs["key_reference"] = str(self._device.keyReference)
        if hasattr(self._device, "zigbeeReference") and self._device.zigbeeReference:
            attrs["zigbee_reference"] = str(self._device.zigbeeReference)
        if hasattr(self._device, "bootReference") and self._device.bootReference:
            attrs["boot_reference"] = str(self._device.bootReference)

        # URL mediation
        if hasattr(self._device, "urlMediation") and self._device.urlMediation:
            attrs["mediation_url"] = str(self._device.urlMediation)

        # Maintenance info
        if hasattr(self._device, "maintenance") and isinstance(
            self._device.maintenance, dict
        ):
            attrs["maintenance"] = self._device.maintenance

        # Config
        if hasattr(self._device, "config") and self._device.config:
            attrs["config"] = str(self._device.config)

        # Main ID
        if hasattr(self._device, "mainId") and self._device.mainId:
            attrs["main_id"] = str(self._device.mainId)

        # Detailed firmware status (/configs/gateway/update/status)
        update_status = getattr(self._device, "update_status", {}) or {}
        for key, name in (
            ("installStatus", "install_status"),
            ("downloadProcess", "download_process"),
            ("checkProcess", "check_process"),
        ):
            if update_status.get(key) is not None:
                attrs[name] = update_status[key]
        running = getattr(self._device, "running_firmware_versions", {}) or {}
        for target, component_version in running.items():
            attrs[f"firmware_{target}"] = component_version

        return attrs

    @property
    def installed_version(self) -> str | None:
        """Version currently in use."""
        if self._device is None:
            return None
        # return self._hub.current_firmware
        if hasattr(self._device, "mainVersionSW"):
            version = getattr(self._device, "mainVersionSW", None)
            return str(version) if version is not None else None
        else:
            return None

    @property
    def latest_version(self) -> str | None:
        """Latest version available for install."""
        version = self.installed_version
        if version is None:
            return None

        # The gateway device picks the most recent of the /info and
        # /configs/gateway/update/status reports.
        available = getattr(self._device, "update_available", None)
        if available is None:
            available = getattr(self._device, "updateAvailable", None)
        if normalize_binary_state(available) is True:
            # /configs/gateway/update/status lists the pending application
            # version once the gateway knows it. Otherwise fall back to the
            # special "latest" version: Home Assistant treats it as newer than
            # the installed version, so the entity becomes actionable without
            # inventing a firmware number.
            target = getattr(self._device, "target_firmware_version", None)
            if target and target != version:
                return str(target)
            return "latest"

        return version

    @property
    def in_progress(self) -> bool:
        """Return whether the gateway is downloading or installing firmware."""
        return bool(getattr(self._device, "update_in_progress", False))

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install an update, reporting a rejection by the gateway."""
        # Imported here: gateway_entities depends on the client module, which
        # this module does not load at import time.
        from .gateway_entities import async_confirmed

        await async_confirmed(self._device.async_trigger_firmware_update())

    def get_sensors(self):
        """Get available sensors for this entity, including protocol sensors.

        Returns only sensors that haven't been created yet to avoid duplicates.
        """
        sensors = []

        # Get standard sensors from parent class (only new ones)
        new_standard_sensors = super().get_sensors()
        sensors.extend(new_standard_sensors)

        # Add protocol binary sensors if protocols data is available
        if hasattr(self._device, "protocols") and isinstance(
            self._device.protocols, list
        ):
            for protocol in self._device.protocols:
                if isinstance(protocol, dict) and "protocol" in protocol:
                    protocol_name = protocol.get("protocol", "UNKNOWN")

                    # Create binary sensors for key protocol attributes
                    for attr in ["available", "installed", "ready"]:
                        if attr in protocol:
                            # Create unique key for this sensor to avoid duplicates
                            sensor_key = f"protocol_{protocol_name.lower()}_{attr}"
                            if sensor_key not in self._created_protocol_sensors:
                                protocol_sensor = ProtocolBinarySensor(
                                    self._device,
                                    protocol_name,
                                    protocol,
                                    attr,
                                    self.hass,
                                )
                                sensors.append(protocol_sensor)
                                self._created_protocol_sensors.add(sensor_key)
                                LOGGER.debug(
                                    "Created protocol sensor: %s.%s.%s (key: %s)",
                                    protocol_name,
                                    attr,
                                    self._device.device_id,
                                    sensor_key,
                                )
                            else:
                                LOGGER.debug(
                                    "Skipping duplicate protocol sensor: %s (already created)",
                                    sensor_key,
                                )

        # Add geolocation sensors if geoloc data is available
        if hasattr(self._device, "geoloc") and isinstance(self._device.geoloc, dict):
            geoloc = self._device.geoloc
            if "longitude" in geoloc:
                if "longitude" not in self._created_geoloc_sensors:
                    longitude_sensor = GeolocationSensor(
                        self._device,
                        "longitude",
                        self.hass,
                    )
                    sensors.append(longitude_sensor)
                    self._created_geoloc_sensors.add("longitude")
                    LOGGER.debug("Created geolocation longitude sensor")
                else:
                    LOGGER.debug("Skipping duplicate geolocation longitude sensor")

            if "latitude" in geoloc:
                if "latitude" not in self._created_geoloc_sensors:
                    latitude_sensor = GeolocationSensor(
                        self._device,
                        "latitude",
                        self.hass,
                    )
                    sensors.append(latitude_sensor)
                    self._created_geoloc_sensors.add("latitude")
                    LOGGER.debug("Created geolocation latitude sensor")
                else:
                    LOGGER.debug("Skipping duplicate geolocation latitude sensor")

        # Add clock sensors if clock data is available
        if hasattr(self._device, "clock") and isinstance(self._device.clock, dict):
            clock = self._device.clock
            for attr in ["clock", "source", "timezone", "summerOffset"]:
                if attr in clock:
                    if attr not in self._created_clock_sensors:
                        clock_sensor = ClockSensor(
                            self._device,
                            attr,
                            self.hass,
                        )
                        sensors.append(clock_sensor)
                        self._created_clock_sensors.add(attr)
                        LOGGER.debug("Created clock sensor: %s", attr)
                    else:
                        LOGGER.debug("Skipping duplicate clock sensor: %s", attr)

        # Add system status binary sensors and sensors
        # These are created automatically by get_sensors() from parent class
        # but we ensure they use the right device classes
        status_attrs = {
            "apiMode": None,
            "pltRegistered": None,
        }

        for attr, device_class in status_attrs.items():
            if hasattr(self._device, attr) and attr not in self._registered_sensors:
                value = getattr(self._device, attr)
                if isinstance(value, bool):
                    # Create binary sensor
                    binary_sensor = GenericBinarySensor(
                        self._device,
                        device_class,
                        attr,
                        attr,
                    )
                    binary_sensor.hass = self.hass
                    sensors.append(binary_sensor)
                    self._registered_sensors.append(attr)
                    LOGGER.debug("Created system status binary sensor: %s", attr)

        # Add bddStatus as a regular sensor (it's numeric)
        if (
            hasattr(self._device, "bddStatus")
            and "bddStatus" not in self._registered_sensors
        ):
            bdd_status_sensor = GenericSensor(
                self._device,
                None,  # device_class
                None,  # state_class
                "bddStatus",
                "bddStatus",
                None,  # unit
            )
            bdd_status_sensor.hass = self.hass
            sensors.append(bdd_status_sensor)
            self._registered_sensors.append("bddStatus")
            LOGGER.debug("Created system status sensor: bddStatus")

        return sensors


class HAEnergy(SensorEntity, HAEntity):
    """Representation of an Energy sensor."""

    _attr_has_entity_name = True
    _attr_entity_category = None
    entity_description: str

    _attr_should_poll = False
    _attr_device_class: SensorDeviceClass | None = None
    _attr_supported_features: int | None = None
    _attr_icon = "mdi:lightning-bolt"

    sensor_classes = {
        "energyInstantTotElec": SensorDeviceClass.CURRENT,
        "energyInstantTotElec_Min": SensorDeviceClass.CURRENT,
        "energyInstantTotElec_Max": SensorDeviceClass.CURRENT,
        "energyScaleTotElec_Min": SensorDeviceClass.CURRENT,
        "energyScaleTotElec_Max": SensorDeviceClass.CURRENT,
        "energyInstantTotElecP": SensorDeviceClass.POWER,
        "energyInstantTotElec_P_Min": SensorDeviceClass.POWER,
        "energyInstantTotElec_P_Max": SensorDeviceClass.POWER,
        "energyScaleTotElec_P_Min": SensorDeviceClass.POWER,
        "energyScaleTotElec_P_Max": SensorDeviceClass.POWER,
        "energyScaleDhwI": SensorDeviceClass.CURRENT,
        "energyScaleDhwP": SensorDeviceClass.POWER,
        "energyScaleHeatI": SensorDeviceClass.CURRENT,
        "energyScaleHeatP": SensorDeviceClass.POWER,
        "energyInstantTi1P": SensorDeviceClass.POWER,
        "energyInstantTi1P_Min": SensorDeviceClass.POWER,
        "energyInstantTi1P_Max": SensorDeviceClass.POWER,
        "energyScaleTi1P_Min": SensorDeviceClass.POWER,
        "energyScaleTi1P_Max": SensorDeviceClass.POWER,
        "energyInstantHeatP": SensorDeviceClass.POWER,
        "energyInstantDhwP": SensorDeviceClass.POWER,
        "energyInstantTi1I": SensorDeviceClass.CURRENT,
        "energyInstantTi1I_Min": SensorDeviceClass.CURRENT,
        "energyInstantTi1I_Max": SensorDeviceClass.CURRENT,
        "energyInstantHeatI": SensorDeviceClass.CURRENT,
        "energyInstantDhwI": SensorDeviceClass.CURRENT,
        "energyIndexTi1": SensorDeviceClass.ENERGY,
        "energyTotIndexWatt": SensorDeviceClass.ENERGY,
        "energyIndexCoolWatt": SensorDeviceClass.ENERGY,
        "energyIndexHeatWatt": SensorDeviceClass.ENERGY,
        "energyIndexECSWatt": SensorDeviceClass.ENERGY,
        "energyIndexHeatGas": SensorDeviceClass.ENERGY,
        "energyIndex": SensorDeviceClass.ENERGY,
        # The reported total gas index represents litres, not watt-hours.
        "energyIndex_GAS_TOTAL": SensorDeviceClass.GAS,
        "energyIndex_WATER_TOTAL": SensorDeviceClass.WATER,
        "energyDistrib": SensorDeviceClass.ENERGY,
        "outTemperature": SensorDeviceClass.TEMPERATURE,
        # Instant consumption reading (see energyInstant in
        # MessageHandler.parse_cmeta_data/parse_devices_cdata), suffix is the
        # cmeta "unit" enum value (e.g. ELEC_A, ELEC_W).
        "energyInstant_ELEC_A": SensorDeviceClass.CURRENT,
        "energyInstant_ELEC_W": SensorDeviceClass.POWER,
    }

    state_classes = {
        # Total increasing for energy counters
        "energyIndexTi1": SensorStateClass.TOTAL_INCREASING,
        "energyTotIndexWatt": SensorStateClass.TOTAL_INCREASING,
        "energyIndexCoolWatt": SensorStateClass.TOTAL_INCREASING,
        "energyIndexECSWatt": SensorStateClass.TOTAL_INCREASING,
        "energyIndexHeatWatt": SensorStateClass.TOTAL_INCREASING,
        "energyIndexHeatGas": SensorStateClass.TOTAL_INCREASING,
        "energyIndex": SensorStateClass.TOTAL_INCREASING,
        "energyDistrib": SensorStateClass.TOTAL_INCREASING,
        "energyInstant_ELEC_A": SensorStateClass.MEASUREMENT,
        "energyInstant_ELEC_W": SensorStateClass.MEASUREMENT,
        # Measurement for instant values
        "energyInstantTotElec": SensorStateClass.MEASUREMENT,
        "energyInstantTotElecP": SensorStateClass.MEASUREMENT,
        "energyScaleDhwI": SensorStateClass.MEASUREMENT,
        "energyScaleDhwP": SensorStateClass.MEASUREMENT,
        "energyScaleHeatI": SensorStateClass.MEASUREMENT,
        "energyScaleHeatP": SensorStateClass.MEASUREMENT,
        "energyInstantTi1P": SensorStateClass.MEASUREMENT,
        "energyInstantHeatP": SensorStateClass.MEASUREMENT,
        "energyInstantDhwP": SensorStateClass.MEASUREMENT,
        "energyInstantTi1I": SensorStateClass.MEASUREMENT,
        "energyInstantHeatI": SensorStateClass.MEASUREMENT,
        "energyInstantDhwI": SensorStateClass.MEASUREMENT,
        "outTemperature": SensorStateClass.MEASUREMENT,
        "energyInstantTotElec_Min": SensorStateClass.MEASUREMENT,
        "energyInstantTotElec_Max": SensorStateClass.MEASUREMENT,
        "energyScaleTotElec_Min": SensorStateClass.MEASUREMENT,
        "energyScaleTotElec_Max": SensorStateClass.MEASUREMENT,
        "energyInstantTotElec_P_Min": SensorStateClass.MEASUREMENT,
        "energyInstantTotElec_P_Max": SensorStateClass.MEASUREMENT,
        "energyScaleTotElec_P_Min": SensorStateClass.MEASUREMENT,
        "energyScaleTotElec_P_Max": SensorStateClass.MEASUREMENT,
        "energyInstantTi1P_Min": SensorStateClass.MEASUREMENT,
        "energyInstantTi1P_Max": SensorStateClass.MEASUREMENT,
        "energyScaleTi1P_Min": SensorStateClass.MEASUREMENT,
        "energyScaleTi1P_Max": SensorStateClass.MEASUREMENT,
        "energyInstantTi1I_Min": SensorStateClass.MEASUREMENT,
        "energyInstantTi1I_Max": SensorStateClass.MEASUREMENT,
    }

    units = {
        "energyInstantTotElec": UnitOfElectricCurrent.AMPERE,
        "energyInstantTotElec_Min": UnitOfElectricCurrent.AMPERE,
        "energyInstantTotElec_Max": UnitOfElectricCurrent.AMPERE,
        "energyScaleTotElec_Min": UnitOfElectricCurrent.AMPERE,
        "energyScaleTotElec_Max": UnitOfElectricCurrent.AMPERE,
        "energyInstantTotElecP": UnitOfPower.WATT,
        "energyInstantTotElec_P_Min": UnitOfPower.WATT,
        "energyInstantTotElec_P_Max": UnitOfPower.WATT,
        "energyScaleTotElec_P_Min": UnitOfPower.WATT,
        "energyScaleTotElec_P_Max": UnitOfPower.WATT,
        "energyScaleDhwI": UnitOfElectricCurrent.AMPERE,
        "energyScaleDhwP": UnitOfPower.WATT,
        "energyScaleHeatI": UnitOfElectricCurrent.AMPERE,
        "energyScaleHeatP": UnitOfPower.WATT,
        "energyInstantTi1P": UnitOfPower.WATT,
        "energyInstantTi1P_Min": UnitOfPower.WATT,
        "energyInstantTi1P_Max": UnitOfPower.WATT,
        "energyScaleTi1P_Min": UnitOfPower.WATT,
        "energyScaleTi1P_Max": UnitOfPower.WATT,
        "energyInstantHeatP": UnitOfPower.WATT,
        "energyInstantDhwP": UnitOfPower.WATT,
        "energyInstantTi1I": UnitOfElectricCurrent.AMPERE,
        "energyInstantTi1I_Min": UnitOfElectricCurrent.AMPERE,
        "energyInstantTi1I_Max": UnitOfElectricCurrent.AMPERE,
        "energyScaleTi1I_Min": UnitOfElectricCurrent.AMPERE,
        "energyScaleTi1I_Max": UnitOfElectricCurrent.AMPERE,
        "energyInstantHeatI": UnitOfElectricCurrent.AMPERE,
        "energyInstantDhwI": UnitOfElectricCurrent.AMPERE,
        "energyIndexTi1": UnitOfEnergy.WATT_HOUR,
        "energyTotIndexWatt": UnitOfEnergy.WATT_HOUR,
        "energyIndexCoolWatt": UnitOfEnergy.WATT_HOUR,
        "energyIndexHeatWatt": UnitOfEnergy.WATT_HOUR,
        "energyIndexECSWatt": UnitOfEnergy.WATT_HOUR,
        "energyIndexHeatGas": UnitOfEnergy.WATT_HOUR,
        "energyIndex": UnitOfEnergy.WATT_HOUR,
        "energyIndex_GAS_TOTAL": "L",
        "energyIndex_WATER_TOTAL": "L",
        "energyDistrib": UnitOfEnergy.WATT_HOUR,
        "outTemperature": UnitOfTemperature.CELSIUS,
        "energyInstant_ELEC_A": UnitOfElectricCurrent.AMPERE,
        "energyInstant_ELEC_W": UnitOfPower.WATT,
    }

    def __init__(self, device: TydomEnergy, hass) -> None:
        """Initialize HAEnergy."""
        self.hass = hass
        self._device = device
        # Note: _ha_device is set in async_added_to_hass (not in __init__)
        # to comply with Home Assistant best practices for disabled entities
        self._attr_unique_id = f"{self._device.device_id}_energy"
        self._attr_name = None  # primary entity inherits device name
        self._registered_sensors = []

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        if hasattr(self._device, "softVersion"):
            sw_version = getattr(self._device, "softVersion", None)
            if sw_version is not None:
                info["sw_version"] = str(sw_version)
        return self._enrich_device_info(info)


class HACover(CoverEntity, HAEntity):
    """Representation of a Cover."""

    _attr_should_poll = False
    _attr_supported_features: CoverEntityFeature = CoverEntityFeature(0)
    _attr_device_class = CoverDeviceClass.SHUTTER
    _attr_icon = "mdi:window-shutter"
    _attr_has_entity_name = True

    def __init__(self, device: TydomShutter, hass) -> None:
        """Initialize the sensor."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_cover"
        self._attr_name = None  # primary entity inherits device name
        self._registered_sensors = []
        if self._device.device_type == "awning":
            self._attr_device_class = CoverDeviceClass.AWNING
            self._attr_icon = "mdi:awning-outline"
        # NOTE: supported_features is intentionally NOT computed here.
        # It is exposed as a dynamic property below so that OPEN/CLOSE/STOP/
        # SET_POSITION/SET_TILT_POSITION reflect the *current* device state.
        # Computing it once in __init__ froze the flags whenever the first
        # /devices/data frame for the endpoint arrived without a "position"
        # element (validity != "upToDate" or only positionCmd present), which
        # left the cover with no controls even though the position later showed
        # up as a diagnostic sensor.

    async def async_added_to_hass(self) -> None:
        """Register an update callback so the cover refreshes on every push.

        HACover inherits from (CoverEntity, HAEntity). Because CoverEntity's
        base (homeassistant Entity) defines async_added_to_hass, it shadows
        HAEntity.async_added_to_hass in the MRO, so the mixin's callback
        registration never runs. The cover therefore relied solely on the
        shared `_device._ha_device` pointer for refreshes -- but every
        diagnostic GenericSensor overwrites that pointer in its own
        async_added_to_hass. Once a sensor (e.g. the auto-created "position"
        sensor) stole the pointer, the cover stopped refreshing and its
        position froze, while the diagnostic sensor kept updating.

        Registering our own callback here -- exactly like the sensors do --
        makes publish_updates() refresh the cover on every device push,
        independently of which entity currently owns `_ha_device`.
        """
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the registered callback when the entity is removed."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def supported_features(self) -> CoverEntityFeature:
        """Return the dynamically computed supported features.

        Movement commands (OPEN/CLOSE/STOP) rely on positionCmd via
        up()/down()/stop() and are always valid for a shutter/awning, so they
        do not depend on position feedback being present. SET_POSITION is added
        only when a writable "position" attribute exists, and SET_TILT_POSITION
        only when a "slope" attribute exists.
        """
        features = (
            CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
        )
        if hasattr(self._device, "position") and self._is_attribute_writable(
            "position"
        ):
            features |= CoverEntityFeature.SET_POSITION
        if hasattr(self._device, "slope"):
            features |= CoverEntityFeature.SET_TILT_POSITION
        return features

    @property
    def device_info(self) -> DeviceInfo:
        """Information about this entity/device."""
        device_info = self._get_device_info()
        name = getattr(self, "name", None)
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": str(name) if name is not None else self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    @property
    def current_cover_position(self) -> int | None:
        """Return the current position of the cover."""
        return self._read_position()

    def _read_position(self) -> int | None:
        """Return the device position as a clamped int, or None.

        Tydom occasionally serializes numeric values as strings, so coerce
        defensively rather than handing HA a str (which prevents the cover
        card from rendering the position).
        """
        if not hasattr(self._device, "position"):
            return None
        raw = getattr(self._device, "position", None)
        if raw is None:
            return None
        try:
            value = int(float(raw))
        except (TypeError, ValueError):
            return None
        value = max(0, min(100, value))
        return self._device.position_from_tydom(value)

    @property
    def is_closed(self) -> bool | None:
        """Return if the cover is closed (position 0), or None if unknown."""
        position = self._read_position()
        if position is None:
            return None
        return position == 0

    @property
    def current_cover_tilt_position(self) -> int | None:
        """Return the current tilt position of the cover."""
        if hasattr(self._device, "slope"):
            return getattr(self._device, "slope", None)
        else:
            return None

    @property
    def icon(self) -> str:
        """Return the icon for the cover based on position."""
        if self._device.device_type == "awning":
            return "mdi:awning-outline"
        position = self.current_cover_position
        if position is None:
            return "mdi:window-shutter"
        if position == 0:
            return "mdi:window-shutter"
        elif position == 100:
            return "mdi:window-shutter-open"
        else:
            return "mdi:window-shutter"

    # @property
    # def is_closing(self) -> bool:
    #    """Return if the cover is closing or not."""
    #    return self._device.moving < 0

    # @property
    # def is_opening(self) -> bool:
    #    """Return if the cover is opening or not."""
    #    return self._device.moving > 0

    # These methods allow HA to tell the actual device what to do. In this case, move
    # the cover to the desired position, or open and close it all the way.
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        await self._device.open()

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the cover."""
        await self._device.close()

    async def async_stop_cover(self, **kwargs):
        """Stop the cover."""
        await self._device.stop()

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Set the cover's position."""
        # Check if position is writable
        if not self._is_attribute_writable("position"):
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError("La position n'est pas modifiable pour ce device")
        await self._device.set_position(kwargs[ATTR_POSITION])

    def _is_attribute_writable(self, attribute_name: str) -> bool:
        """Check if an attribute is writable based on metadata permissions."""
        if not hasattr(self._device, "_metadata") or self._device._metadata is None:
            return True  # Default to writable if no metadata
        if attribute_name not in self._device._metadata:
            return True  # Default to writable if attribute not in metadata
        metadata = self._device._metadata[attribute_name]
        permission = metadata.get("permission", "rw")
        return "w" in permission.lower()

    def _is_attribute_readable(self, attribute_name: str) -> bool:
        """Check if an attribute is readable based on metadata permissions."""
        if not hasattr(self._device, "_metadata") or self._device._metadata is None:
            return True  # Default to readable if no metadata
        if attribute_name not in self._device._metadata:
            return True  # Default to readable if attribute not in metadata
        metadata = self._device._metadata[attribute_name]
        permission = metadata.get("permission", "rw")
        return "r" in permission.lower()

    def _get_permissions_for_attributes(
        self, attribute_names: list[str]
    ) -> dict[str, dict[str, bool]]:
        """Get permissions (readable/writable) for a list of attributes.

        Returns:
            Dict mapping attribute names to permission dicts with 'readable' and 'writable' keys

        """
        permissions = {}
        for attr_name in attribute_names:
            permissions[attr_name] = {
                "readable": self._is_attribute_readable(attr_name),
                "writable": self._is_attribute_writable(attr_name),
            }
        return permissions

    def _get_controlled_by_scenes(self) -> list[dict[str, Any]]:
        """Get list of scenes that control this device.

        Returns:
            List of dicts with scene information (scene_id, scene_name, entity_id)

        """
        controlled_by = []
        hub_instance = self._get_hub()

        if hub_instance and hasattr(hub_instance, "devices"):
            device_id = getattr(self._device, "device_id", None)
            if not device_id:
                return controlled_by

            # Check all scenes to see if they control this device
            for _id, device in hub_instance.devices.items():
                if isinstance(device, TydomScene):
                    affected_device_ids = self._get_scene_affected_device_ids(device)
                    if device_id in affected_device_ids:
                        scene_info = {
                            "scene_id": getattr(device, "scene_id", None)
                            or str(device.device_id),
                            "scene_name": getattr(
                                device, "device_name", "Unknown Scene"
                            ),
                        }

                        # Try to get entity_id
                        if (
                            hasattr(hub_instance, "ha_devices")
                            and device.device_id in hub_instance.ha_devices
                        ):
                            ha_scene = hub_instance.ha_devices[device.device_id]
                            if hasattr(ha_scene, "entity_id"):
                                scene_info["entity_id"] = ha_scene.entity_id

                        controlled_by.append(scene_info)

        return controlled_by

    def _get_scene_affected_device_ids(self, scene_device: TydomScene) -> set[str]:
        """Get affected device IDs from a scene device.

        Args:
            scene_device: TydomScene device

        Returns:
            Set of device IDs affected by the scene

        """
        affected_ids = set()

        # Get grpAct
        grp_act = getattr(scene_device, "grpAct", None)
        if grp_act and isinstance(grp_act, list):
            from .tydom.MessageHandler import groups_data

            for grp_action in grp_act:
                if isinstance(grp_action, dict):
                    grp_id = grp_action.get("id")
                    if grp_id:
                        grp_id_str = str(grp_id)
                        if grp_id_str in groups_data:
                            group_info = groups_data[grp_id_str]
                            device_ids = group_info.get("devices", [])
                            affected_ids.update(device_ids)

        # Get epAct
        ep_act = getattr(scene_device, "epAct", None)
        if ep_act and isinstance(ep_act, list):
            for ep_action in ep_act:
                if isinstance(ep_action, dict):
                    ep_id = ep_action.get("id")
                    if ep_id:
                        affected_ids.add(str(ep_id))

        return affected_ids

    def _enrich_extra_state_attributes(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Enrich extra_state_attributes with common attributes like controlled_by_scenes.

        Args:
            attrs: Dictionary of attributes to enrich

        Returns:
            Enriched attributes dictionary

        """
        # Add controlled_by_scenes if not already present
        if "controlled_by_scenes" not in attrs:
            controlled_by = self._get_controlled_by_scenes()
            if controlled_by:
                attrs["controlled_by_scenes"] = controlled_by

        return attrs

    async def async_open_cover_tilt(self, **kwargs):
        """Open the cover tilt."""
        await self._device.slope_open()

    async def async_close_cover_tilt(self, **kwargs):
        """Close the cover tilt."""
        await self._device.slope_close()

    async def async_set_cover_tilt_position(self, **kwargs):
        """Move the cover tilt to a specific position."""
        await self._device.set_slope_position(kwargs[ATTR_TILT_POSITION])

    async def async_stop_cover_tilt(self, **kwargs):
        """Stop the cover tilt."""
        await self._device.slope_stop()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes including permissions."""
        attrs: dict[str, Any] = {}

        # Add permissions for main attributes
        main_attrs = ["position", "slope", "positionCmd", "slopeCmd"]
        permissions = self._get_permissions_for_attributes(main_attrs)
        if permissions:
            attrs["permissions"] = permissions

        # Add controlled_by_scenes
        controlled_by = self._get_controlled_by_scenes()
        if controlled_by:
            attrs["controlled_by_scenes"] = controlled_by

        return attrs


class HASmoke(BinarySensorEntity, HAEntity):
    """Representation of an Smoke sensor."""

    _attr_should_poll = False
    _attr_supported_features: int | None = None
    _attr_icon = "mdi:smoke-detector"
    _attr_has_entity_name = True
    consumed_attrs = frozenset({"techSmokeDefect"})

    def __init__(self, device: TydomSmoke, hass) -> None:
        """Initialize TydomSmoke."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_smoke"
        self._attr_name = None  # primary entity inherits device name
        self._state = False
        self._registered_sensors = []
        # This is the detector's primary entity. Keep it visible as a smoke
        # sensor; independent diagnostics such as battDefect remain available.
        self._attr_device_class = BinarySensorDeviceClass.SMOKE

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def is_on(self) -> bool:
        """Return the state of the sensor."""
        if hasattr(self._device, "techSmokeDefect"):
            return bool(getattr(self._device, "techSmokeDefect", False))
        return False

    @property
    def device_info(self):
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        attrs: dict[str, Any] = {}
        # HASmoke doesn't need scene enrichment, just return basic attributes
        return attrs


class HaClimate(RestoreEntity, ClimateEntity, HAEntity):
    """A climate entity."""

    _attr_should_poll = False
    _attr_icon = "mdi:thermostat"
    _attr_has_entity_name = True

    sensor_classes = {
        "temperature": SensorDeviceClass.TEMPERATURE,
        "outTemperature": SensorDeviceClass.TEMPERATURE,
        "battLevel": SensorDeviceClass.BATTERY,
        "hygroIn": SensorDeviceClass.HUMIDITY,
    }

    state_classes = {
        "temperature": SensorStateClass.MEASUREMENT,
        "outTemperature": SensorStateClass.MEASUREMENT,
        "ambientTemperature": SensorStateClass.MEASUREMENT,
        "battLevel": SensorStateClass.MEASUREMENT,
        "hygroIn": SensorStateClass.MEASUREMENT,
    }

    units = {
        "temperature": UnitOfTemperature.CELSIUS,
        "outTemperature": UnitOfTemperature.CELSIUS,
        "ambientTemperature": UnitOfTemperature.CELSIUS,
        "hygroIn": PERCENTAGE,
    }

    def __init__(self, device: TydomBoiler, hass) -> None:
        """Initialize Climate."""
        super().__init__()
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_climate"
        # All climates are primary controls, including area-derived ones now
        # grouped under the physical controller. HA lists primary controls first.
        self._attr_name = None
        self._enable_turn_on_off_backwards_compatibility = False
        self._last_confirmed_targets: dict[HVACMode, float] = {}
        self._last_general_mode: str | None = None

        self.dict_modes_ha_to_dd = {
            HVACMode.COOL: "COOLING",
            HVACMode.HEAT: "NORMAL",
            HVACMode.OFF: "STOP",
            HVACMode.FAN_ONLY: "VENTILATING",
            HVACMode.DRY: "DRYING",
        }
        self.dict_modes_dd_to_ha = {
            "COOLING": HVACMode.COOL,
            "ANTI_FROST": HVACMode.AUTO,
            "NORMAL": HVACMode.HEAT,
            "HEATING": HVACMode.HEAT,
            "STOP": HVACMode.OFF,
            "AUTO": HVACMode.AUTO,
            "VENTILATING": HVACMode.FAN_ONLY,
            "DRYING": HVACMode.DRY,
        }

        if (
            self._device._metadata is not None
            and "hvacMode" in self._device._metadata
            and "AUTO" in self._device._metadata["hvacMode"]["enum_values"]
        ):
            self.dict_modes_ha_to_dd[HVACMode.AUTO] = "AUTO"
        elif (
            self._device._metadata is not None
            and "hvacMode" in self._device._metadata
            and "ANTI_FROST" in self._device._metadata["hvacMode"]["enum_values"]
        ):
            self.dict_modes_ha_to_dd[HVACMode.AUTO] = "ANTI_FROST"
        else:
            self.dict_modes_ha_to_dd[HVACMode.AUTO] = "AUTO"

        if hasattr(self._device, "minSetpoint"):
            min_setpoint = getattr(self._device, "minSetpoint", None)
            if min_setpoint is not None:
                self._attr_min_temp = float(min_setpoint)

        if hasattr(self._device, "maxSetpoint"):
            max_setpoint = getattr(self._device, "maxSetpoint", None)
            if max_setpoint is not None:
                self._attr_max_temp = float(max_setpoint)

        self._attr_supported_features = (
            self._attr_supported_features
            | ClimateEntityFeature.TURN_OFF
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TARGET_TEMPERATURE
        )

        if (
            self._device._metadata is not None
            and "thermicLevel" in self._device._metadata
            and (
                "NORMAL" in self._device._metadata["thermicLevel"]
                or "AUTO" in self._device._metadata["thermicLevel"]
            )
        ):
            self.dict_modes_ha_to_dd[HVACMode.HEAT] = "AUTO"

        # Initialize preset modes
        self._attr_preset_modes = []
        # Add presets from both registers.  Some zone thermostats expose a
        # write-only `comfortMode` command alongside the read/write
        # `thermicLevel` state register.  Looking at `comfortMode` exclusively
        # hides the actual thermic levels (including ANTI_FROST).
        metadata = self._device._metadata or {}

        def add_preset(mode: str) -> None:
            if mode == "ANTI_FROST":
                mode = PRESET_AWAY
            if mode not in self._attr_preset_modes:
                self._attr_preset_modes.append(mode)

        comfort_mode = metadata.get("comfortMode", {})
        for mode in comfort_mode.get("enum_values", []):
            if mode not in ["HEATING", "COOLING", "STOP", "NO_REGUL"]:
                add_preset(mode)

        thermic_level = metadata.get("thermicLevel", {})
        thermic_level_values = thermic_level.get("enum_values", [])
        # NO_REGUL is an internal TYDOM state, not a user-selectable preset.
        # When reported, the live state can legitimately resolve to
        # PRESET_NONE; remember this capability so only these entities expose
        # the corresponding "no preset" option.
        self._has_no_regul_thermic_level = "NO_REGUL" in thermic_level_values
        self._has_no_regul_preset = self._has_no_regul_thermic_level or (
            "NO_REGUL" in comfort_mode.get("enum_values", [])
        )
        for mode in thermic_level_values:
            if mode not in ["STOP", "AUTO", "NO_REGUL"]:
                add_preset(mode)

        # Add common presets if available
        if not self._attr_preset_modes:
            # Default presets if none found in metadata
            if hasattr(self._device, "comfortMode") or hasattr(
                self._device, "thermicLevel"
            ):
                self._attr_preset_modes = ["NORMAL", "ECO", "COMFORT"]

        # Add PRESET_NONE if we have presets
        if self._attr_preset_modes:
            self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE

        self._attr_hvac_modes = [
            HVACMode.OFF,
            HVACMode.AUTO,
        ]

        if self._is_area_controlled:
            area_modes = self._device.area_hvac_modes()
            self._attr_hvac_modes = [HVACMode.OFF]
            if "HEATING" in area_modes or "NORMAL" in area_modes:
                self._attr_hvac_modes.append(HVACMode.HEAT)
            if "COOLING" in area_modes:
                self._attr_hvac_modes.append(HVACMode.COOL)

        if (
            HVACMode.COOL not in self._attr_hvac_modes
            and self._device._metadata is not None
            and (
                (
                    "comfortMode" in self._device._metadata
                    and "COOLING"
                    in self._device._metadata["comfortMode"]["enum_values"]
                )
                or (
                    "hvacMode" in self._device._metadata
                    and "COOLING" in self._device._metadata["hvacMode"]["enum_values"]
                )
            )
        ):
            self._attr_hvac_modes.append(HVACMode.COOL)

        if (
            HVACMode.HEAT not in self._attr_hvac_modes
            and self._device._metadata is not None
            and (
                (
                    "comfortMode" in self._device._metadata
                    and "HEATING"
                    in self._device._metadata["comfortMode"]["enum_values"]
                )
                or (
                    "hvacMode" in self._device._metadata
                    and "HEATING" in self._device._metadata["hvacMode"]["enum_values"]
                )
            )
        ):
            self._attr_hvac_modes.append(HVACMode.HEAT)

        # A thermostat driven by a writable comfortMode accepts only
        # STOP/HEATING/COOLING (the gateway's /events/home/hvac support list
        # excludes AUTO), so do not offer HVACMode.AUTO for it unless a
        # dedicated hvacMode register advertises an AUTO value. (#463)
        if HVACMode.AUTO in self._attr_hvac_modes and self._device._metadata:
            comfort_mode = self._device._metadata.get("comfortMode")
            hvac_mode_meta = self._device._metadata.get("hvacMode")
            comfort_is_writable = isinstance(
                comfort_mode, dict
            ) and "w" in comfort_mode.get("permission", "")
            hvac_mode_has_auto = isinstance(
                hvac_mode_meta, dict
            ) and "AUTO" in hvac_mode_meta.get("enum_values", [])
            if comfort_is_writable and not hvac_mode_has_auto:
                self._attr_hvac_modes.remove(HVACMode.AUTO)

        self._registered_sensors = []
        if self._device.device_id.endswith("_area_climate"):
            # The source passive controller already exposes these as sensors;
            # keep them only as the climate entity's current temperature.
            self._registered_sensors.extend(["temperature", "ambientTemperature"])

        if (
            self._device._metadata is not None
            and "setpoint" in self._device._metadata
            and "min" in self._device._metadata["setpoint"]
        ):
            self._attr_min_temp = self._device._metadata["setpoint"]["min"]

        if (
            self._device._metadata is not None
            and "setpoint" in self._device._metadata
            and "max" in self._device._metadata["setpoint"]
        ):
            self._attr_max_temp = self._device._metadata["setpoint"]["max"]

        # Fil-pilote (pilot-wire) electric heater, e.g. Delta Dore RF 6600 FP
        # (X3D). These zones expose hvacMode and thermicLevel but no usable
        # setpoint metadata. The pilot-wire order is carried by thermicLevel
        # (STOP=Off, ANTI_FROST=Frost protection, ECO=Eco, COMFORT=Comfort);
        # the Tydom box schedule and the native Delta Dore app both drive that
        # register while hvacMode stays NORMAL. So we model OFF + HEAT with
        # comfort/eco/away presets, all mapped onto thermicLevel; there is no
        # setpoint to drive.
        #
        # Verified metadata on live RF 6600 FP zones (Tydom 1.0):
        #   hvacMode:     enum [NORMAL, STOP, ANTI_FROST], rw
        #   thermicLevel: enum [ECO, MODERATO, MEDIO, COMFORT, STOP,
        #                 ANTI_FROST], rw
        #   comfortMode:  enum [STOP, HEATING], WRITE-ONLY command register
        #   setpoint:     absent
        # Only COOLING identifies an AC unit; HEATING must NOT disqualify,
        # because the write-only comfortMode [STOP, HEATING] register above is
        # a pilot-wire trait, not an AC mode enum. Real thermostats expose a
        # setpoint and never carry the thermicLevel order register, so they
        # keep their previous behaviour intact.
        metadata = self._device._metadata
        setpoint_attributes = ("setpoint", "heatSetpoint", "coolSetpoint")
        if not self._device.uses_area_local_mode:
            setpoint_attributes += ("heatingSetpoint",)
        has_setpoint_meta = metadata is not None and any(
            attr in metadata and ("min" in metadata[attr] or "max" in metadata[attr])
            for attr in setpoint_attributes
        )
        # The metadata endpoint is not guaranteed to be available when HA builds
        # the entity.  TYWELL Control and Typass ATL zones nevertheless expose
        # their writable setpoint and its bounds in /devices/data.  Treat that as
        # an authoritative setpoint capability too; otherwise those zones are
        # wrongly presented as pilot-wire heaters and lose their temperature
        # control entirely.
        has_live_setpoint = any(
            getattr(self._device, attribute, None) is not None
            for attribute in setpoint_attributes
        )
        has_live_setpoint_bounds = any(
            getattr(self._device, attribute, None) is not None
            for attribute in (
                "minSetpoint",
                "maxSetpoint",
                "minHeatSetpoint",
                "maxHeatSetpoint",
                "minCoolSetpoint",
                "maxCoolSetpoint",
            )
        )
        has_cool_enum_meta = metadata is not None and any(
            isinstance(metadata.get(attr), dict)
            and "COOLING" in metadata[attr].get("enum_values", [])
            for attr in ("comfortMode", "hvacMode", "thermicLevel")
        )
        # Check the device attribute as well as the metadata: /devices/meta
        # can be parsed after the device object got created (the metadata
        # reference is never backfilled on later updates), so the detection
        # must not depend on that ordering.
        has_thermic_level = hasattr(self._device, "thermicLevel") or (
            metadata is not None and "thermicLevel" in metadata
        )
        has_pilot_wire_command = hasattr(self._device, "hvacMode") or hasattr(
            self._device, "authorization"
        )
        # X3D heating zones behind a TYDOM HOME carry their whole state in one
        # read/write `localMode` register (NORMAL | ANTI_FROST | STOP |
        # ABSENCE).  `authorization` and `comfortMode` only carry the
        # installation-wide season (STOP/HEATING) and stay HEATING while a zone
        # is switched off, so neither can yield the zone's own mode.  Frost
        # protection is the order the app sends when a zone is switched off: it
        # is armed permanently and cannot be lifted, so it reads as off here.
        #
        # Both permissions are required: the register is written to drive the
        # zone and read back to report its state, so a write-only register
        # cannot serve here.
        local_mode_meta = (metadata or {}).get("localMode")
        local_mode_permission = (
            local_mode_meta.get("permission", "")
            if isinstance(local_mode_meta, dict)
            else ""
        )
        comfort_mode_meta = (metadata or {}).get("comfortMode")
        comfort_mode_values = (
            set(comfort_mode_meta.get("enum_values") or [])
            if isinstance(comfort_mode_meta, dict)
            else set()
        )
        thermic_level_meta = (metadata or {}).get("thermicLevel")
        thermic_level_values = (
            set(thermic_level_meta.get("enum_values") or [])
            if isinstance(thermic_level_meta, dict)
            else set()
        )
        # RF6600FP endpoints can advertise the X3D localMode enum even though
        # pilot-wire orders are driven through thermicLevel. Require the full
        # writable capability signature so other climate profiles keep their
        # existing localMode, setpoint, and reversible paths.
        self._uses_comfort_mode_pilot_wire = (
            not self._is_area_controlled
            and "r" in local_mode_permission
            and "w" in local_mode_permission
            and {"NORMAL", "STOP", "ANTI_FROST", "ABSENCE"}.issubset(
                set(local_mode_meta.get("enum_values") or [])
            )
            and isinstance(comfort_mode_meta, dict)
            and "w" in comfort_mode_meta.get("permission", "")
            and {"STOP", "HEATING"}.issubset(comfort_mode_values)
            and isinstance(thermic_level_meta, dict)
            and {"r", "w"}.issubset(set(thermic_level_meta.get("permission", "")))
            and {"COMFORT", "ECO", "ANTI_FROST", "STOP"}.issubset(thermic_level_values)
            and "AUTO" not in thermic_level_values
            and not has_setpoint_meta
            and not has_live_setpoint
            and not has_cool_enum_meta
        )
        setpoint_meta = (metadata or {}).get("setpoint")
        setpoint_permission = (
            setpoint_meta.get("permission", "")
            if isinstance(setpoint_meta, dict)
            else ""
        )
        self._local_mode_off_value = (
            "STOP"
            if self._device.uses_area_local_mode
            or (
                isinstance(local_mode_meta, dict)
                and "STOP" in local_mode_meta.get("enum_values", [])
                and "w" in setpoint_permission
            )
            else "ANTI_FROST"
        )
        self._local_mode_values = (
            list(local_mode_meta.get("enum_values") or [])
            if isinstance(local_mode_meta, dict)
            and "r" in local_mode_permission
            and "w" in local_mode_permission
            else []
        )
        self._uses_local_mode = self._device.uses_area_local_mode or (
            "NORMAL" in self._local_mode_values
            and "ANTI_FROST" in self._local_mode_values
            # `localMode` is not unique to these zones: area attributes use the
            # same name with LOCAL_SETPOINT for temporary overrides on
            # TRV-backed areas and Typass ATL zones.  Area-derived entities
            # build their mode list from area_hvac_modes() above, which can
            # include COOL, so they must keep it.
            and not self._is_area_controlled
            # Reversible zones (heat pump / AC) reach [off, heat, cool] above
            # from their own enum metadata.  Frost protection is a preset on
            # those, not an off state, and collapsing them here would drop
            # cooling altogether — see #453 / #455.
            and HVACMode.COOL not in self._attr_hvac_modes
            and not self._uses_comfort_mode_pilot_wire
        )
        thermic_level_meta = (metadata or {}).get("thermicLevel")
        thermic_level_permission = (
            thermic_level_meta.get("permission", "")
            if isinstance(thermic_level_meta, dict)
            else ""
        )
        thermic_level_values = (
            set(thermic_level_meta.get("enum_values") or [])
            if isinstance(thermic_level_meta, dict)
            else set()
        )
        # Some thermostats expose both registers: localMode carries the
        # thermostat's on/off and absence state, while thermicLevel carries
        # user-selectable Eco/Comfort/Auto levels. Limit this path to
        # non-area devices with the complete writable capability signature.
        self._uses_local_mode_thermic_presets = (
            self._uses_local_mode
            and not self._is_area_controlled
            and "r" in thermic_level_permission
            and "w" in thermic_level_permission
            and {"AUTO", "ECO", "COMFORT"}.issubset(thermic_level_values)
        )
        use_mode_meta = (metadata or {}).get("useMode")
        use_mode_permission = (
            use_mode_meta.get("permission", "")
            if isinstance(use_mode_meta, dict)
            else ""
        )
        use_mode_values = (
            set(use_mode_meta.get("enum_values") or [])
            if isinstance(use_mode_meta, dict)
            else set()
        )
        heat_setpoint_meta = (metadata or {}).get("heatSetpoint")
        override_setpoint_meta = (metadata or {}).get("overrideSetpoint")
        override_time_meta = (metadata or {}).get("overrideRemainingTime")
        # A TYPASS ATL boiler can report the same override registers as an
        # RF7110.  On the captured TYPASS profile, anticipation is writable
        # and both heat limits are read-only. Keep its established local-mode
        # behaviour instead of treating its SCHED state as the RF7110 Auto.
        anticipation_meta = (metadata or {}).get("anticipation")
        min_heat_meta = (metadata or {}).get("minHeatSetpoint")
        max_heat_meta = (metadata or {}).get("maxHeatSetpoint")
        typass_local_mode_profile = (
            self._device.device_type == "boiler"
            and isinstance(anticipation_meta, dict)
            and "w" in anticipation_meta.get("permission", "")
            and all(
                isinstance(item, dict) and item.get("permission") == "r"
                for item in (min_heat_meta, max_heat_meta)
            )
        )
        self._uses_scheduled_local_mode = (
            self._uses_local_mode
            and not self._is_area_controlled
            and not self._device.uses_area_local_mode
            and isinstance(heat_setpoint_meta, dict)
            and {"r", "w"}.issubset(heat_setpoint_meta.get("permission", ""))
            # RF7110 exposes overrideThermicLevel too. Only bypass the
            # pilot-wire guard when the complete temperature override exists.
            and (
                "overrideThermicLevel" not in (metadata or {})
                or (
                    not typass_local_mode_profile
                    and "OVERRIDE" in use_mode_values
                    and isinstance(override_setpoint_meta, dict)
                    and "w" in override_setpoint_meta.get("permission", "")
                    and isinstance(override_time_meta, dict)
                    and {"r", "w"}.issubset(override_time_meta.get("permission", ""))
                )
            )
            and {"STOP", "ABSENCE"}.issubset(self._local_mode_values)
            and {"r", "w"}.issubset(use_mode_permission)
            and {"SCHED", "MANUAL"}.issubset(use_mode_values)
        )
        self._supports_scheduled_temperature_override = (
            self._uses_scheduled_local_mode
            and "OVERRIDE" in use_mode_values
            and isinstance(heat_setpoint_meta, dict)
            and "w" in heat_setpoint_meta.get("permission", "")
            and isinstance(override_setpoint_meta, dict)
            and "w" in override_setpoint_meta.get("permission", "")
            and isinstance(override_time_meta, dict)
            and {"r", "w"}.issubset(override_time_meta.get("permission", ""))
        )
        # A zone that carries localMode is driven through it exclusively.  It
        # would otherwise also satisfy the pilot-wire test when it exposes no
        # setpoint, and the two paths disagree: most properties check
        # _is_filpilote first and would read and write thermicLevel, bypassing
        # localMode entirely.
        self._is_filpilote = (
            not self._uses_local_mode
            and has_pilot_wire_command
            and has_thermic_level
            and not has_setpoint_meta
            and not has_live_setpoint
            and not has_live_setpoint_bounds
            and not has_cool_enum_meta
        )

        # The Tybox Home RF 210 / PAC profile exposes a writable localMode
        # (NORMAL, STOP, ANTI_FROST, ABSENCE), a SCHED useMode, and the
        # internal thermicLevel NO_REGUL marker. Use localMode to keep ABSENCE
        # distinct from ANTI_FROST, and STOP for the HVAC state. Requiring the
        # full capability set keeps X3D heating-only, fil-pilote, and
        # Tywell/Typass area climate profiles on their existing paths. Do not
        # expose ANTI_FROST as a selectable preset: live testing showed TYDOM
        # restoring the schedule after a localMode-only write.
        local_mode_meta = metadata.get("localMode", {})
        use_mode_meta = metadata.get("useMode", {})
        local_mode_values = (
            set(local_mode_meta.get("enum_values", []))
            if isinstance(local_mode_meta, dict)
            else set()
        )
        self._uses_local_mode_presets = (
            not self._is_filpilote
            and not self._uses_local_mode
            and not self._device.is_area_trv
            and not self._device.is_derived_area_climate
            and self._has_no_regul_thermic_level
            and (has_setpoint_meta or has_live_setpoint)
            and isinstance(local_mode_meta, dict)
            and "r" in local_mode_meta.get("permission", "")
            and "w" in local_mode_meta.get("permission", "")
            and {"NORMAL", "STOP", "ANTI_FROST", "ABSENCE"}.issubset(local_mode_values)
            and isinstance(use_mode_meta, dict)
            and "SCHED" in use_mode_meta.get("enum_values", [])
        )
        if self._uses_local_mode_presets:
            # Away is the only additional preset whose write has been verified.
            # Frost remains visible in the existing local-mode diagnostic until
            # TYDOM's complete command sequence can be confirmed.
            self._attr_preset_modes = [PRESET_AWAY]
            self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE

        if self._is_filpilote:
            self._attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
            self._attr_preset_modes = [
                PRESET_COMFORT,
                PRESET_ECO,
                PRESET_AWAY,
                PRESET_NONE,
            ]
            self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE
            # No setpoint on these zones: drop TARGET_TEMPERATURE so HA does not
            # show a temperature control that would write a phantom setpoint.
            self._attr_supported_features &= ~ClimateEntityFeature.TARGET_TEMPERATURE

        if self._uses_local_mode:
            # Keep the advertised area modes intact. Standalone local-mode
            # zones use the smaller set supported by their own endpoint.
            if not self._device.uses_area_local_mode:
                self._attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
                if self._uses_scheduled_local_mode:
                    self._attr_hvac_modes.append(HVACMode.AUTO)
            # Mixed profiles may additionally advertise Eco/Comfort on
            # thermicLevel while localMode controls Off and Absence.
            self._attr_preset_modes = []
            if self._uses_local_mode_thermic_presets:
                if "ECO" in thermic_level_values:
                    self._attr_preset_modes.append(PRESET_ECO)
                if "COMFORT" in thermic_level_values:
                    self._attr_preset_modes.append(PRESET_COMFORT)
            if "ABSENCE" in self._local_mode_values:
                self._attr_preset_modes.extend([PRESET_NONE, PRESET_AWAY])
            elif self._device.uses_area_local_mode:
                # Preserve the existing area preset behavior when absence is
                # controlled by the installation rather than this endpoint.
                self._attr_preset_modes = [PRESET_NONE, PRESET_AWAY]
            elif self._uses_local_mode_thermic_presets:
                self._attr_preset_modes.append(PRESET_NONE)
            if self._attr_preset_modes:
                self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE
            else:
                self._attr_supported_features &= ~ClimateEntityFeature.PRESET_MODE

        # Fan speed (Naviclim X3D reversible AC). Naviclim zones expose a numeric
        # `speed` (1..3) for manual speeds and a `speedString` ["AUTO"] register
        # for automatic mode; we surface these as HA fan modes ("auto", "1", "2",
        # "3"). Non-AC thermostats and fil-pilote zones have neither register, so
        # get_naviclim_fan_modes returns [] and the FAN_MODE feature stays off.
        self._attr_fan_modes = get_naviclim_fan_modes(self._device._metadata, FAN_AUTO)
        self._supports_fan = bool(self._attr_fan_modes)
        if self._supports_fan:
            self._attr_supported_features |= ClimateEntityFeature.FAN_MODE

        if self._device.is_area_trv:
            self._attr_hvac_modes = [HVACMode.HEAT]
            self._attr_preset_modes = []
            self._attr_fan_modes = []
            self._supports_fan = False
            self._attr_supported_features &= ~(
                ClimateEntityFeature.TURN_OFF
                | ClimateEntityFeature.TURN_ON
                | ClimateEntityFeature.PRESET_MODE
                | ClimateEntityFeature.FAN_MODE
            )
            # The reporter's physical TRV endpoints do not include
            # localSetpoint metadata, but the linked area still accepts the
            # local override command.
            self._attr_supported_features |= ClimateEntityFeature.TARGET_TEMPERATURE

    @property
    def supported_features(self) -> ClimateEntityFeature:
        """Return the features currently supported by this climate entity.

        A TRV's physical endpoint and its area state can be discovered in either
        order.  Derive its capabilities from the live device rather than only
        from the state present while the Home Assistant entity was constructed.
        """
        features = self._attr_supported_features
        if self._device.general_control_lock is not None:
            return features & ~(
                ClimateEntityFeature.TARGET_TEMPERATURE
                | ClimateEntityFeature.PRESET_MODE
                | ClimateEntityFeature.TURN_ON
                | ClimateEntityFeature.TURN_OFF
                | ClimateEntityFeature.FAN_MODE
            )
        if self._device.is_area_trv:
            return (features | ClimateEntityFeature.TARGET_TEMPERATURE) & ~(
                ClimateEntityFeature.TURN_OFF
                | ClimateEntityFeature.TURN_ON
                | ClimateEntityFeature.PRESET_MODE
                | ClimateEntityFeature.FAN_MODE
            )
        if (
            self._uses_scheduled_local_mode
            and not self._supports_scheduled_temperature_override
            and self.hvac_mode == HVACMode.AUTO
        ):
            return features & ~ClimateEntityFeature.TARGET_TEMPERATURE
        return features

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """Return the modes currently supported by this climate entity."""
        if self._device.general_control_lock is not None:
            return [self._resolve_hvac_mode()]
        if self._device.is_area_trv:
            return [HVACMode.HEAT]
        return self._attr_hvac_modes

    def get_sensors(self):
        """Avoid duplicating the source controller's sensors on area proxies."""
        sensors = [] if self._device.is_derived_area_climate else super().get_sensors()
        if not hasattr(self, "_command_sensor"):
            self._command_sensor = ClimateCommandPendingSensor(self)
            sensors.append(self._command_sensor)
        return sensors

    def _supports_absence_mode(self) -> bool:
        """Return whether TYDOM has advertised or reported absence mode."""
        if self._device.is_area_trv:
            return False
        local_mode_metadata = (self._device._metadata or {}).get("localMode", {})
        return (
            isinstance(local_mode_metadata, dict)
            and "ABSENCE" in local_mode_metadata.get("enum_values", [])
        ) or getattr(self._device, "localMode", None) == "ABSENCE"

    def _can_clear_generic_absence(self) -> bool:
        """Check that this generic profile advertises a safe way to leave Away."""
        metadata = (self._device._metadata or {}).get("localMode", {})
        return (
            not self._device.is_area_trv
            and not self._device.is_area_controlled
            and not self._uses_local_mode
            and not self._uses_local_mode_presets
            and not self._is_filpilote
            and isinstance(metadata, dict)
            and {"r", "w"}.issubset(metadata.get("permission") or "")
            and {"NORMAL", "ABSENCE"}.issubset(metadata.get("enum_values") or [])
        )

    @property
    def preset_modes(self) -> list[str]:
        """Expose the standard Away preset when TYDOM reports absence mode."""
        modes = list(self._attr_preset_modes)
        if self._supports_absence_mode() and PRESET_AWAY not in modes:
            modes.append(PRESET_AWAY)
        if (
            modes
            and (self._has_no_regul_preset or self._can_clear_generic_absence())
            and PRESET_NONE not in modes
        ):
            modes.append(PRESET_NONE)
        return modes

    def _get_command_tracker(self) -> ClimateCommandTracker:
        """Create the request tracker independently of the device data."""
        if not hasattr(self, "_command_tracker"):
            self._command_tracker = ClimateCommandTracker(self._notify_command_entities)
            self._command_listeners: set[Callable[[], None]] = set()
            self._command_display_target = self.native_target_temperature
        return self._command_tracker

    def _notify_command_entities(self) -> None:
        """Render target changes; keep mode/preset tracking on the diagnostic."""
        target = self.native_target_temperature
        target_changed = target != self._command_display_target
        self._command_display_target = target
        # A tracking-only write republishes the old mode/preset and resets the
        # dashboard selector (#539/#541). Temperature display changes still
        # need an immediate write, including a failed or expired target.
        if target_changed and getattr(self, "_command_listening", False):
            self.async_write_ha_state()
        for listener in tuple(self._command_listeners):
            listener()

    def _remember_confirmed_target(self) -> None:
        """Remember real heat/cool targets, never pending or frost/absence values."""
        if (
            self._device.general_control_lock is not None
            or self.preset_mode == PRESET_AWAY
        ):
            return
        if getattr(self._device, "thermicLevel", None) in self.OFF_LOCAL_MODES:
            return
        mode = self.hvac_mode
        if mode not in (HVACMode.HEAT, HVACMode.COOL):
            return
        target = self._validated_confirmed_target(
            mode, self.reported_target_temperature
        )
        if target is not None:
            self._last_confirmed_targets[mode] = target

    def _validated_confirmed_target(self, mode: HVACMode, target: Any) -> float | None:
        """Accept only finite, in-range targets for a supported direction."""
        if mode not in (HVACMode.HEAT, HVACMode.COOL) or isinstance(target, bool):
            return None
        with suppress(TypeError, ValueError):
            target = float(target)
        if not isinstance(target, float) or not math.isfinite(target):
            return None
        minimum, maximum = self._device.temperature_limits()
        if (minimum is not None and target < minimum) or (
            maximum is not None and target > maximum
        ):
            return None
        return target

    def _restore_confirmed_targets(self, last_state: Any) -> None:
        """Restore targets from this integration, or a prior HA climate state."""
        if last_state is None:
            return
        attributes = getattr(last_state, "attributes", {})
        stored = attributes.get("last_confirmed_targets", {})
        if not isinstance(stored, dict):
            stored = {}
        for mode in (HVACMode.HEAT, HVACMode.COOL):
            target = self._validated_confirmed_target(mode, stored.get(mode.value))
            if target is None and getattr(last_state, "state", None) == mode.value:
                target = self._validated_confirmed_target(
                    mode, attributes.get(ATTR_TEMPERATURE)
                )
            if target is not None:
                self._last_confirmed_targets[mode] = target

    def _handle_climate_update(self) -> None:
        """Confirm requests only when TYDOM publishes the actual device state."""
        home = getattr(self._device._tydom_client, "general_climate", None)
        current_general_mode = getattr(home, "mode", None)
        previous_general_mode = self._last_general_mode
        self._last_general_mode = current_general_mode
        resume_target = None
        if (
            previous_general_mode == "STOP"
            and current_general_mode == "HEATING"
            and self._uses_local_mode
            and self._device.general_control_lock is None
            and getattr(self._device, "localMode", None) == "NORMAL"
            and getattr(self._device, "thermicLevel", None) == "ANTI_FROST"
            and not self._get_command_tracker().pending
        ):
            resume_target = self._heating_resume_target()
        self._remember_confirmed_target()
        tracker = self._get_command_tracker()
        # This real feedback will be published below. Avoid another climate
        # write from the tracker's confirmation notification.
        self._command_display_target = self.native_target_temperature
        tracker.confirm(
            {
                "hvac_mode": self.hvac_mode,
                "temperature": self.reported_target_temperature,
                "preset_mode": self.preset_mode,
            }
        )
        self.async_write_ha_state()
        if resume_target is not None:
            self.hass.async_create_task(
                self._async_resume_after_general_heating(resume_target)
            )

    async def _async_resume_after_general_heating(self, target: float) -> None:
        """Apply a confirmed or first-use target after the gateway unlocks zones."""
        try:
            await self.async_set_temperature(temperature=target)
        except Exception as err:
            LOGGER.warning(
                "Could not restore the confirmed heating target after general "
                "heating was enabled for device_id=%s: %s",
                self._device.device_id,
                err,
            )

    async def _async_track_command(
        self, key: str, value: Any, operation: Awaitable[Any]
    ) -> None:
        """Record a request before sending; a completed send is not confirmation."""
        tracker = self._get_command_tracker()
        command = tracker.begin(key, value)
        try:
            await operation
        except asyncio.CancelledError:
            if tracker.fail(key, command, cancelled=True):
                self._restore_failed_mode_request(key, tracker)
            raise
        except Exception:
            if tracker.fail(key, command):
                self._restore_failed_mode_request(key, tracker)
            raise

    def _restore_failed_mode_request(
        self, key: str, tracker: ClimateCommandTracker
    ) -> None:
        """Restore a failed selector without rolling back another pending target."""
        if (
            key != "temperature"
            and not tracker.pending
            and getattr(self, "_command_listening", False)
        ):
            self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Keep the actual setpoint visible alongside the requested target."""
        tracker = self._get_command_tracker()
        return {
            "command_pending": tracker.pending,
            "reported_temperature": self.reported_target_temperature,
            "last_confirmed_targets": {
                mode.value: target
                for mode, target in self._last_confirmed_targets.items()
            },
            **tracker.attributes,
        }

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._restore_confirmed_targets(await self.async_get_last_state())
        self._command_listening = True
        self._remember_confirmed_target()
        self._device.register_callback(self._handle_climate_update)
        self._device._ha_device = self
        home = getattr(self._device._tydom_client, "general_climate", None)
        if home is not None:
            self._last_general_mode = getattr(home, "mode", None)
            home.add_listener(self._handle_climate_update)

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._command_listening = False
        self._device.remove_callback(self._handle_climate_update)
        self._get_command_tracker().close()
        home = getattr(self._device._tydom_client, "general_climate", None)
        if home is not None:
            home.remove_listener(self._handle_climate_update)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Information about this entity/device."""
        device_info = self._get_device_info()
        registry_device_id = str(self._device.registry_device_id)
        infos: DeviceInfo = {
            "identifiers": {(DOMAIN, registry_device_id)},
            "name": str(self._device.registry_device_name),
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            infos["model"] = device_info["model"]
        return self._enrich_device_info(infos)

    @property
    def native_temperature_unit(self) -> str:
        """Return the unit of temperature measurement for the system."""
        return UnitOfTemperature.CELSIUS

    @property
    def min_temp(self) -> float:
        """Return the device's live minimum target temperature."""
        minimum, _ = self._device.temperature_limits()
        if minimum is not None:
            return minimum
        return super().min_temp

    @property
    def max_temp(self) -> float:
        """Return the device's live maximum target temperature."""
        _, maximum = self._device.temperature_limits()
        if maximum is not None:
            return maximum
        return super().max_temp

    @property
    def _is_area_controlled(self) -> bool:
        """Return area-control status, including compatibility with v0.34 devices."""
        return bool(
            getattr(
                self._device, "is_area_controlled", hasattr(self._device, "area_id")
            )
        )

    @property
    def target_temperature_step(self) -> float | None:
        """Return the area controller's advertised temperature step."""
        if self._is_area_controlled:
            step = self._device.area_temperature_step()
            if step is not None:
                return step
        return super().target_temperature_step

    OFF_LOCAL_MODES = ("ANTI_FROST", "STOP")
    DEFAULT_HEATING_RESUME_TARGET = 17.0

    def _heating_resume_target(self) -> float | None:
        """Use the confirmed target, or default only for independent zones."""
        target = self._last_confirmed_targets.get(HVACMode.HEAT)
        if target is not None:
            return target
        if self._last_confirmed_targets:
            return None
        if (
            self._uses_local_mode
            and not self._is_area_controlled
            and not is_tywell_control_type(self._device.device_type)
        ):
            return self.DEFAULT_HEATING_RESUME_TARGET
        return None

    def _resolve_hvac_mode(self) -> HVACMode:
        """Derive HA HVAC mode from Tydom thermostat registers."""
        if self._device.general_control_lock == "off":
            return HVACMode.OFF
        if self._device.is_area_trv:
            return HVACMode.HEAT

        if (
            getattr(self, "_uses_local_mode_presets", False)
            and getattr(self._device, "localMode", None) == "STOP"
        ):
            return HVACMode.OFF

        if self._uses_local_mode:
            local_mode = getattr(self._device, "localMode", None)
            if local_mode in self.OFF_LOCAL_MODES and not (
                self._uses_scheduled_local_mode and local_mode == "ANTI_FROST"
            ):
                return HVACMode.OFF
            if local_mode is not None:
                if (
                    self._uses_scheduled_local_mode
                    and local_mode == "NORMAL"
                    and getattr(self._device, "useMode", None) in {"SCHED", "OVERRIDE"}
                ):
                    return HVACMode.AUTO
                authorization = getattr(self._device, "authorization", None)
                if authorization == "STOP":
                    return HVACMode.OFF
                if self._device.uses_area_local_mode and authorization == "COOLING":
                    return HVACMode.COOL
                return HVACMode.HEAT

        if self._uses_comfort_mode_pilot_wire:
            authorization = getattr(self._device, "authorization", None)
            if authorization == "STOP":
                return HVACMode.OFF
            if authorization == "HEATING":
                return HVACMode.HEAT

        if getattr(self, "_is_filpilote", False):
            # Derive from thermicLevel (the live pilot-wire order), not hvacMode:
            # the app/schedule set thermicLevel while hvacMode stays NORMAL.
            level = getattr(self._device, "thermicLevel", None)
            return HVACMode.OFF if level == "STOP" else HVACMode.HEAT

        thermic_level = getattr(self._device, "thermicLevel", None)
        authorization = getattr(self._device, "authorization", None)

        # Zone thermostats: combine per-thermostat preset (thermicLevel) with
        # zone heat-pump direction (authorization). Matches tydom2mqtt logic.
        if thermic_level is not None or authorization is not None:
            if thermic_level == "STOP" or authorization == "STOP":
                return HVACMode.OFF
            if authorization == "COOLING":
                return HVACMode.COOL
            if authorization == "HEATING":
                return HVACMode.HEAT

        if hasattr(self._device, "hvacMode"):
            hvac_mode = getattr(self._device, "hvacMode", None)
            if hvac_mode is not None and hvac_mode in self.dict_modes_dd_to_ha:
                LOGGER.debug("hvac_mode = %s", self.dict_modes_dd_to_ha[hvac_mode])
                return self.dict_modes_dd_to_ha[hvac_mode]
        if hasattr(self._device, "comfortMode"):
            comfort_mode = getattr(self._device, "comfortMode", None)
            if comfort_mode == "COOLING":
                return HVACMode.COOL
            if comfort_mode == "HEATING":
                return HVACMode.HEAT
            if comfort_mode == "STOP":
                return HVACMode.OFF
        if thermic_level is not None and thermic_level in self.dict_modes_dd_to_ha:
            LOGGER.debug("thermicLevel = %s", self.dict_modes_dd_to_ha[thermic_level])
            return self.dict_modes_dd_to_ha[thermic_level]
        return HVACMode.HEAT

    @property
    def hvac_mode(self) -> HVACMode:
        """Return the current operation (e.g. heat, cool, idle)."""
        return self._resolve_hvac_mode()

    @property
    def hvac_action(self) -> HVACAction | None:
        """Return the current running action."""
        if self._device.general_control_lock == "off":
            return HVACAction.OFF
        if self._device.is_area_trv:
            return (
                HVACAction.HEATING
                if getattr(self._device, "waterFlowReq", False)
                else HVACAction.IDLE
            )

        if (
            getattr(self, "_uses_local_mode_presets", False)
            and getattr(self._device, "localMode", None) == "STOP"
        ):
            return HVACAction.OFF

        if getattr(self, "_is_filpilote", False):
            # No temperature feedback exists, so we cannot distinguish heating
            # from idle: report OFF when the order is STOP, HEATING otherwise.
            level = getattr(self._device, "thermicLevel", None)
            return HVACAction.OFF if level == "STOP" else HVACAction.HEATING

        if self._uses_local_mode:
            if self._resolve_hvac_mode() == HVACMode.OFF:
                return HVACAction.OFF
            # Frost protection can leave the zone enabled while withholding a
            # usable heating target. Keep the recent Tywell behavior intact.
            if getattr(self._device, "thermicLevel", None) == "ANTI_FROST":
                return HVACAction.IDLE
            if self._uses_scheduled_local_mode:
                if getattr(self._device, "loadSheddingOn", False) is True:
                    return HVACAction.IDLE
                if (
                    getattr(self._device, "openingDetected", False) is True
                    and getattr(self._device, "antiFrostWhenOff", None) is False
                ):
                    return HVACAction.IDLE

        authorization = getattr(self._device, "authorization", None)
        thermic_level = getattr(self._device, "thermicLevel", None)
        if thermic_level == "STOP" or authorization == "STOP":
            return HVACAction.OFF

        current = self.native_current_temperature
        target = self.reported_target_temperature
        if authorization == "COOLING":
            if current is not None and target is not None:
                return HVACAction.IDLE if current < target else HVACAction.COOLING
            return HVACAction.COOLING
        if authorization == "HEATING":
            if current is not None and target is not None:
                return HVACAction.IDLE if current > target else HVACAction.HEATING
            return HVACAction.HEATING
        return None

    @property
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        if self._device.is_area_trv:
            for attribute in ("regTemperature", "devTemperature"):
                temperature = getattr(self._device, attribute, None)
                if temperature is not None:
                    return float(temperature)

        if hasattr(self._device, "temperature"):
            temp = getattr(self._device, "temperature", None)
            if temp is not None:
                return float(temp)
        if hasattr(self._device, "ambientTemperature"):
            temp = getattr(self._device, "ambientTemperature", None)
            if temp is not None:
                return float(temp)
        return None

    @property
    def current_humidity(self) -> float | None:
        """Return the current humidity when the device advertises hygroIn."""
        metadata = getattr(self._device, "_metadata", None)
        has_area_humidity = getattr(
            self._device, "_endpoint_controls_own_thermostat", False
        )
        if not has_area_humidity and (metadata is None or "hygroIn" not in metadata):
            return None

        humidity = getattr(self._device, "hygroIn", None)
        if humidity is None:
            return None

        with suppress(TypeError, ValueError):
            return float(humidity)
        return None

    @property
    def native_target_temperature(self) -> float | None:
        """Show the requested target until confirmed, failed or timed out."""
        if self._device.general_control_lock is not None:
            return self.reported_target_temperature
        tracker = getattr(self, "_command_tracker", None)
        requested = tracker.requested_value("temperature") if tracker else None
        if requested is not None:
            return float(requested)
        reported = self.reported_target_temperature
        if reported is not None:
            return reported
        if (
            self._device.general_control_lock is None
            and self._uses_local_mode
            and getattr(self._device, "localMode", None) == "NORMAL"
            and getattr(self._device, "thermicLevel", None) == "ANTI_FROST"
        ):
            return self._last_confirmed_targets.get(HVACMode.HEAT)
        return None

    @property
    def reported_target_temperature(self) -> float | None:
        """Return the actual target reported by TYDOM, without pending requests."""
        if self._device.general_control_lock == "off":
            return None
        if self._uses_local_mode:
            local_mode = getattr(self._device, "localMode", None)
            scheduled_anti_frost = (
                self._uses_scheduled_local_mode and local_mode == "ANTI_FROST"
            )
            if self._resolve_hvac_mode() == HVACMode.OFF and not scheduled_anti_frost:
                return None
            if (
                local_mode == "NORMAL"
                and getattr(self._device, "thermicLevel", None) in self.OFF_LOCAL_MODES
            ):
                # An enabled zone can still be in frost protection. Keep the
                # area's frost feedback separate from the saved heating target.
                return None
            if self._uses_scheduled_local_mode:
                local_mode_setpoint = self._device._active_local_mode_setpoint()
                if local_mode_setpoint is not None:
                    setpoint = getattr(self._device, local_mode_setpoint, None)
                    if setpoint is not None:
                        return float(setpoint)
                if (
                    local_mode == "NORMAL"
                    and getattr(self._device, "useMode", None) == "SCHED"
                ):
                    scheduled = getattr(self._device, "heatSetpoint", None)
                    if scheduled is not None:
                        return float(scheduled)
        if not self._device.is_area_trv and getattr(self._device, "useMode", None) in {
            "MANUAL",
            "OVERRIDE",
        }:
            override = getattr(self._device, "overrideSetpoint", None)
            if override is not None:
                return float(override)
        if self._is_area_controlled:
            setpoint = getattr(
                self._device, self._device.area_setpoint_attribute(), None
            )
            if setpoint is not None:
                return float(setpoint)

        if (
            not self._is_area_controlled
            and getattr(self._device, "_temperature_command_name", lambda: None)()
            == "heatingSetpoint"
        ):
            heating_setpoint = getattr(self._device, "heatingSetpoint", None)
            if heating_setpoint is not None:
                return float(heating_setpoint)

        if hasattr(self._device, "hvacMode"):
            hvac_mode = getattr(self._device, "hvacMode", None)
            if hvac_mode in ("HEATING", "NORMAL"):
                if hasattr(self._device, "setpoint"):
                    setpoint = getattr(self._device, "setpoint", None)
                    if setpoint is not None:
                        return float(setpoint)
                if hasattr(self._device, "heatSetpoint"):
                    heat_setpoint = getattr(self._device, "heatSetpoint", None)
                    if heat_setpoint is not None:
                        return float(heat_setpoint)
            elif hvac_mode == "COOLING":
                if hasattr(self._device, "setpoint"):
                    setpoint = getattr(self._device, "setpoint", None)
                    if setpoint is not None:
                        return float(setpoint)
                if hasattr(self._device, "coolSetpoint"):
                    cool_setpoint = getattr(self._device, "coolSetpoint", None)
                    if cool_setpoint is not None:
                        return float(cool_setpoint)

        if hasattr(self._device, "authorization"):
            authorization = getattr(self._device, "authorization", None)
            if authorization == "HEATING":
                if hasattr(self._device, "heatSetpoint"):
                    heat_setpoint = getattr(self._device, "heatSetpoint", None)
                    if heat_setpoint is not None:
                        return float(heat_setpoint)
                if hasattr(self._device, "setpoint"):
                    setpoint = getattr(self._device, "setpoint", None)
                    if setpoint is not None:
                        return float(setpoint)
            elif authorization == "COOLING":
                if hasattr(self._device, "coolSetpoint"):
                    cool_setpoint = getattr(self._device, "coolSetpoint", None)
                    if cool_setpoint is not None:
                        return float(cool_setpoint)
                if hasattr(self._device, "setpoint"):
                    setpoint = getattr(self._device, "setpoint", None)
                    if setpoint is not None:
                        return float(setpoint)
        return None

    async def async_set_hvac_mode(self, hvac_mode):
        """Set new target hvac mode."""
        self._device.validate_general_hvac_mode()
        self._remember_confirmed_target()
        if self._device.is_area_trv:
            return

        if (
            self._uses_local_mode
            and hvac_mode in (HVACMode.HEAT, HVACMode.COOL)
            and getattr(self._device, "localMode", None) == "NORMAL"
            and getattr(self._device, "thermicLevel", None) in self.OFF_LOCAL_MODES
        ):
            # General Heating can leave a scheduled zone in frost protection
            # even though its local mode is already NORMAL. Re-sending NORMAL
            # is a no-op; the app releases this state by requesting a setpoint.
            # Reuse the confirmed target; only independent zones may default to 17 C.
            target = (
                self._heating_resume_target()
                if hvac_mode == HVACMode.HEAT
                else self._last_confirmed_targets.get(hvac_mode)
            )
            if target is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="resume_target_unknown",
                )
            await self._async_track_command(
                "hvac_mode",
                hvac_mode,
                self.async_set_temperature(temperature=target),
            )
            return

        if getattr(self, "_is_filpilote", False):
            if self._uses_comfort_mode_pilot_wire:
                if hvac_mode == HVACMode.OFF:
                    operation = self._device._tydom_client.put_devices_data(
                        self._device._id,
                        self._device._endpoint,
                        "comfortMode",
                        "STOP",
                    )
                elif getattr(self._device, "thermicLevel", None) in (None, "STOP"):

                    async def enable_heating() -> None:
                        await self._device._tydom_client.put_devices_data(
                            self._device._id,
                            self._device._endpoint,
                            "comfortMode",
                            "HEATING",
                        )
                        await self._device.set_thermic_level("COMFORT")

                    operation = enable_heating()
                else:
                    return

                await self._async_track_command("hvac_mode", hvac_mode, operation)
                return

            # OFF -> pilot-wire STOP. HEAT -> keep the current heating order, or
            # default to Comfort when coming from STOP; the level is chosen via
            # preset_mode (comfort/eco/away).
            if hvac_mode == HVACMode.OFF:
                await self._async_track_command(
                    "hvac_mode", hvac_mode, self._device.set_thermic_level("STOP")
                )
            elif getattr(self._device, "thermicLevel", None) in (None, "STOP"):
                await self._async_track_command(
                    "hvac_mode", hvac_mode, self._device.set_thermic_level("COMFORT")
                )
            return
        if self._uses_scheduled_local_mode and hvac_mode in (
            HVACMode.OFF,
            HVACMode.HEAT,
            HVACMode.AUTO,
        ):

            async def set_scheduled_zone_mode() -> None:
                if hvac_mode == HVACMode.OFF:
                    await self._device.set_local_mode("STOP")
                    return

                if getattr(self._device, "localMode", None) != "NORMAL":
                    await self._device.set_local_mode("NORMAL")
                use_mode = "SCHED" if hvac_mode == HVACMode.AUTO else "MANUAL"
                if getattr(self._device, "useMode", None) != use_mode:
                    await self._device.set_use_mode(use_mode)

            await self._async_track_command(
                "hvac_mode", hvac_mode, set_scheduled_zone_mode()
            )
            return
        if self._uses_local_mode and hvac_mode in (HVACMode.OFF, HVACMode.HEAT):
            # Keep the established app-compatible behaviour for localMode
            # zones that do not advertise the separate schedule/manual register.
            await self._async_track_command(
                "hvac_mode",
                hvac_mode,
                self._device.set_local_hvac_mode(
                    self._local_mode_off_value
                    if hvac_mode == HVACMode.OFF
                    else "NORMAL"
                ),
            )
            return
        await self._async_track_command(
            "hvac_mode",
            hvac_mode,
            self._device.set_hvac_mode(self.dict_modes_ha_to_dd[hvac_mode]),
        )

    @property
    def preset_mode(self) -> str | None:
        """Return the current preset mode."""
        if self._device.general_control_lock == "absence":
            return PRESET_AWAY
        if getattr(self, "_is_filpilote", False):
            level = getattr(self._device, "thermicLevel", None)
            if level == "COMFORT":
                return PRESET_COMFORT
            if level == "ECO":
                return PRESET_ECO
            if level == "ANTI_FROST":
                return PRESET_AWAY
            return PRESET_NONE
        if getattr(self, "_uses_local_mode_presets", False):
            # ABSENCE is the confirmed Away preset. ANTI_FROST remains visible
            # from the local-mode diagnostic; it is not aliased to Away.
            if getattr(self._device, "localMode", None) == "ABSENCE":
                return PRESET_AWAY
            return PRESET_NONE
        if self._uses_local_mode:
            local_mode = getattr(self._device, "localMode", None)
            if local_mode == "ABSENCE":
                return PRESET_AWAY
            if self._uses_local_mode_thermic_presets:
                thermic_level = getattr(self._device, "thermicLevel", None)
                if thermic_level == "ECO":
                    return PRESET_ECO
                if thermic_level == "COMFORT":
                    return PRESET_COMFORT
            return PRESET_NONE if self._attr_preset_modes else None
        if (
            not self._device.is_area_trv
            and getattr(self._device, "localMode", None) == "ABSENCE"
        ):
            return PRESET_AWAY
        if hasattr(self._device, "comfortMode"):
            comfort_mode = getattr(self._device, "comfortMode", None)
            if comfort_mode == "ANTI_FROST":
                return PRESET_AWAY
            if comfort_mode is not None and comfort_mode in self._attr_preset_modes:
                return comfort_mode
        if hasattr(self._device, "thermicLevel"):
            thermic_level = getattr(self._device, "thermicLevel", None)
            if thermic_level == "ANTI_FROST":
                return PRESET_AWAY
            if thermic_level is not None and thermic_level in self._attr_preset_modes:
                return thermic_level
        return PRESET_NONE if self._attr_preset_modes else None

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new target preset mode."""
        self._device.validate_general_hvac_mode()
        if self._uses_local_mode_thermic_presets:
            thermic_level_for_preset = {
                PRESET_ECO: "ECO",
                PRESET_COMFORT: "COMFORT",
            }.get(preset_mode)
            if thermic_level_for_preset is not None:
                await self._async_track_command(
                    "preset_mode",
                    preset_mode,
                    self._device.set_thermic_level(thermic_level_for_preset),
                )
                return
            if preset_mode == PRESET_NONE:
                # Leave Away through Auto first, then clear the absence state.
                await self._async_track_command(
                    "preset_mode",
                    preset_mode,
                    self._device.set_thermic_level("AUTO"),
                )
                if getattr(self._device, "localMode", None) == "ABSENCE":
                    await self._async_track_command(
                        "preset_mode",
                        preset_mode,
                        self._device.set_local_mode("NORMAL"),
                    )
                return
        if self._uses_local_mode:
            if preset_mode == PRESET_AWAY:
                await self._async_track_command(
                    "preset_mode",
                    preset_mode,
                    self._device.set_local_mode("ABSENCE"),
                )
            elif (
                preset_mode == PRESET_NONE
                and getattr(self._device, "localMode", None) == "ABSENCE"
            ):
                # Clearing the preset lifts ABSENCE only.  A zone parked at
                # ANTI_FROST or STOP is off, and writing NORMAL there would
                # switch heating on as a side effect of clearing a preset.
                await self._async_track_command(
                    "preset_mode",
                    preset_mode,
                    self._device.set_local_mode("NORMAL"),
                )
            return
        if getattr(self, "_is_filpilote", False):
            # Drive the pilot-wire order register directly (as the app does).
            if preset_mode == PRESET_COMFORT:
                await self._async_track_command(
                    "preset_mode",
                    preset_mode,
                    self._device.set_thermic_level("COMFORT"),
                )
            elif preset_mode == PRESET_ECO:
                await self._async_track_command(
                    "preset_mode", preset_mode, self._device.set_thermic_level("ECO")
                )
            elif preset_mode == PRESET_AWAY:
                await self._async_track_command(
                    "preset_mode",
                    preset_mode,
                    self._device.set_thermic_level("ANTI_FROST"),
                )
            elif preset_mode == PRESET_NONE and (
                self._device._metadata is not None
                and "thermicLevel" in self._device._metadata
                and "AUTO"
                in self._device._metadata["thermicLevel"].get("enum_values", [])
            ):
                # Only send AUTO if this device's thermicLevel register
                # actually advertises it (e.g. Calybox 230). Zones whose
                # enum doesn't include AUTO (e.g. some RF 6600 units) are
                # left untouched, matching the previous no-op behaviour.
                await self._async_track_command(
                    "preset_mode", preset_mode, self._device.set_thermic_level("AUTO")
                )
            return
        if getattr(self, "_uses_local_mode_presets", False):
            local_mode = getattr(self._device, "localMode", None)
            if preset_mode == PRESET_AWAY:
                target_local_mode = "ABSENCE"
            elif preset_mode == PRESET_NONE and local_mode == "ABSENCE":
                # Only clear Away. In STOP or ANTI_FROST, writing NORMAL would
                # restart regulation or overwrite the active frost state.
                target_local_mode = "NORMAL"
            else:
                return

            if self._device.is_area_controlled:
                operation = self._device._tydom_client.put_area_data(
                    self._device.area_id, "localMode", target_local_mode
                )
            else:
                operation = self._device._tydom_client.put_devices_data(
                    self._device._id,
                    self._device._endpoint,
                    "localMode",
                    target_local_mode,
                )
            await self._async_track_command("preset_mode", preset_mode, operation)
            return

        if preset_mode == PRESET_AWAY and self._supports_absence_mode():
            local_mode_metadata = (self._device._metadata or {}).get("localMode", {})
            if (
                isinstance(local_mode_metadata, dict)
                and "ABSENCE" in local_mode_metadata.get("enum_values", [])
                and "w" in local_mode_metadata.get("permission", "")
            ):
                if self._is_area_controlled:
                    await self._async_track_command(
                        "preset_mode",
                        preset_mode,
                        self._device._tydom_client.put_area_data(
                            self._device.area_id, "localMode", "ABSENCE"
                        ),
                    )
                else:
                    await self._async_track_command(
                        "preset_mode",
                        preset_mode,
                        self._device._tydom_client.put_devices_data(
                            self._device._id,
                            self._device._endpoint,
                            "localMode",
                            "ABSENCE",
                        ),
                    )
            return
        if preset_mode == PRESET_NONE:
            if (
                self._can_clear_generic_absence()
                and getattr(self._device, "localMode", None) == "ABSENCE"
            ):
                operation = self._device._tydom_client.put_devices_data(
                    self._device._id, self._device._endpoint, "localMode", "NORMAL"
                )
                await self._async_track_command("preset_mode", preset_mode, operation)
            return
        tydom_preset = "ANTI_FROST" if preset_mode == PRESET_AWAY else preset_mode
        # Try to set comfortMode first
        if (
            self._device._metadata is not None
            and "comfortMode" in self._device._metadata
            and tydom_preset
            in self._device._metadata["comfortMode"].get("enum_values", [])
        ):
            await self._async_track_command(
                "preset_mode",
                preset_mode,
                self._device._tydom_client.put_devices_data(
                    self._device._id,
                    self._device._endpoint,
                    "comfortMode",
                    tydom_preset,
                ),
            )
        # Otherwise try thermicLevel
        elif (
            self._device._metadata is not None
            and "thermicLevel" in self._device._metadata
            and tydom_preset
            in self._device._metadata["thermicLevel"].get("enum_values", [])
        ):
            await self._async_track_command(
                "preset_mode",
                preset_mode,
                self._device._tydom_client.put_devices_data(
                    self._device._id,
                    self._device._endpoint,
                    "thermicLevel",
                    tydom_preset,
                ),
            )

    async def async_set_temperature(self, **kwargs):
        """Set new target temperature."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if self._uses_scheduled_local_mode and self.hvac_mode == HVACMode.AUTO:
            if (
                self._supports_scheduled_temperature_override
                and getattr(self._device, "useMode", None) == "SCHED"
            ):
                await self._async_track_command(
                    "temperature",
                    temperature,
                    self._device.set_scheduled_override_temperature(str(temperature)),
                )
                return
            if not self._supports_scheduled_temperature_override:
                raise HomeAssistantError(
                    "Switch to Heat mode before changing a temperature while "
                    "following the schedule."
                )

        self._device.validate_temperature(temperature)
        if self._device.is_area_trv:
            # Area thermostat commands use a JSON numeric value. The physical
            # endpoint does not advertise setpoint metadata itself, so sending
            # a string here can leave a perfectly valid local override ignored.
            await self._async_track_command(
                "temperature",
                temperature,
                self._device.set_temperature(float(temperature)),
            )
            return
        await self._async_track_command(
            "temperature", temperature, self._device.set_temperature(str(temperature))
        )

    @property
    def fan_mode(self) -> str | None:
        """Return the current fan mode (Naviclim: Auto/1/2/3)."""
        if not getattr(self, "_supports_fan", False):
            return None
        return get_naviclim_fan_mode(
            getattr(self._device, "speed", None),
            getattr(self._device, "speedString", None),
            self._attr_fan_modes,
            FAN_AUTO,
        )

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new target fan mode (Naviclim: Auto/1/2/3)."""
        self._device.validate_general_hvac_mode()
        if not getattr(self, "_supports_fan", False):
            return
        if fan_mode == FAN_AUTO:
            await self._device.set_fan_auto()
            return
        try:
            speed = int(fan_mode)
        except (ValueError, TypeError):
            LOGGER.error("Invalid fan mode requested: %s", fan_mode)
            return
        await self._device.set_fan_speed(speed)

    # Home Assistant versions before 2026.11 read the legacy properties.
    # Newer versions supply compatibility descriptors themselves, and must
    # not see those deprecated names overridden by the integration.
    if not hasattr(ClimateEntity, "native_temperature_unit"):
        temperature_unit = native_temperature_unit
        current_temperature = native_current_temperature
        target_temperature = native_target_temperature


class ClimateCommandPendingSensor(BinarySensorBase):
    """Show whether a climate command still lacks device confirmation."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, climate: HaClimate) -> None:
        """Keep this status entity separate from raw TYDOM attributes."""
        super().__init__(climate._device)
        self._climate = climate
        self._tracker = climate._get_command_tracker()
        self._attr_unique_id = f"{self._device.device_id}_climate_command_pending"
        set_entity_name(self, "climate_command_pending")

    @property
    def device_info(self) -> DeviceInfo:
        """Group area proxies with their climate's physical controller."""
        return self._climate.device_info

    @property
    def available(self) -> bool:
        """Follow availability of the thermostat that owns the request."""
        return self._climate.available

    @property
    def is_on(self) -> bool:
        """Keep the indicator on until confirmation or a failed send."""
        return self._tracker.pending

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Distinguish waiting from a request still unconfirmed after two minutes."""
        return self._tracker.attributes

    async def async_added_to_hass(self) -> None:
        """Subscribe to request changes without replacing the primary entity."""
        await BinarySensorEntity.async_added_to_hass(self)
        self._climate._command_listeners.add(self.async_write_ha_state)
        self._device.register_callback(self.async_write_ha_state)

    async def async_will_remove_from_hass(self) -> None:
        """Release the status subscription when this entity is removed."""
        self._climate._command_listeners.discard(self.async_write_ha_state)
        self._device.remove_callback(self.async_write_ha_state)
        await BinarySensorEntity.async_will_remove_from_hass(self)


class HaOpeningBinarySensor(BinarySensorEntity, HAEntity):
    """Binary sensor for a passive (non-motorized) Tydom window or door.

    Motorized windows/doors are exposed as covers (HaWindow / HaDoor). Passive
    ones only report an open/closed contact, so a CoverEntity is the wrong
    abstraction: its state is "open"/"closed" rather than "on"/"off", which
    breaks the standard window/door device_class behavior and `state_color` in
    the UI. This entity reports a proper boolean contact state instead.
    """

    _attr_should_poll = False
    _attr_has_entity_name = True

    # Overridden by the window/door subclasses.
    _opening_device_class: BinarySensorDeviceClass = BinarySensorDeviceClass.WINDOW

    def __init__(self, device: TydomDevice, hass) -> None:
        """Initialize the opening binary sensor."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        # Reuse the "_cover" unique_id: a passive window/door was previously a
        # CoverEntity routed to the binary_sensor platform with this very id.
        # Keeping it preserves the existing entity_id across the upgrade instead
        # of orphaning the old entity and creating a new one. The domain
        # (binary_sensor) and platform (deltadore_tydom) are unchanged, so the
        # registry matches the existing entry; only the reported state changes
        # from open/closed to on/off.
        self._attr_unique_id = f"{self._device.device_id}_cover"
        self._attr_name = None  # primary entity inherits device name
        self._registered_sensors = []
        self._attr_device_class = self._opening_device_class

    def _get_consumed_attrs(self) -> set[str]:
        """Hide only contact attributes which add no opening detail."""
        return super()._get_consumed_attrs() | get_consumed_opening_attrs(self._device)

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def is_on(self) -> bool:
        """Return True when the window/door is open.

        Mirrors the cover's is_closed logic, expressed as a boolean: closed
        only when openState is "LOCKED" (the "LOCKED" semantics come from
        HaWindow/HaDoor, not from here), otherwise driven by intrusionDetect.
        Only evaluated while `available` is True (a usable state is present).
        """
        if getattr(self._device, "openState", None) is not None:
            return self._device.openState != "LOCKED"
        return bool(getattr(self._device, "intrusionDetect", False))

    @property
    def available(self) -> bool:
        """Available only while the device reports a usable contact state.

        Returns unavailable (rather than a misleading "off"/closed) when the
        Tydom endpoint stops sending data, mirroring the diagnostic sensors
        created for the same device.
        """
        if getattr(self._device, "openState", None) is not None:
            return True
        return getattr(self._device, "intrusionDetect", None) is not None

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)


class HaWindowOpening(HaOpeningBinarySensor):
    """Binary sensor for a passive (non-motorized) Tydom window."""

    _attr_icon = "mdi:window-open"
    _opening_device_class = BinarySensorDeviceClass.WINDOW


class HaDoorOpening(HaOpeningBinarySensor):
    """Binary sensor for a passive (non-motorized) Tydom door."""

    _attr_icon = "mdi:door"
    _opening_device_class = BinarySensorDeviceClass.DOOR


class HaWindow(CoverEntity, HAEntity):
    """Representation of a Window."""

    _attr_should_poll = False
    _attr_supported_features: CoverEntityFeature | None = None
    _attr_device_class = CoverDeviceClass.WINDOW
    _attr_icon = "mdi:window-open"
    _attr_has_entity_name = True

    def __init__(self, device: TydomWindow, hass) -> None:
        """Initialize the sensor."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_cover"
        self._attr_name = None  # primary entity inherits device name
        self._registered_sensors = []

    def _get_consumed_attrs(self) -> set[str]:
        """Hide only contact attributes which add no opening detail."""
        return super()._get_consumed_attrs() | get_consumed_opening_attrs(self._device)

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Information about this entity/device."""
        device_info = self._get_device_info()
        name = getattr(self, "name", None)
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": str(name) if name is not None else self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    @property
    def is_closed(self) -> bool:
        """Return if the window is closed."""
        if hasattr(self._device, "openState"):
            open_state = getattr(self._device, "openState", None)
            return open_state == "LOCKED"
        elif hasattr(self._device, "intrusionDetect"):
            intrusion_detect = getattr(self._device, "intrusionDetect", False)
            return not bool(intrusion_detect)
        else:
            LOGGER.error("Unknown state for device %s", self._device.device_id)
            return True

    @property
    def icon(self) -> str:
        """Return the icon for the window based on state."""
        if self.is_closed:
            return "mdi:window-closed"
        else:
            return "mdi:window-open"


class HaDoor(CoverEntity, HAEntity):
    """Representation of a Door."""

    _attr_should_poll = False
    _attr_supported_features: CoverEntityFeature = (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
    )
    _attr_device_class = CoverDeviceClass.DOOR
    _attr_icon = "mdi:door"
    _attr_has_entity_name = True

    def __init__(self, device: TydomDoor, hass) -> None:
        """Initialize the sensor."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_cover"
        self._attr_name = None  # primary entity inherits device name
        self._registered_sensors = []

    def _get_consumed_attrs(self) -> set[str]:
        """Hide raw contact aliases when they back the door's primary state."""
        consumed = super()._get_consumed_attrs()
        if not hasattr(self._device, "podPosition"):
            consumed.update(get_consumed_opening_attrs(self._device))
        return consumed

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Information about this entity/device."""
        device_info = self._get_device_info()
        name = getattr(self, "name", None)
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": str(name) if name is not None else self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    @property
    def is_closed(self) -> bool | None:
        """Return if the door is closed."""
        if hasattr(self._device, "podPosition"):
            return getattr(self._device, "podPosition", None) in ("CLOSE", "LOCK")
        elif hasattr(self._device, "openState"):
            open_state = getattr(self._device, "openState", None)
            return open_state == "LOCKED"
        elif hasattr(self._device, "intrusionDetect"):
            intrusion_detect = getattr(self._device, "intrusionDetect", False)
            return not bool(intrusion_detect)
        else:
            raise AttributeError(
                "The required attributes 'podPosition', 'openState' or "
                "'intrusionDetect' are not available in the device."
            )

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the door."""
        await self._device.open()

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the door."""
        await self._device.close()

    @property
    def icon(self) -> str:
        """Return the icon for the door based on state."""
        if self.is_closed:
            return "mdi:door-closed"
        else:
            return "mdi:door-open"


def _level_command_cover_features(
    device: TydomGate | TydomGarage,
    *,
    allow_position: bool = False,
) -> CoverEntityFeature:
    """Map Tydom level-command capabilities onto Home Assistant features."""
    capabilities = device.cover_capabilities
    features = CoverEntityFeature(0)
    if capabilities.open:
        features |= CoverEntityFeature.OPEN
    if capabilities.close:
        features |= CoverEntityFeature.CLOSE
    if capabilities.stop:
        features |= CoverEntityFeature.STOP
    if allow_position and capabilities.set_position:
        features |= CoverEntityFeature.SET_POSITION
    return features


class HaGate(CoverEntity, HAEntity):
    """Representation of a Gate."""

    _attr_should_poll = False
    _attr_supported_features: CoverEntityFeature = CoverEntityFeature(0)
    _attr_device_class = CoverDeviceClass.GATE
    _attr_icon = "mdi:gate"
    _attr_has_entity_name = True
    sensor_classes = {}

    def __init__(self, device: TydomGate, hass) -> None:
        """Initialize the sensor."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_cover"
        self._attr_name = None  # primary entity inherits device name
        self._registered_sensors = []
        self._attr_supported_features = _level_command_cover_features(
            device, allow_position=True
        )

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Information about this entity/device."""
        device_info = self._get_device_info()
        name = getattr(self, "name", None)
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": str(name) if name is not None else self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return info

    @property
    def is_closed(self) -> bool | None:
        """Return whether the gate is closed when feedback is available.

        Some compatible gate motors report the same ``level`` feedback as a
        garage door, while ordinary dry-contact receivers expose no feedback at
        all. Older gate profiles can instead report ``openState``.
        """
        level = getattr(self._device, "level", None)
        if level is not None:
            return level == 0

        open_state = getattr(self._device, "openState", None)
        if open_state is not None:
            return open_state == "LOCKED"

        return None

    @property
    def current_cover_position(self) -> int | None:
        """Return the reported gate position when the endpoint provides it."""
        return getattr(self._device, "level", None)

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the gate."""
        await self._device.open()

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the gate."""
        await self._device.close()

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the gate."""
        await self._device.stop()

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Set the gate position when its endpoint allows it."""
        await self._device.set_level(kwargs[ATTR_POSITION])

    async def async_toggle(self, **kwargs: Any) -> None:
        """Toggle the gate without deriving direction from an unknown state."""
        if self._device.cover_capabilities.toggle:
            await self._device.toggle()
            return
        await super().async_toggle(**kwargs)


class HaGarage(CoverEntity, HAEntity):
    """Representation of a Garage door."""

    _attr_should_poll = False
    _attr_supported_features: CoverEntityFeature = CoverEntityFeature(0)
    _attr_device_class = CoverDeviceClass.GARAGE
    _attr_icon = "mdi:garage"
    _attr_has_entity_name = True

    def __init__(self, device: TydomGarage, hass) -> None:
        """Initialize the sensor."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_cover"
        self._attr_name = None  # primary entity inherits device name
        self._registered_sensors = []
        self._attr_supported_features = _level_command_cover_features(
            device, allow_position=True
        )

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Information about this entity/device."""
        device_info = self._get_device_info()
        name = getattr(self, "name", None)
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": str(name) if name is not None else self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return info

    @property
    def is_closed(self) -> bool | None:
        """Return if the garage door is closed."""
        if hasattr(self._device, "level"):
            level = getattr(self._device, "level", None)
            return level == 0 if level is not None else None
        else:
            return None

    @property
    def current_cover_position(self) -> int | None:
        """Return the current position of the garage door."""
        if hasattr(self._device, "level"):
            return getattr(self._device, "level", None)
        return None

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        await self._device.open()

    async def async_close_cover(self, **kwargs):
        """Close the cover."""
        await self._device.close()

    async def async_stop_cover(self, **kwargs):
        """Stop the cover."""
        await self._device.stop()

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Set the garage door position."""
        await self._device.set_level(kwargs[ATTR_POSITION])

    async def async_toggle(self, **kwargs: Any) -> None:
        """Toggle the garage without deriving direction from an unknown state."""
        if self._device.cover_capabilities.toggle:
            await self._device.toggle()
            return
        await super().async_toggle(**kwargs)


class HaLight(LightEntity, HAEntity):
    """Representation of a Light."""

    _attr_should_poll = False
    _attr_icon = "mdi:lightbulb"
    _attr_has_entity_name = True
    _attr_color_mode: ColorMode | str | None = None
    _attr_supported_color_modes: set[ColorMode] | set[str] | None = None

    BRIGHTNESS_SCALE = (0, 255)

    def __init__(self, device: TydomLight, hass) -> None:
        """Initialize the sensor."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_light"
        self._attr_name = None  # primary entity inherits device name
        self._registered_sensors = []
        color_modes = set()
        if self._device.supports_color_xy:
            color_modes.add(ColorMode.XY)
        if self._device.supports_color_temp:
            color_modes.add(ColorMode.COLOR_TEMP)
        if color_modes:
            # HA rejects BRIGHTNESS or ONOFF next to a colour mode; both of these
            # already imply brightness. color_mode is reported dynamically.
            self._attr_supported_color_modes = color_modes
        elif self._device.supports_brightness:
            self._attr_color_mode = ColorMode.BRIGHTNESS
            if self._attr_supported_color_modes is None:
                self._attr_supported_color_modes = set()
            self._attr_supported_color_modes.add(ColorMode.BRIGHTNESS)
        else:
            self._attr_color_mode = ColorMode.ONOFF
            if self._attr_supported_color_modes is None:
                self._attr_supported_color_modes = set()
            self._attr_supported_color_modes.add(ColorMode.ONOFF)

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Information about this entity/device."""
        device_info = self._get_device_info()
        name = getattr(self, "name", None)
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": str(name) if name is not None else self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return info

    @property
    def brightness(self) -> int | None:
        """Return the current brightness."""
        if not self._device.supports_brightness:
            return None
        if hasattr(self._device, "level"):
            level = getattr(self._device, "level", None)
            if level is not None:
                return int(
                    percentage_to_ranged_value(self.BRIGHTNESS_SCALE, float(level))
                )
        return None

    @property
    def is_on(self) -> bool:
        """Return true if light is on."""
        if hasattr(self._device, "level"):
            level = getattr(self._device, "level", None)
            return bool(level != 0 if level is not None else False)
        return False

    @property
    def color_mode(self) -> ColorMode | str | None:
        """Return the active color mode, read from the gateway on colour bulbs."""
        supported = self._attr_supported_color_modes
        if ColorMode.XY not in supported and ColorMode.COLOR_TEMP not in supported:
            return self._attr_color_mode

        reported = {"temp": ColorMode.COLOR_TEMP, "xy": ColorMode.XY}.get(
            self._device.color_mode_name
        )
        if reported in supported:
            return reported
        # HA raises on a lit light without a mode. Same fallback as Hue's v2 light.
        if ColorMode.COLOR_TEMP in supported and (
            ColorMode.XY not in supported or self._device.color_temp_mired is not None
        ):
            return ColorMode.COLOR_TEMP
        return ColorMode.XY

    @property
    def xy_color(self) -> tuple[float, float] | None:
        """Return the xy color."""
        return self._device.color_xy

    @property
    def color_temp_kelvin(self) -> int | None:
        """Return the color temperature in Kelvin."""
        mired = self._device.color_temp_mired
        return color_temperature_mired_to_kelvin(mired) if mired is not None else None

    @property
    def min_color_temp_kelvin(self) -> int:
        """Return the warmest color temperature this bulb supports."""
        limits = self._device.mired_limits
        if limits is None:
            return super().min_color_temp_kelvin
        return color_temperature_mired_to_kelvin(limits[1])

    @property
    def max_color_temp_kelvin(self) -> int:
        """Return the coldest color temperature this bulb supports."""
        limits = self._device.mired_limits
        if limits is None:
            return super().max_color_temp_kelvin
        return color_temperature_mired_to_kelvin(limits[0])

    @property
    def icon(self) -> str:
        """Return the icon for the light based on state."""
        if self.is_on:
            brightness = self.brightness
            if brightness is not None and brightness > 0:
                # Use different icons based on brightness level
                if brightness < 128:
                    return "mdi:lightbulb-on-outline"
                else:
                    return "mdi:lightbulb-on"
            return "mdi:lightbulb-on"
        else:
            return "mdi:lightbulb-outline"

    async def async_turn_on(self, **kwargs):
        """Turn device on."""
        brightness = None
        if self._device.supports_brightness and ATTR_BRIGHTNESS in kwargs:
            brightness = math.ceil(
                ranged_value_to_percentage(
                    self.BRIGHTNESS_SCALE, kwargs[ATTR_BRIGHTNESS]
                )
            )
        xy = None
        if self._device.supports_color_xy:
            xy = kwargs.get(ATTR_XY_COLOR)
        mired = None
        if self._device.supports_color_temp and ATTR_COLOR_TEMP_KELVIN in kwargs:
            # HA's process_turn_on_params passes the requested kelvin unclamped.
            kelvin = max(
                self.min_color_temp_kelvin,
                min(self.max_color_temp_kelvin, kwargs[ATTR_COLOR_TEMP_KELVIN]),
            )
            mired = color_temperature_kelvin_to_mired(kelvin)
        await self._device.set_light_state(brightness, xy, mired)

    async def async_turn_off(self, **kwargs):
        """Turn device off."""
        await self._device.turn_off()


class HaAlarm(AlarmControlPanelEntity, HAEntity):
    """Representation of an Alarm."""

    _attr_should_poll = False
    _attr_supported_features = AlarmControlPanelEntityFeature(0)
    _attr_icon = "mdi:shield-home"
    _attr_has_entity_name = True
    sensor_classes = {
        "outTemperature": SensorDeviceClass.TEMPERATURE,
    }

    units = {
        "outTemperature": UnitOfTemperature.CELSIUS,
    }

    state_classes = {
        "outTemperature": SensorStateClass.MEASUREMENT,
    }

    _ACTOR_HISTORY_STATES = {
        AlarmControlPanelState.DISARMED,
        AlarmControlPanelState.ARMED_AWAY,
        AlarmControlPanelState.ARMED_HOME,
        AlarmControlPanelState.ARMED_NIGHT,
    }

    def __init__(self, device: TydomAlarm, hass) -> None:
        """Initialize the sensor."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_alarm"
        self._attr_name = None  # primary entity inherits device name
        self._attr_code_format = CodeFormat.NUMBER
        self._attr_code_arm_required = True
        self._attr_changed_by = None
        self._changed_by_type: str | None = None
        self._registered_sensors = []
        self._last_alarm_state = self.alarm_state
        self._last_alarm_event_sequence = self._device.alarm_event_sequence
        self._pending_alarm_actor: tuple[str, str, str] | None = None
        self._open_issues_refresh_task = None

        self._attr_supported_features = (
            self._attr_supported_features
            | AlarmControlPanelEntityFeature.ARM_AWAY
            | AlarmControlPanelEntityFeature.ARM_HOME
            | AlarmControlPanelEntityFeature.ARM_NIGHT
            | AlarmControlPanelEntityFeature.TRIGGER
        )

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self._handle_alarm_update)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self._handle_alarm_update)
        if self._open_issues_refresh_task is not None:
            self._open_issues_refresh_task.cancel()
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    def _handle_alarm_update(self) -> None:
        """Publish alarm pushes and associate spontaneous actors with transitions."""
        current_state = self.alarm_state
        previous_state = self._last_alarm_state
        self._last_alarm_state = current_state
        event_sequence = self._device.alarm_event_sequence
        has_new_actor = event_sequence != self._last_alarm_event_sequence
        actor = self._device.latest_alarm_actor if has_new_actor else None
        actor_type = self._device.latest_alarm_actor_type if has_new_actor else None
        actor_target = self._device.latest_alarm_event_target if has_new_actor else None
        self._last_alarm_event_sequence = event_sequence

        state_changed = (
            current_state != previous_state
            and current_state in self._ACTOR_HISTORY_STATES
        )
        if state_changed:
            self._attr_changed_by = None
            self._changed_by_type = None
            if (
                actor
                and actor_type
                and self._actor_target_matches_state(actor_target, current_state)
            ):
                self._attr_changed_by = actor
                self._changed_by_type = actor_type
                self._pending_alarm_actor = None
            elif self._pending_alarm_actor and self._actor_target_matches_state(
                self._pending_alarm_actor[0], current_state
            ):
                self._attr_changed_by = self._pending_alarm_actor[1]
                self._changed_by_type = self._pending_alarm_actor[2]
                self._pending_alarm_actor = None
            else:
                self._pending_alarm_actor = None
        elif actor and actor_type and actor_target:
            if self._actor_target_matches_state(actor_target, current_state):
                self._attr_changed_by = actor
                self._changed_by_type = actor_type
            else:
                # TYDOM may publish eventAlarm just before alarmMode changes.
                self._pending_alarm_actor = (actor_target, actor, actor_type)

        self.async_write_ha_state()

    def _schedule_open_issues_refresh(
        self, *, after_unconfirmed_arm: bool = False
    ) -> None:
        """Fetch the central-reported blockers after a refused arm command."""
        if (
            self._open_issues_refresh_task is None
            or self._open_issues_refresh_task.done()
        ):
            self._open_issues_refresh_task = self.hass.async_create_task(
                self._async_refresh_open_issues(after_unconfirmed_arm),
                "Refresh TYXAL open issues after refused arming",
            )

    async def _async_refresh_open_issues(
        self, after_unconfirmed_arm: bool = False
    ) -> None:
        """Refresh issue details after an arm command that did not complete."""
        if after_unconfirmed_arm:
            # Some older gateways do not publish ACK or DENIED for alarm
            # cdata. Give their normal state push time to arrive before
            # deciding whether the command was refused.
            await asyncio.sleep(_UNCONFIRMED_ARMING_SETTLE_DELAY)
            if self.alarm_state != AlarmControlPanelState.DISARMED:
                self._device.clear_open_issues()
                self.async_write_ha_state()
                return
        else:
            # The command result can precede the central's event/history
            # update. Waiting avoids querying OPEN_ISSUES before it exists.
            await asyncio.sleep(_REFUSED_ARMING_SETTLE_DELAY)
        try:
            # This is limited to refused or unconfirmed arm attempts. Use the
            # normal history timeout, rather than the short startup probe for
            # optional alarm-history sensors.
            await self._device.get_open_issues()
        except TydomOpenIssuesNotReadyError:
            # One central reports the DENIED command outcome before publishing
            # its refusal event. Retry once after the history record settles.
            await asyncio.sleep(_OPEN_ISSUES_RETRY_DELAY)
            try:
                await self._device.get_open_issues()
            except Exception:
                LOGGER.debug(
                    "Unable to retrieve detailed open issues after refused arming for %s",
                    self._device.device_id,
                    exc_info=True,
                )
        except Exception:
            LOGGER.debug(
                "Unable to retrieve detailed open issues after refused arming for %s",
                self._device.device_id,
                exc_info=True,
            )

    @staticmethod
    def _actor_target_matches_state(target, state) -> bool:
        """Return whether an actor event describes the current HA alarm state."""
        if target == "disarmed":
            return state == AlarmControlPanelState.DISARMED
        if target == "armed_away":
            return state == AlarmControlPanelState.ARMED_AWAY
        return target == "armed" and state in {
            AlarmControlPanelState.ARMED_AWAY,
            AlarmControlPanelState.ARMED_HOME,
            AlarmControlPanelState.ARMED_NIGHT,
        }

    @property
    def changed_by(self) -> str | None:
        """Return the actor resolved for the latest alarm transition."""
        return self._attr_changed_by

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return alarm actor metadata and current central-reported issues."""
        attributes: dict[str, Any] = {}
        if self._changed_by_type is not None:
            attributes["changed_by_type"] = self._changed_by_type
        if self._device.open_issues is not None:
            attributes["open_issue_count"] = len(self._device.open_issues)
            attributes["open_issues"] = self._device.open_issues
        return attributes

    @property
    def alarm_state(self) -> AlarmControlPanelState:
        """Return the alarm state."""
        # alarmMode :  "OFF", "ON", "TEST", "ZONE", "MAINTENANCE"
        # alarmState: "OFF", "DELAYED", "ON", "QUIET"
        if hasattr(self._device, "alarmMode"):
            alarm_mode = getattr(self._device, "alarmMode", None)
            if alarm_mode == "MAINTENANCE":
                return AlarmControlPanelState.DISARMED

            if alarm_mode == "OFF":
                return AlarmControlPanelState.DISARMED
            if alarm_mode == "ON":
                alarm_state = getattr(self._device, "alarmState", None)
                if alarm_state == "OFF":
                    return AlarmControlPanelState.ARMED_AWAY
                return AlarmControlPanelState.TRIGGERED
            if alarm_mode in ("ZONE", "PART"):
                alarm_state = getattr(self._device, "alarmState", None)
                if alarm_state == "OFF":
                    configured_mode = self._device.get_alarm_mode_from_zones()

                    if configured_mode == "night":
                        return AlarmControlPanelState.ARMED_NIGHT

                    if configured_mode == "away":
                        return AlarmControlPanelState.ARMED_AWAY

                    return AlarmControlPanelState.ARMED_HOME

                return AlarmControlPanelState.TRIGGERED
        return AlarmControlPanelState.TRIGGERED

    @property
    def icon(self) -> str:
        """Return the icon for the alarm based on state."""
        state = self.alarm_state
        if state == AlarmControlPanelState.TRIGGERED:
            return "mdi:shield-alert"
        elif state == AlarmControlPanelState.ARMED_AWAY:
            return "mdi:shield-home"
        elif state == AlarmControlPanelState.ARMED_HOME:
            return "mdi:shield-home-outline"
        elif state == AlarmControlPanelState.ARMED_NIGHT:
            return "mdi:shield-moon"
        elif state == AlarmControlPanelState.PENDING:
            return "mdi:shield-clock"
        else:
            return "mdi:shield-off"

    @property
    def device_info(self):
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return info

    async def async_set_mode_using_stored_pin(self, mode: str) -> None:
        """Run a normal alarm command with this gateway's configured PIN."""
        commands = {
            "away": self.async_alarm_arm_away,
            "home": self.async_alarm_arm_home,
            "night": self.async_alarm_arm_night,
            "disarm": self.async_alarm_disarm,
        }
        command = commands.get(mode)
        if command is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unsupported_stored_pin_alarm_mode",
            )

        stored_pin = self._device._tydom_client._alarm_pin
        if stored_pin is None or not str(stored_pin).strip():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="stored_alarm_pin_missing",
            )

        # Supply the PIN explicitly without changing the standard HA action
        # handlers or the code request shown by the alarm panel.
        await command(str(stored_pin).strip())

    async def async_alarm_disarm(self, code=None) -> None:
        """Send disarm command."""
        await self._run_alarm_command(self._device.alarm_disarm(code), "disarming")

    async def async_alarm_arm_away(self, code=None) -> None:
        """Send arm away command."""
        await self._run_alarm_command(self._device.alarm_arm_away(code), "arming")

    async def async_alarm_arm_home(self, code=None) -> None:
        """Send arm home command."""
        await self._run_alarm_command(self._device.alarm_arm_home(code), "arming")

    async def async_alarm_arm_night(self, code=None) -> None:
        """Send arm night command."""
        await self._run_alarm_command(self._device.alarm_arm_night(code), "arming")

    async def async_alarm_trigger(self, code=None) -> None:
        """Send alarm trigger command."""
        await self._run_alarm_command(self._device.alarm_trigger(code), "triggering")

    async def _run_alarm_command(self, command, operation: str) -> None:
        """Run an alarm command and expose a negative gateway result in HA."""
        try:
            command_confirmed = await command
        except TydomAlarmCommandError as err:
            if err.result == "DENIED":
                if operation == "arming":
                    self._schedule_open_issues_refresh()
                raise HomeAssistantError(
                    f"The alarm system refused {operation}. Check the reported "
                    "defects before trying again."
                ) from err
            raise HomeAssistantError(
                f"The alarm system rejected {operation} ({err.result})."
            ) from err
        if operation == "arming" and command_confirmed is False:
            # The gateway did not publish ACK/DENIED. Check its state after a
            # short delay and retrieve blockers only if it remained disarmed.
            self._schedule_open_issues_refresh(after_unconfirmed_arm=True)
        elif operation == "arming":
            self._device.clear_open_issues()
            self.async_write_ha_state()

    async def async_force_arm(self, code: str, mode: str) -> None:
        """Force arming only after an explicit Home Assistant action."""
        try:
            await self._device.force_arm(mode, code)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        except TydomAlarmCommandError as err:
            raise HomeAssistantError(
                f"The alarm system rejected forced arming ({err.result})."
            ) from err

    async def async_acknowledge_events(self, code=None) -> None:
        """Acknowledge alarm events."""
        await self._device.acknowledge_events(code)

    async def async_get_events(self, event_type=None) -> list:
        """Get alarm events."""
        return await self._device.get_events(event_type or "UNACKED_EVENTS")

    async def async_get_open_issues(self) -> list:
        """Return the products the central currently reports as blocking arming."""
        return await self._device.get_open_issues()

    async def async_get_product_defects(
        self, defect_type: str = "CURRENT_DEFECTS"
    ) -> list:
        """Return per-product records of a CS8000 defect history view."""
        try:
            return await self._device.get_product_defects(defect_type)
        except TydomProductDefectsError as err:
            raise HomeAssistantError(str(err)) from err

    async def async_get_alarm_products(self) -> dict[str, list[dict[str, Any]]]:
        """Return the products and zones configured on the alarm."""
        return await self._device.get_alarm_products()

    async def async_get_alarm_product_configuration(
        self, code: str, product_id: int
    ) -> dict[str, Any]:
        """Return the common configuration of one alarm product."""
        try:
            return await self._device.get_alarm_product_configuration(code, product_id)
        except Exception as err:
            raise HomeAssistantError(
                "The CS8000 rejected the configuration request. Ensure it is in "
                "maintenance mode and use its installer code."
            ) from err

    async def async_enter_alarm_maintenance(self, code: str) -> None:
        """Put the TYXAL central unit into maintenance mode."""
        try:
            await self._device.enter_alarm_maintenance(code)
        except Exception as err:
            raise HomeAssistantError(
                "The CS8000 could not enter maintenance mode. Check the installer code "
                "and ensure the alarm is disarmed."
            ) from err

    async def async_exit_alarm_maintenance(self, code: str) -> None:
        """Take the TYXAL central unit out of maintenance mode."""
        try:
            await self._device.exit_alarm_maintenance(code)
        except Exception as err:
            raise HomeAssistantError(
                "The CS8000 could not leave maintenance mode. Check the installer code."
            ) from err

    async def async_configure_alarm_product(
        self,
        code: str,
        product_id: int,
        active: bool | None = None,
        zone: int | None = None,
    ) -> None:
        """Enable, disable or reassign one alarm product."""
        if active is None and zone is None:
            raise HomeAssistantError("At least one of active or zone must be supplied")
        try:
            await self._device.configure_alarm_product(
                code, product_id, active=active, zone=zone
            )
        except Exception as err:
            raise HomeAssistantError(
                "The CS8000 rejected the product change. Ensure it is in "
                "maintenance mode and use its installer code."
            ) from err

    async def async_rename_alarm_zone(self, code: str, zone_id: int, name: str) -> None:
        """Rename one alarm zone."""
        try:
            await self._device.rename_alarm_zone(code, zone_id, name)
        except Exception as err:
            raise HomeAssistantError(
                "The CS8000 rejected the zone change. Ensure it is in "
                "maintenance mode and use its installer code."
            ) from err


class HaWeather(WeatherEntity, HAEntity):
    """Representation of a weather entity."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_icon = "mdi:weather-partly-cloudy"
    _attr_has_entity_name = True

    tydom_ha_condition = {
        "UNAVAILABLE": None,
        "DAY_CLEAR_SKY": ATTR_CONDITION_SUNNY,
        "DAY_FEW_CLOUDS": ATTR_CONDITION_CLOUDY,
        "DAY_SCATTERED_CLOUDS": ATTR_CONDITION_CLOUDY,
        "DAY_BROKEN_CLOUDS": ATTR_CONDITION_CLOUDY,
        "DAY_SHOWER_RAIN": ATTR_CONDITION_POURING,
        "DAY_RAIN": ATTR_CONDITION_RAINY,
        "DAY_THUNDERSTORM": ATTR_CONDITION_LIGHTNING,
        "DAY_SNOW": ATTR_CONDITION_SNOWY,
        "DAY_MIST": ATTR_CONDITION_FOG,
        "NIGHT_CLEAR_SKY": ATTR_CONDITION_CLEAR_NIGHT,
        "NIGHT_FEW_CLOUDS": ATTR_CONDITION_CLOUDY,
        "NIGHT_SCATTERED_CLOUDS": ATTR_CONDITION_CLOUDY,
        "NIGHT_BROKEN_CLOUDS": ATTR_CONDITION_CLOUDY,
        "NIGHT_SHOWER_RAIN": ATTR_CONDITION_POURING,
        "NIGHT_RAIN": ATTR_CONDITION_RAINY,
        "NIGHT_THUNDERSTORM": ATTR_CONDITION_LIGHTNING,
        "NIGHT_SNOW": ATTR_CONDITION_SNOWY,
        "NIGHT_MIST": ATTR_CONDITION_FOG,
    }

    units = {
        "outTemperature": UnitOfTemperature.CELSIUS,
        "maxDailyOutTemp": UnitOfTemperature.CELSIUS,
    }

    def __init__(
        self,
        device: TydomWeather,
        hass,
        *,
        registry_device_id: str | None = None,
        registry_device_name: str | None = None,
        registry_translation_key: str | None = None,
        registry_parent_device_id: str | None = None,
        unique_id_suffix: str = "",
    ) -> None:
        """Initialize the sensor."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_weather{unique_id_suffix}"
        self._attr_name = None  # primary entity inherits device name
        self._registered_sensors = []
        if registry_device_id is not None:
            self._registry_device_id_override = str(registry_device_id)
            self._registry_device_name_override = str(registry_device_name)
        if registry_translation_key is not None:
            self._registry_translation_key_override = registry_translation_key
        if registry_parent_device_id is not None:
            self._registry_parent_device_id_override = str(registry_parent_device_id)
        if (
            self._device._metadata is not None
            and "dailyPower" in self._device._metadata
            and "unit" in self._device._metadata["dailyPower"]
        ):
            self.units["dailyPower"] = self._device._metadata["dailyPower"]["unit"]
        if (
            self._device._metadata is not None
            and "currentPower" in self._device._metadata
            and "unit" in self._device._metadata["currentPower"]
        ):
            self.units["currentPower"] = self._device._metadata["currentPower"]["unit"]

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def native_temperature(self) -> float | None:
        """Return current temperature in C."""
        if hasattr(self._device, "outTemperature"):
            temp = getattr(self._device, "outTemperature", None)
            if temp is not None:
                return float(temp)
        return None

    @property
    def condition(self) -> str | None:
        """Return current weather condition."""
        if hasattr(self._device, "weather"):
            weather = getattr(self._device, "weather", None)
            if weather is not None and weather in self.tydom_ha_condition:
                return self.tydom_ha_condition[weather]
        return None

    @property
    def device_info(self):
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        registry_device_id = getattr(
            self,
            "_registry_device_id_override",
            self._device.registry_device_id,
        )
        registry_device_name = getattr(
            self,
            "_registry_device_name_override",
            self._device.registry_device_name,
        )
        grouped_with_parent = registry_device_id != self._device.device_id
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, registry_device_id)},
            "manufacturer": device_info["manufacturer"],
        }
        if translation_key := getattr(self, "_registry_translation_key_override", None):
            info["translation_key"] = translation_key
        else:
            info["name"] = registry_device_name
        if "model" in device_info and not grouped_with_parent:
            info["model"] = device_info["model"]
        if parent_device_id := getattr(
            self, "_registry_parent_device_id_override", None
        ):
            if parent_registry_device_id := _get_tydom_registry_device_id(
                self.hass, self._device, parent_device_id
            ):
                info["via_device_id"] = parent_registry_device_id
        return self._enrich_device_info(info)


class HaMoisture(BinarySensorEntity, HAEntity):
    """Representation of an leak detector sensor."""

    _attr_should_poll = False
    _attr_supported_features: int | None = None
    _attr_icon = "mdi:water"
    _attr_has_entity_name = True
    consumed_attrs = frozenset({"techWaterDefect"})

    def __init__(self, device: TydomWater, hass) -> None:
        """Initialize TydomSmoke."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_moisture"
        self._attr_name = None  # primary entity inherits device name
        self._state = False
        self._registered_sensors = []
        self._attr_device_class = BinarySensorDeviceClass.MOISTURE

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def is_on(self) -> bool:
        """Return the state of the sensor."""
        if hasattr(self._device, "techWaterDefect"):
            return bool(getattr(self._device, "techWaterDefect", False))
        return False

    @property
    def device_info(self):
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return info


class HaThermo(SensorEntity, HAEntity):
    """Representation of a thermometer."""

    _attr_icon = "mdi:thermometer"
    _attr_has_entity_name = True
    consumed_attrs = frozenset({"outTemperature"})

    def __init__(self, device: TydomThermo, hass) -> None:
        """Initialize TydomSmoke."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_thermos"
        self._attr_name = None  # primary entity inherits device name
        self._state = False
        self._registered_sensors = []
        self._attr_device_class = SensorDeviceClass.TEMPERATURE
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def state(self) -> float | None:
        """Return the state of the sensor."""
        if hasattr(self._device, "outTemperature"):
            temp = getattr(self._device, "outTemperature", None)
            if temp is not None:
                return float(temp)
        return None

    @property
    def device_info(self):
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return info


class HaSun(SensorEntity, HAEntity):
    """Representation of a Tysense Sun irradiance sensor."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.IRRADIANCE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "W/m²"
    consumed_attrs = frozenset({"lightPower"})

    def __init__(self, device: TydomSun, hass) -> None:
        """Initialise a Tysense Sun sensor."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        # Reuse the generic lightPower sensor identifier so its entity registry
        # entry and recorder history can survive the dedicated implementation.
        self._attr_unique_id = f"{self._device.device_id}_lightPower"
        self._attr_name = None
        self._registered_sensors = []

    async def async_added_to_hass(self) -> None:
        """Refresh the entity on every device push."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def native_value(self) -> float | int | None:
        """Return solar irradiance in watts per square metre."""
        return getattr(self._device, "lightPower", None)

    @property
    def device_info(self) -> DeviceInfo:
        """Return information for the physical Tysense Sun probe."""
        return self._enrich_device_info(
            {
                "identifiers": {(DOMAIN, self._device.device_id)},
                "name": self._device.device_name,
                "manufacturer": "Delta Dore",
                "model": "Tysense Sun",
            }
        )


class HAGenericBinarySensor(BinarySensorEntity, HAEntity):
    """Primary binary sensor for an otherwise unknown TYDOM device."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, device: TydomDevice, hass: Any, attribute: str) -> None:
        """Initialize a generic device whose primary state is binary."""
        self.hass = hass
        self._device = device
        self._attribute = attribute
        self._attr_unique_id = f"{self._device.device_id}_sensor"
        self._attr_name = None
        self._registered_sensors = [attribute]

    @property
    def is_on(self) -> bool | None:
        """Return the primary TYDOM state as a HA boolean."""
        return normalize_binary_state(
            getattr(self._device, self._attribute, None), allow_numeric=True
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Return information for the unknown physical device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)


class HASensor(SensorEntity, HAEntity):
    """Representation of a generic sensor for unknown device types."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, device: TydomDevice, hass, *, set_primary: bool = True) -> None:
        """Initialize HASensor."""
        self.hass = hass
        self._device = device
        self._set_primary = set_primary
        if self._set_primary:
            self._device._ha_device = self
        battery_attributes = self._device.battery_level_attributes
        self.sensor_classes = dict.fromkeys(
            battery_attributes, SensorDeviceClass.BATTERY
        )
        self.state_classes = dict.fromkeys(
            battery_attributes, SensorStateClass.MEASUREMENT
        )
        self.units = dict.fromkeys(battery_attributes, PERCENTAGE)
        self.entity_profile_hidden = bool(
            getattr(device, "is_physical_tywell_control", False)
        )
        if self.entity_profile_hidden:
            self._attr_entity_registry_enabled_default = False
        self._attr_unique_id = f"{self._device.device_id}_sensor"
        self._attr_name = None  # primary entity inherits device name
        self._registered_sensors = []

    def get_sensors(self):
        """Classify Tywell battery readings even when they arrive after setup."""
        for attribute in self._device.battery_level_attributes:
            self.sensor_classes[attribute] = SensorDeviceClass.BATTERY
            self.state_classes[attribute] = SensorStateClass.MEASUREMENT
            self.units[attribute] = PERCENTAGE
        return super().get_sensors()

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        if self._set_primary:
            self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def native_value(self):
        """Return the native value of the sensor."""
        # Try to get a meaningful value from the device
        # Look for common attributes
        for attr in ["level", "position", "temperature", "value", "state"]:
            if hasattr(self._device, attr):
                return getattr(self._device, attr)
        # If no value found, return None (unknown state)
        return None

    @property
    def device_info(self):
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return info


class HAScene(Scene, HAEntity):
    """Representation of a Tydom Scene."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    # Filtrer les attributs bruts pour ne garder que les versions formatées
    filtered_attrs = ["grpAct", "epAct", "scene_id", "type", "picto", "rule_id"]

    # Mapping des pictos Tydom vers les icônes Material Design
    PICTO_ICON_MAPPING = {
        "light": "mdi:lightbulb",
        "lights": "mdi:lightbulb-group",
        "shutter": "mdi:window-shutter",
        "shutters": "mdi:window-shutter",
        "heating": "mdi:radiator",
        "thermostat": "mdi:thermostat",
        "alarm": "mdi:shield-home",
        "alarm_off": "mdi:shield-off",
        "alarm_on": "mdi:shield",
        "door": "mdi:door",
        "window": "mdi:window-open",
        "garage": "mdi:garage",
        "gate": "mdi:gate",
        "scene": "mdi:palette",
        "scenario": "mdi:palette",
        "home": "mdi:home",
        "away": "mdi:home-export",
        "night": "mdi:weather-night",
        "day": "mdi:weather-sunny",
        "comfort": "mdi:sofa",
        "eco": "mdi:leaf",
        "vacation": "mdi:airplane",
    }

    def __init__(self, device: TydomScene, hass) -> None:
        """Initialize HAScene."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_scene"
        # Store base name, name with zone will be calculated in async_added_to_hass
        self._base_name = self._device.device_name
        self._attr_name = self._base_name  # Temporary name, will be updated
        # Make scene editable in Home Assistant
        self._attr_is_editable = True
        # Cache to avoid repeated searches
        self._cached_tywell_device_id: str | None = None
        self._cached_zone: str | None = None
        self._cached_affected_device_ids: set[str] | None = None
        # Store related entity IDs for scene configuration
        self._related_entity_ids: list[str] = []
        # Store entity states for scene editor (dict of entity_id -> state dict)
        self._scene_entities: dict[str, Any] = {}

    def _is_twc_scene(self) -> bool:
        """Check if this scene is a TWC (Tywell Control) scene.

        TWC scenes typically have names containing TWC_UP, TWC_DOWN, TWC_STOP,
        or variations like TWC UP, TWC DOWN, etc.
        """
        return self.twc_action is not None

    @property
    def twc_action(self) -> str | None:
        """Return the cover action represented by this TWC scenario."""
        return get_twc_scene_action(self._device.device_name)

    def _get_zone_from_scene(self) -> str | None:
        """Extract zone (Jour/Nuit or Day/Night) from scene name, grpAct, or epAct.

        Returns translation key: "day" or "night" (not the translated string).
        """
        # Use cache if available
        if self._cached_zone is not None:
            return self._cached_zone

        zone = None
        # Priority 1: Analyze scene name
        name = self._device.device_name.upper()
        # Detect French and English patterns
        day_patterns = ["JOUR", "DAY", " J ", "_J_", "-J-"]
        night_patterns = ["NUIT", "NIGHT", " N ", "_N_", "-N-"]

        # Check for day patterns (but not if night is also present)
        if any(pattern in name for pattern in day_patterns) and not any(
            pattern in name for pattern in night_patterns
        ):
            zone = "day"
        # Check for night patterns
        elif any(pattern in name for pattern in night_patterns):
            zone = "night"

        # Priority 2: Analyze grpAct if zone not found
        if zone is None:
            grp_act = getattr(self._device, "grpAct", None)
            if grp_act and isinstance(grp_act, list):
                for group in grp_act:
                    if isinstance(group, dict):
                        group_id = group.get("id")
                        if group_id:
                            # Try to get group name from groups_data first
                            group_id_str = str(group_id)
                            group_info = groups_data.get(group_id_str, {})
                            group_name = group_info.get("name", "").upper()

                            # Fallback to device_name if not in groups_data
                            if not group_name:
                                group_name = device_name.get(group_id_str, "").upper()

                            if any(pattern in group_name for pattern in day_patterns):
                                zone = "day"
                                break
                            if any(pattern in group_name for pattern in night_patterns):
                                zone = "night"
                                break

        # Priority 3: Analyze epAct if zone still not found
        if zone is None:
            ep_act = getattr(self._device, "epAct", None)
            if ep_act and isinstance(ep_act, list):
                for endpoint in ep_act:
                    if isinstance(endpoint, dict):
                        dev_id = endpoint.get("devId")
                        ep_id = endpoint.get("epId")

                        # Try to find device name
                        device_id_str = None
                        if ep_id and dev_id:
                            if ep_id == dev_id:
                                device_id_str = str(ep_id)
                            else:
                                device_id_str = f"{ep_id}_{dev_id}"
                        elif ep_id:
                            device_id_str = str(ep_id)
                        elif dev_id:
                            device_id_str = str(dev_id)

                        if device_id_str:
                            endpoint_name = device_name.get(device_id_str, "").upper()
                            if any(
                                pattern in endpoint_name for pattern in day_patterns
                            ):
                                zone = "day"
                                break
                            if any(
                                pattern in endpoint_name for pattern in night_patterns
                            ):
                                zone = "night"
                                break

        # Cache result
        self._cached_zone = zone
        return zone

    def _get_translated_zone_name(self, zone_key: str | None) -> str | None:
        """Get translated zone name (Jour/Nuit or Day/Night)."""
        if not zone_key:
            return None

        # Simple translation dictionary based on hass language
        if self.hass and hasattr(self.hass, "config"):
            language = self.hass.config.language
            if language.startswith("fr"):
                return (
                    "Jour"
                    if zone_key == "day"
                    else "Nuit"
                    if zone_key == "night"
                    else None
                )
            else:
                return (
                    "Day"
                    if zone_key == "day"
                    else "Night"
                    if zone_key == "night"
                    else None
                )

        # Default French fallback
        return "Jour" if zone_key == "day" else "Nuit" if zone_key == "night" else None

    def _get_translated_device_name(
        self, device_key: str, zone_key: str | None = None
    ) -> str:
        """Get translated device name."""
        # Simple translation dictionary based on hass language
        if self.hass and hasattr(self.hass, "config"):
            language = self.hass.config.language
            if language.startswith("fr"):
                if device_key == "tywell_control":
                    zone_name = (
                        self._get_translated_zone_name(zone_key) if zone_key else None
                    )
                    return f"Tywell Control {zone_name or ''}".strip()
                elif device_key == "tydom_scenes":
                    zone_name = (
                        self._get_translated_zone_name(zone_key) if zone_key else None
                    )
                    return (
                        f"Scènes Tydom {zone_name or ''}".strip()
                        if zone_name
                        else "Scènes Tydom"
                    )
            else:
                if device_key == "tywell_control":
                    zone_name = (
                        self._get_translated_zone_name(zone_key) if zone_key else None
                    )
                    return f"Tywell Control {zone_name or ''}".strip()
                elif device_key == "tydom_scenes":
                    zone_name = (
                        self._get_translated_zone_name(zone_key) if zone_key else None
                    )
                    return (
                        f"Tydom Scenes {zone_name or ''}".strip()
                        if zone_name
                        else "Tydom Scenes"
                    )

        # Default French fallback
        if device_key == "tywell_control":
            zone_name = self._get_translated_zone_name(zone_key) if zone_key else None
            return f"Tywell Control {zone_name or ''}".strip()
        elif device_key == "tydom_scenes":
            zone_name = self._get_translated_zone_name(zone_key) if zone_key else None
            return (
                f"Scènes Tydom {zone_name or ''}".strip()
                if zone_name
                else "Scènes Tydom"
            )
        return device_key

    def _get_affected_device_ids(self) -> set[str]:
        """Extract device IDs affected by this scene from grpAct and epAct.

        Returns a set of device IDs that are controlled by this scene.
        Uses groups_data to resolve group IDs to device IDs.
        Improved with better edge case handling and consistency validation.
        """
        # Use cache if available
        if self._cached_affected_device_ids is not None:
            return self._cached_affected_device_ids

        affected_device_ids: set[str] = set()
        unresolved_groups: list[str] = []
        unresolved_endpoints: list[dict] = []

        try:
            hub_instance = self._get_hub()
            if not hub_instance or not hasattr(hub_instance, "devices"):
                self._cached_affected_device_ids = affected_device_ids
                return affected_device_ids

            grp_act = getattr(self._device, "grpAct", None)
            ep_act = getattr(self._device, "epAct", None)

            # Extract IDs from grpAct using groups_data
            if grp_act and isinstance(grp_act, list):
                for group in grp_act:
                    if isinstance(group, dict):
                        group_id = group.get("id")
                        if group_id:
                            group_id_str = str(group_id)

                            # Resolve group ID to device IDs using groups_data
                            if group_id_str in groups_data:
                                group_info = groups_data[group_id_str]
                                device_ids_from_group = group_info.get("devices", [])

                                if not device_ids_from_group:
                                    LOGGER.warning(
                                        "Group %s exists but has no devices for scene %s",
                                        group_id_str,
                                        self._device.device_id,
                                    )
                                    unresolved_groups.append(group_id_str)
                                    continue

                                resolved_count = 0
                                for device_id in device_ids_from_group:
                                    # Verify the device exists in hub
                                    if device_id in hub_instance.devices:
                                        affected_device_ids.add(device_id)
                                        resolved_count += 1
                                    else:
                                        # Try to find the device with different formats
                                        # Sometimes the device ID format might differ
                                        found_match = False
                                        for (
                                            known_device_id,
                                            known_device,
                                        ) in hub_instance.devices.items():
                                            # Try exact match first
                                            if device_id == known_device_id:
                                                affected_device_ids.add(known_device_id)
                                                resolved_count += 1
                                                found_match = True
                                                break

                                            # Try device_id attribute
                                            if hasattr(known_device, "device_id"):
                                                if (
                                                    str(known_device.device_id)
                                                    == device_id
                                                ):
                                                    affected_device_ids.add(
                                                        known_device_id
                                                    )
                                                    resolved_count += 1
                                                    found_match = True
                                                    break

                                            # Try _id attribute
                                            if hasattr(known_device, "_id"):
                                                if str(known_device._id) == device_id:
                                                    affected_device_ids.add(
                                                        known_device_id
                                                    )
                                                    resolved_count += 1
                                                    found_match = True
                                                    break

                                            # Last resort: partial match
                                            if (
                                                device_id in known_device_id
                                                or known_device_id in device_id
                                            ):
                                                affected_device_ids.add(known_device_id)
                                                resolved_count += 1
                                                found_match = True
                                                LOGGER.debug(
                                                    "Partial match: group device %s -> hub device %s",
                                                    device_id,
                                                    known_device_id,
                                                )
                                                break

                                        if not found_match:
                                            LOGGER.debug(
                                                "Device %s from group %s not found in hub for scene %s",
                                                device_id,
                                                group_id_str,
                                                self._device.device_id,
                                            )

                                if resolved_count > 0:
                                    LOGGER.debug(
                                        "Resolved group %s to %d/%d device(s) for scene %s",
                                        group_id_str,
                                        resolved_count,
                                        len(device_ids_from_group),
                                        self._device.device_id,
                                    )
                                else:
                                    unresolved_groups.append(group_id_str)
                            else:
                                # Fallback: check if group ID is directly a device ID
                                if group_id_str in hub_instance.devices:
                                    affected_device_ids.add(group_id_str)
                                    LOGGER.debug(
                                        "Group ID %s resolved as direct device ID for scene %s",
                                        group_id_str,
                                        self._device.device_id,
                                    )
                                else:
                                    unresolved_groups.append(group_id_str)
                                    LOGGER.debug(
                                        "Group %s not found in groups_data for scene %s",
                                        group_id_str,
                                        self._device.device_id,
                                    )

            # Extract IDs from epAct with improved resolution
            # Format: {"devId": X, "epId": Y, "state": [...]} or {"id": X, "state": [...]}
            if ep_act and isinstance(ep_act, list):
                for endpoint in ep_act:
                    if isinstance(endpoint, dict):
                        # Handle both formats: {"devId": X, "epId": Y} and {"id": X}
                        dev_id = endpoint.get("devId") or endpoint.get("id")
                        ep_id = endpoint.get("epId") or endpoint.get("id")

                        # Priority order for device ID resolution:
                        # 1. Format "{epId}_{devId}" if both exist and different
                        # 2. Format "epId" if epId exists
                        # 3. Format "devId" if devId exists
                        # 4. Check in hub.devices for any match

                        candidate_ids = []

                        if ep_id and dev_id:
                            if ep_id == dev_id:
                                # Same ID, use epId format
                                candidate_ids.append(str(ep_id))
                            else:
                                # Different IDs, try both formats
                                candidate_ids.append(f"{ep_id}_{dev_id}")
                                candidate_ids.append(str(ep_id))
                                candidate_ids.append(str(dev_id))
                        elif ep_id:
                            candidate_ids.append(str(ep_id))
                        elif dev_id:
                            candidate_ids.append(str(dev_id))

                        if not candidate_ids:
                            unresolved_endpoints.append(endpoint)
                            LOGGER.debug(
                                "Endpoint in epAct has no valid ID for scene %s: %s",
                                self._device.device_id,
                                endpoint,
                            )
                            continue

                        # Try each candidate ID
                        found = False
                        for candidate_id in candidate_ids:
                            if candidate_id in hub_instance.devices:
                                affected_device_ids.add(candidate_id)
                                found = True
                                LOGGER.debug(
                                    "Resolved epAct endpoint (devId=%s, epId=%s) to device %s",
                                    dev_id,
                                    ep_id,
                                    candidate_id,
                                )
                                break

                            # Also check device_id and _id attributes
                            for (
                                known_device_id,
                                known_device,
                            ) in hub_instance.devices.items():
                                if (
                                    hasattr(known_device, "device_id")
                                    and str(known_device.device_id) == candidate_id
                                ):
                                    affected_device_ids.add(known_device_id)
                                    found = True
                                    LOGGER.debug(
                                        "Resolved epAct endpoint (devId=%s, epId=%s) to device %s via device_id",
                                        dev_id,
                                        ep_id,
                                        known_device_id,
                                    )
                                    break
                                if (
                                    hasattr(known_device, "_id")
                                    and str(known_device._id) == candidate_id
                                ):
                                    affected_device_ids.add(known_device_id)
                                    found = True
                                    LOGGER.debug(
                                        "Resolved epAct endpoint (devId=%s, epId=%s) to device %s via _id",
                                        dev_id,
                                        ep_id,
                                        known_device_id,
                                    )
                                    break

                            if found:
                                break

                        if not found:
                            # Last resort: try partial matches
                            for known_device_id in hub_instance.devices:
                                for candidate_id in candidate_ids:
                                    if (
                                        candidate_id in known_device_id
                                        or known_device_id in candidate_id
                                    ):
                                        affected_device_ids.add(known_device_id)
                                        LOGGER.debug(
                                            "Resolved epAct endpoint (devId=%s, epId=%s) to device %s (partial match)",
                                            dev_id,
                                            ep_id,
                                            known_device_id,
                                        )
                                        found = True
                                        break
                                if found:
                                    break

                            if not found:
                                unresolved_endpoints.append(endpoint)
                                LOGGER.debug(
                                    "Could not resolve epAct endpoint (devId=%s, epId=%s) for scene %s",
                                    dev_id,
                                    ep_id,
                                    self._device.device_id,
                                )

            # Log warnings for unresolved items
            if unresolved_groups:
                LOGGER.warning(
                    "Scene %s has %d unresolved group(s): %s",
                    self._device.device_id,
                    len(unresolved_groups),
                    unresolved_groups,
                )

            if unresolved_endpoints:
                LOGGER.warning(
                    "Scene %s has %d unresolved endpoint(s)",
                    self._device.device_id,
                    len(unresolved_endpoints),
                )

            # Cache result
            self._cached_affected_device_ids = affected_device_ids
            LOGGER.debug(
                "Scene %s affects %d device(s): %s",
                self._device.device_id,
                len(affected_device_ids),
                list(affected_device_ids),
            )
            return affected_device_ids
        except Exception as e:
            LOGGER.warning(
                "Error while extracting affected device IDs for scene %s: %s",
                self._device.device_id,
                e,
                exc_info=True,
            )
            self._cached_affected_device_ids = set()
            return set()

    def _find_tywell_device(self, zone: str | None = None) -> str | None:
        """Find the physical Tywell controller associated with a TWC scene.

        Args:
            zone: Optional zone filter ("day" or "night") to narrow search.

        Returns:
            Device ID of the Tywell Control device, or None if not found.

        """
        # Use cache if available
        if self._cached_tywell_device_id is not None:
            return self._cached_tywell_device_id

        try:
            hub_instance = self._get_hub()
            if not hub_instance or not hasattr(hub_instance, "devices"):
                return None

            # Use the affected device IDs method
            affected_device_ids = self._get_affected_device_ids()

            # Search for Tywell Control in affected devices. Area climates
            # are synthetic proxies; resolve them to their physical endpoint
            # before checking the controller profile or zone.
            tywell_keywords = ["TYWELL", "CONTROL", "TYWELL CONTROL"]

            for affected_device_id in affected_device_ids:
                device_id = affected_device_id
                device = hub_instance.devices.get(device_id)
                if device is None:
                    continue
                if getattr(device, "is_derived_area_climate", False):
                    device_id = str(
                        getattr(device, "source_device_id", affected_device_id)
                    )
                    device = hub_instance.devices.get(device_id)
                    if device is None:
                        continue

                device_name_attr = (getattr(device, "device_name", "") or "").upper()
                product_name = (getattr(device, "productName", "") or "").upper()
                device_type_attr = (getattr(device, "device_type", "") or "").upper()
                is_tywell = any(
                    keyword in product_name
                    or keyword in device_name_attr
                    or keyword in device_type_attr
                    for keyword in tywell_keywords
                )
                if not is_tywell:
                    continue

                if zone:
                    device_zone = self._get_zone_from_device(device)
                    if device_zone != zone:
                        LOGGER.debug(
                            "Tywell device %s zone (%s) doesn't match requested zone (%s)",
                            device_id,
                            device_zone,
                            zone,
                        )
                        continue

                self._cached_tywell_device_id = device_id
                LOGGER.debug(
                    "Found Tywell Control device %s for scene %s",
                    device_id,
                    self._device.device_id,
                )
                return device_id

            # TWC_UP/DOWN/STOP scenes generally target shutter groups, not the
            # controller endpoint itself. In that case grpAct/epAct cannot lead
            # us back to the physical Tywell controller. Depending on its area
            # association, the same wall controller may be advertised as a
            # passive endpoint or as an unlinked boiler endpoint.
            physical_controllers = [
                (device_id, device)
                for device_id, device in hub_instance.devices.items()
                if getattr(device, "is_physical_tywell_control", False)
                and not getattr(device, "is_derived_area_climate", False)
            ]

            if zone:
                zone_controllers = [
                    (device_id, device)
                    for device_id, device in physical_controllers
                    if self._get_zone_from_device(device) == zone
                ]
                if len(zone_controllers) == 1:
                    physical_controllers = zone_controllers

            if len(physical_controllers) == 1:
                device_id = physical_controllers[0][0]
                self._cached_tywell_device_id = device_id
                LOGGER.debug(
                    "Using physical Tywell controller %s for scene %s",
                    device_id,
                    self._device.device_id,
                )
                return device_id

            # A TWC scenario references the shutters it controls, but not the
            # Tywell Control which owns that shutter set.  With two controllers
            # the old "one controller" fallback therefore collapsed unrelated
            # floor controls into a single virtual device.  When the controller
            # and shutter names explicitly identify a floor, use that
            # installation-level information.  This is deliberately
            # conservative: an unlabelled installation remains separate rather
            # than attaching shutters to the wrong controller.
            controller_id = self._find_tywell_controller_by_floor(
                physical_controllers, affected_device_ids
            )
            if controller_id is not None:
                self._cached_tywell_device_id = controller_id
                LOGGER.debug(
                    "Matched TWC scene %s to Tywell controller %s from its shutter targets",
                    self._device.device_id,
                    controller_id,
                )
                return controller_id

            LOGGER.debug(
                "No unambiguous physical Tywell controller found for scene %s",
                self._device.device_id,
            )
            return None
        except Exception as e:
            LOGGER.warning(
                "Error while searching for Tywell Control device for scene %s: %s",
                self._device.device_id,
                e,
                exc_info=True,
            )
            return None

    @staticmethod
    def _normalise_floor_text(value: object) -> str:
        """Return a case- and accent-insensitive label for floor matching."""
        normalised = unicodedata.normalize("NFKD", str(value or ""))
        return "".join(
            character
            for character in normalised
            if not unicodedata.combining(character)
        ).lower()

    def _find_tywell_controller_by_floor(
        self,
        physical_controllers: list[tuple[str, TydomDevice]],
        affected_device_ids: set[str],
    ) -> str | None:
        """Match clearly named shutter targets to a clearly named controller.

        The TYDOM scenario API only exposes ``epAct`` shutter targets.  It does
        not include the originating Tywell Control or area identifier.  This
        fallback makes use of unambiguous user-facing floor labels while never
        guessing for generic controller or shutter names.
        """
        hub_instance = self._get_hub()
        if hub_instance is None:
            return None

        target_text = " ".join(
            self._normalise_floor_text(
                getattr(hub_instance.devices.get(device_id), "device_name", "")
            )
            for device_id in affected_device_ids
        )
        if not target_text:
            return None

        floor_markers = {
            "ground": ("rdc", "rez de chaussee", "ground", "downstairs"),
            "upper": ("etg", "etage", "upstairs", "upper", "first floor"),
        }
        shutter_markers = {
            "ground": (
                "salon",
                "sejour",
                "living",
                "cuisine",
                "kitchen",
                "salle a manger",
                "dining",
            ),
            "upper": (
                "chambre",
                "bedroom",
                "sdb",
                "salle de bain",
                "bathroom",
                "bureau",
                "office",
                "salle de jeux",
                "playroom",
            ),
        }

        target_scores = {
            floor: sum(marker in target_text for marker in markers)
            for floor, markers in shutter_markers.items()
        }
        matches: list[tuple[int, str]] = []
        for device_id, controller in physical_controllers:
            controller_text = self._normalise_floor_text(
                getattr(controller, "device_name", "")
            )
            floors = [
                floor
                for floor, markers in floor_markers.items()
                if any(marker in controller_text for marker in markers)
            ]
            if len(floors) != 1:
                continue
            score = target_scores[floors[0]]
            if score:
                matches.append((score, device_id))

        if not matches:
            return None
        matches.sort(reverse=True)
        if len(matches) > 1 and matches[0][0] == matches[1][0]:
            return None
        return matches[0][1]

    def _get_zone_from_device(self, device: TydomDevice) -> str | None:
        """Extract zone from device name.

        Args:
            device: The Tydom device to analyze.

        Returns:
            Zone key ("day" or "night") or None.

        """
        device_name_attr = getattr(device, "device_name", "").upper()
        day_patterns = ["JOUR", "DAY", " J ", "_J_", "-J-"]
        night_patterns = ["NUIT", "NIGHT", " N ", "_N_", "-N-"]

        if any(pattern in device_name_attr for pattern in day_patterns):
            return "day"
        elif any(pattern in device_name_attr for pattern in night_patterns):
            return "night"

        return None

    @property
    def icon(self) -> str:
        """Return the icon for the scene based on picto."""
        picto = getattr(self._device, "picto", None)
        if not picto:
            return "mdi:palette"

        # Si le picto est déjà au format mdi:*, l'utiliser directement
        if isinstance(picto, str) and picto.startswith("mdi:"):
            return picto

        # Convertir en minuscules pour la recherche
        picto_lower = picto.lower().strip()

        # Chercher dans le mapping
        if picto_lower in self.PICTO_ICON_MAPPING:
            return self.PICTO_ICON_MAPPING[picto_lower]

        # Fallback vers l'icône par défaut
        return "mdi:palette"

    def _format_affected_items(
        self, items: list[dict] | None, item_type: str = "group"
    ) -> str:
        """Format grpAct or epAct into a readable string."""
        if not items or not isinstance(items, list):
            return ""

        formatted_items = []
        for item in items:
            if not isinstance(item, dict):
                continue

            item_id = None
            if item_type == "group":
                item_id = item.get("id")
            elif item_type == "endpoint":
                # Pour epAct, on peut avoir devId ou epId
                item_id = item.get("epId") or item.get("devId")

            if item_id is not None:
                # Essayer de résoudre le nom depuis device_name
                # Pour les groupes, l'ID peut être directement dans device_name
                # Pour les endpoints, c'est généralement "epId_deviceId"
                name = None
                if str(item_id) in device_name:
                    name = device_name[str(item_id)]
                else:
                    # Pour les endpoints, essayer avec le format "epId_deviceId"
                    if item_type == "endpoint":
                        dev_id = item.get("devId")
                        if dev_id:
                            unique_id = f"{item_id}_{dev_id}"
                            if unique_id in device_name:
                                name = device_name[unique_id]
                            # Si pas trouvé, essayer juste avec epId
                            elif str(item_id) in device_name:
                                name = device_name[str(item_id)]

                if name:
                    # Ajouter les informations d'état si disponibles
                    state_info = item.get("state", [])
                    if state_info and isinstance(state_info, list):
                        state_parts = []
                        for state_item in state_info:
                            if isinstance(state_item, dict):
                                state_name = state_item.get("name", "")
                                state_value = state_item.get("value", "")
                                if state_name and state_value:
                                    state_parts.append(f"{state_name}={state_value}")
                        if state_parts:
                            formatted_items.append(f"{name} ({', '.join(state_parts)})")
                        else:
                            formatted_items.append(name)
                    else:
                        formatted_items.append(name)
                else:
                    # Fallback : utiliser l'ID avec les infos d'état
                    state_info = item.get("state", [])
                    if state_info and isinstance(state_info, list):
                        state_parts = []
                        for state_item in state_info:
                            if isinstance(state_item, dict):
                                state_name = state_item.get("name", "")
                                state_value = state_item.get("value", "")
                                if state_name and state_value:
                                    state_parts.append(f"{state_name}={state_value}")
                        if state_parts:
                            formatted_items.append(
                                f"{item_type.capitalize()} {item_id} ({', '.join(state_parts)})"
                            )
                        else:
                            formatted_items.append(
                                f"{item_type.capitalize()} {item_id}"
                            )
                    else:
                        formatted_items.append(f"{item_type.capitalize()} {item_id}")

        return ", ".join(formatted_items) if formatted_items else ""

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes for the scene."""
        attrs: dict[str, Any] = {}

        # Scenario ID
        scenario_id = getattr(self._device, "scene_id", None) or getattr(
            self._device, "_id", None
        )
        if scenario_id is not None:
            attrs["scenario_id"] = str(scenario_id)

        # Scenario type
        scenario_type = getattr(self._device, "type", None)
        if scenario_type:
            attrs["scenario_type"] = scenario_type

        # Picto
        picto = getattr(self._device, "picto", None)
        if picto:
            attrs["picto"] = picto

        # Rule ID
        rule_id = getattr(self._device, "rule_id", None)
        if rule_id:
            attrs["rule_id"] = str(rule_id)

        # Affected groups (grpAct)
        grp_act = getattr(self._device, "grpAct", None)
        if grp_act:
            affected_groups = self._format_affected_items(grp_act, "group")
            if affected_groups:
                attrs["affected_groups"] = affected_groups

        # Affected endpoints (epAct)
        ep_act = getattr(self._device, "epAct", None)
        if ep_act:
            affected_endpoints = self._format_affected_items(ep_act, "endpoint")
            if affected_endpoints:
                attrs["affected_endpoints"] = affected_endpoints

        # Add affected device IDs for reference
        affected_device_ids = self._get_affected_device_ids()
        if affected_device_ids:
            attrs["affected_device_ids"] = list(affected_device_ids)

            # Also add device names if available
            hub_instance = self._get_hub()
            if hub_instance and hasattr(hub_instance, "devices"):
                affected_device_names = []
                for device_id in affected_device_ids:
                    if device_id in hub_instance.devices:
                        device = hub_instance.devices[device_id]
                        device_name_attr = getattr(device, "device_name", None)
                        if device_name_attr:
                            affected_device_names.append(device_name_attr)
                        elif hasattr(device, "productName"):
                            product_name = getattr(device, "productName", None)
                            if product_name:
                                affected_device_names.append(str(product_name))
                if affected_device_names:
                    attrs["affected_device_names"] = affected_device_names

        # Add detailed actions for each affected device
        detailed_actions = []
        grp_act = getattr(self._device, "grpAct", None)
        ep_act = getattr(self._device, "epAct", None)

        hub_instance = self._get_hub()

        # Process grpAct
        if grp_act and isinstance(grp_act, list):
            for grp_action in grp_act:
                if isinstance(grp_action, dict):
                    grp_id = grp_action.get("id")
                    state_info = grp_action.get("state", [])

                    if grp_id:
                        grp_id_str = str(grp_id)
                        # Resolve group to devices
                        from .tydom.MessageHandler import groups_data

                        if grp_id_str in groups_data:
                            group_info = groups_data[grp_id_str]
                            group_name = group_info.get("name", f"Group {grp_id_str}")
                            device_ids = group_info.get("devices", [])

                            for device_id in device_ids:
                                device_name = None
                                if hub_instance and hasattr(hub_instance, "devices"):
                                    if device_id in hub_instance.devices:
                                        device = hub_instance.devices[device_id]
                                        device_name = getattr(
                                            device, "device_name", None
                                        )

                                action_detail = {
                                    "device_id": device_id,
                                    "device_name": device_name or f"Device {device_id}",
                                    "group_id": grp_id_str,
                                    "group_name": group_name,
                                    "actions": [],
                                }

                                # Add state actions
                                if state_info and isinstance(state_info, list):
                                    for state_item in state_info:
                                        if isinstance(state_item, dict):
                                            action_detail["actions"].append(
                                                {
                                                    "name": state_item.get("name", ""),
                                                    "value": state_item.get(
                                                        "value", ""
                                                    ),
                                                }
                                            )

                                if action_detail["actions"]:
                                    detailed_actions.append(action_detail)

        # Process epAct
        if ep_act and isinstance(ep_act, list):
            for ep_action in ep_act:
                if isinstance(ep_action, dict):
                    ep_id = ep_action.get("id")
                    state_info = ep_action.get("state", [])

                    if ep_id:
                        ep_id_str = str(ep_id)
                        device_name = None
                        if hub_instance and hasattr(hub_instance, "devices"):
                            # Try to find device by various ID formats
                            for _id, device in hub_instance.devices.items():
                                if (
                                    _id == ep_id_str
                                    or str(getattr(device, "device_id", ""))
                                    == ep_id_str
                                    or str(getattr(device, "_id", "")) == ep_id_str
                                ):
                                    device_name = getattr(device, "device_name", None)
                                    break

                        action_detail = {
                            "device_id": ep_id_str,
                            "device_name": device_name or f"Device {ep_id_str}",
                            "actions": [],
                        }

                        # Add state actions
                        if state_info and isinstance(state_info, list):
                            for state_item in state_info:
                                if isinstance(state_item, dict):
                                    action_detail["actions"].append(
                                        {
                                            "name": state_item.get("name", ""),
                                            "value": state_item.get("value", ""),
                                        }
                                    )

                        if action_detail["actions"]:
                            detailed_actions.append(action_detail)

        if detailed_actions:
            attrs["detailed_actions"] = detailed_actions

        # Add related entity IDs and states for scene configuration
        # This allows Home Assistant to know which entities are controlled by this scene
        if hasattr(self, "_related_entity_ids") and self._related_entity_ids:
            attrs["entity_id"] = self._related_entity_ids
            attrs["entities"] = self._related_entity_ids

        # Add entity states if available (for scene editor)
        if hasattr(self, "_scene_entities") and self._scene_entities:
            attrs["scene_entities"] = self._scene_entities

        return attrs

    @property
    def is_editable(self) -> bool:
        """Return True if the scene is editable in Home Assistant."""
        return True

    @property
    def device_info(self) -> DeviceInfo | None:
        """Return information to link this entity with the correct device.

        Scenes are grouped into devices:
        - TWC scenes use their physical Tywell controller when it is unambiguous
        - Otherwise TWC scenes use virtual zone (Day/Night) devices
        - Other scenes are grouped into a virtual "Scènes Tydom" device
        """
        # Get gateway identifiers for the parent device link.
        gateway_device_id = self._get_tydom_gateway_device_id()
        gateway_registry_device_id = _get_tydom_gateway_registry_device_id(
            self.hass, self._device
        )

        # Ensure gateway_device_id is available - if not, we can't create proper device_info
        if not gateway_device_id:
            LOGGER.warning(
                "Cannot create device_info for scene %s: gateway device ID not found",
                self._device.device_name,
            )
            # Fallback: return None to let Home Assistant handle it (should not happen in normal operation)
            return None

        # Check if this is a TWC scene
        scene_name = self._device.device_name
        is_twc = self._is_twc_scene()

        if is_twc:
            # Get zone (day/night)
            zone_key = self._get_zone_from_scene()

            # For TWC scenes, always create a virtual device, even if zone is not determined
            # If zone is not found, use a generic TWC device identifier
            # IMPORTANT: All TWC scenes must use the same device_identifier to be grouped
            if zone_key:
                # Create virtual device identifier for this zone
                device_identifier = f"tywell_control_{zone_key}"

                # Get translated device name with zone
                device_name = self._get_translated_device_name(
                    "tywell_control", zone_key
                )

                # Try to find the physical Tywell Control device for this zone
                tywell_device_id = self._find_tywell_device(zone_key)
            else:
                # TWC scene but zone not determined - create generic TWC device
                # All TWC scenes without zone will use this same identifier
                device_identifier = "tywell_control"
                device_name = self._get_translated_device_name("tywell_control", None)
                # Try to find any Tywell Control device
                tywell_device_id = self._find_tywell_device(None)

            # Prefer the physical controller's identifier so its TWC controls,
            # room sensors and thermostat appear on the same HA device.
            if tywell_device_id:
                hub_instance = self._get_hub()
                if hub_instance and hasattr(hub_instance, "devices"):
                    tywell_device = hub_instance.devices.get(tywell_device_id)
                    if tywell_device is not None:
                        registry_device_id = str(tywell_device_id)
                        device_info: DeviceInfo = {
                            "identifiers": {(DOMAIN, registry_device_id)},
                            "name": str(tywell_device.device_name),
                            "manufacturer": "Delta Dore",
                        }
                        if gateway_registry_device_id:
                            device_info["via_device_id"] = gateway_registry_device_id
                        product_name = getattr(tywell_device, "productName", None)
                        if product_name:
                            device_info["model"] = str(product_name)
                        LOGGER.debug(
                            "Attached TWC scene %s to physical controller %s",
                            scene_name,
                            tywell_device_id,
                        )
                        return device_info

            # Create DeviceInfo for virtual device grouping TWC scenes
            # IMPORTANT: All TWC scenes must use the same device_identifier to be grouped
            device_info: DeviceInfo = {
                "identifiers": {(DOMAIN, device_identifier)},
                "name": device_name,
                "manufacturer": "Delta Dore",
                "model": "Tywell Control",
            }

            if gateway_registry_device_id:
                device_info["via_device_id"] = gateway_registry_device_id

            LOGGER.debug(
                "TWC scene device_info: scene=%s, is_twc=%s, zone=%s, device_identifier=%s",
                scene_name,
                is_twc,
                zone_key,
                device_identifier,
            )

            return device_info
        else:
            # Non-TWC scene - group in "Scènes Tydom" virtual device
            device_name = self._get_translated_device_name("tydom_scenes")
            info: DeviceInfo = {
                "identifiers": {(DOMAIN, "tydom_scenes")},
                "name": device_name,
                "manufacturer": "Delta Dore",
                "model": "Tydom Scenes",
            }
            if gateway_registry_device_id:
                info["via_device_id"] = gateway_registry_device_id
            return info

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        # Call parent method
        await super().async_added_to_hass()

        # Update name with translated zone if it's a TWC scene
        if self._is_twc_scene():
            zone_key = self._get_zone_from_scene()
            if zone_key:
                # Check if zone is already in the name (French or English)
                base_name_upper = (self._base_name or "").upper()
                zone_already_present = (
                    "JOUR" in base_name_upper
                    or "NUIT" in base_name_upper
                    or "DAY" in base_name_upper
                    or "NIGHT" in base_name_upper
                    or " J " in base_name_upper
                    or " N " in base_name_upper
                )
                if not zone_already_present:
                    zone_name = self._get_translated_zone_name(zone_key)
                    if zone_name:
                        self._attr_name = f"{self._base_name} - {zone_name}"

        # Create relations between this scene and the devices it affects
        await self._create_scene_device_relations()

    def _invalidate_caches(self) -> None:
        """Invalidate cached data when device is updated."""
        self._cached_affected_device_ids = None
        self._cached_tywell_device_id = None
        self._cached_zone = None
        LOGGER.debug("Invalidated caches for scene %s", self._device.device_id)

    async def async_device_update(self, device: TydomScene) -> None:
        """Handle device update for scene.

        This method is called when the scene device is updated.
        It invalidates caches and recreates relations if grpAct/epAct changed.
        """
        old_grp_act = getattr(self._device, "grpAct", None)
        old_ep_act = getattr(self._device, "epAct", None)
        old_name = getattr(self._device, "device_name", None)

        # Invalidate caches
        self._invalidate_caches()

        # Check if grpAct or epAct changed
        new_grp_act = getattr(device, "grpAct", None)
        new_ep_act = getattr(device, "epAct", None)
        new_name = getattr(device, "device_name", None)

        grp_act_changed = old_grp_act != new_grp_act
        ep_act_changed = old_ep_act != new_ep_act
        name_changed = old_name != new_name

        if grp_act_changed or ep_act_changed:
            LOGGER.debug(
                "Scene %s grpAct/epAct changed, recreating relations",
                self._device.device_id,
            )
            # Recreate relations with affected devices
            await self._create_scene_device_relations()

        if name_changed:
            LOGGER.debug(
                "Scene %s name changed from '%s' to '%s'",
                self._device.device_id,
                old_name,
                new_name,
            )
            # Update base name and recalculate zone
            self._base_name = new_name
            if self._is_twc_scene():
                zone_key = self._get_zone_from_scene()
                if zone_key:
                    zone_name = self._get_translated_zone_name(zone_key)
                    if zone_name:
                        self._attr_name = f"{self._base_name} - {zone_name}"
                    else:
                        self._attr_name = self._base_name
                else:
                    self._attr_name = self._base_name
            else:
                self._attr_name = self._base_name

    async def _create_scene_device_relations(self) -> None:
        """Create relations between this scene and the devices it affects.

        This allows Home Assistant to display scenes on the devices they control.
        Stores entity IDs for scene configuration.
        """
        try:
            from homeassistant.helpers import device_registry as dr
            from homeassistant.helpers import entity_registry as er

            # Get device and entity registries
            device_registry = dr.async_get(self.hass)
            entity_registry = er.async_get(self.hass)

            # Get affected device IDs
            affected_device_ids = self._get_affected_device_ids()
            if not affected_device_ids:
                LOGGER.debug(
                    "Scene %s has no affected devices",
                    self._device.device_id,
                )
                return

            # Get the scene entity entry
            scene_entity_id = self.entity_id
            if not scene_entity_id:
                # Entity not yet registered, skip for now
                LOGGER.debug(
                    "Scene entity %s not yet registered, relations will be created later",
                    self._device.device_id,
                )
                return

            scene_entity_entry = entity_registry.async_get(scene_entity_id)
            if not scene_entity_entry:
                LOGGER.debug(
                    "Scene entity entry not found for %s",
                    scene_entity_id,
                )
                return

            # Find entities for each affected device
            related_entities = []
            found_devices = []
            hub = self._get_hub()
            entry = getattr(hub, "_entry", None)
            if entry is None:
                LOGGER.debug(
                    "Cannot resolve scene-device relations for %s without its config entry",
                    self._device.device_id,
                )
                return

            for affected_device_id in affected_device_ids:
                # Device identifiers are scoped to one TYDOM config entry.
                device_entry = device_registry.async_get_device_by_identifier(
                    (DOMAIN, affected_device_id), entry.entry_id
                )

                if not device_entry:
                    continue

                found_devices.append(affected_device_id)

                # Find all entities associated with this device
                device_entities = er.async_entries_for_device(
                    entity_registry, device_entry.id
                )

                for entity_entry in device_entities:
                    # Skip the scene entity itself
                    if entity_entry.entity_id == scene_entity_id:
                        continue

                    related_entities.append(entity_entry.entity_id)

                    LOGGER.debug(
                        "Scene %s controls entity %s (device %s)",
                        self._device.device_id,
                        entity_entry.entity_id,
                        affected_device_id,
                    )

            # Store related entities for scene configuration
            if related_entities:
                # Store in a cache that can be accessed by extra_state_attributes
                if not hasattr(self, "_related_entity_ids"):
                    self._related_entity_ids = []
                self._related_entity_ids = related_entities

                # Initialize _scene_entities with empty states for each entity
                # This allows the scene editor to recognize and modify the scene
                if not hasattr(self, "_scene_entities"):
                    self._scene_entities = {}

                # Add entities to _scene_entities if not already present
                for entity_id in related_entities:
                    if entity_id not in self._scene_entities:
                        # Initialize with empty state (will be filled when scene is edited)
                        self._scene_entities[entity_id] = {}

                LOGGER.info(
                    "Scene %s (%s) is linked to %d device(s) with %d related entity/ies: %s",
                    self._device.device_id,
                    self._base_name,
                    len(found_devices),
                    len(related_entities),
                    found_devices,
                )
            else:
                LOGGER.debug(
                    "Scene %s references %d device(s) but none found in registry yet",
                    self._device.device_id,
                    len(affected_device_ids),
                )
        except Exception as e:
            LOGGER.warning(
                "Error creating scene-device relations for scene %s: %s",
                self._device.device_id,
                e,
                exc_info=True,
            )

    async def async_activate(self, **kwargs: Any) -> None:
        """Activate the scene.

        Raises:
            HomeAssistantError: If activation fails.

        """
        try:
            await self._device.activate()
        except Exception as e:
            from homeassistant.exceptions import HomeAssistantError

            scene_name = getattr(self._device, "device_name", "Unknown")
            raise HomeAssistantError(
                f"Failed to activate scene '{scene_name}': {str(e)}"
            ) from e

    async def async_create(self, **kwargs: Any) -> None:
        """Create or update the scene with new entities.

        This method allows Home Assistant to create/modify scenes via scene.create service.
        Note: This modifies the Home Assistant representation of the scene, not the Tydom scene itself.
        The Tydom scene will still activate its predefined scenario when activated.
        """
        from homeassistant.exceptions import HomeAssistantError

        # Get entities from kwargs
        entities = kwargs.get("entities")
        if not entities:
            raise HomeAssistantError("No entities provided for scene creation")

        # Store the entities for this scene
        # This allows Home Assistant to know which entities are controlled by this scene
        if not hasattr(self, "_related_entity_ids"):
            self._related_entity_ids = []

        # Extract entity IDs from the entities dict
        entity_ids = []
        if isinstance(entities, dict):
            entity_ids = list(entities.keys())
        elif isinstance(entities, list):
            entity_ids = entities

        self._related_entity_ids = entity_ids

        # Store the full entities dict for scene.apply
        self._scene_entities = entities if isinstance(entities, dict) else {}

        LOGGER.info(
            "Scene %s (%s) created/updated with %d entities: %s",
            self._device.device_id,
            self._base_name,
            len(entity_ids),
            entity_ids,
        )

        # Update extra state attributes to reflect the new entities
        self.async_write_ha_state()

    async def async_update(self, **kwargs: Any) -> None:
        """Update the scene with new entities.

        This method allows Home Assistant to modify scenes via scene.apply service.
        """
        await self.async_create(**kwargs)


class HATwcShutterCover(CoverEntity, HAEntity):
    """Represent the three Tywell shutter scenarios as one cover."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = CoverDeviceClass.SHUTTER
    _attr_icon = "mdi:window-shutter"

    def __init__(
        self,
        grouping_key: str,
        scenes: dict[str, HAScene],
        representative_scene: HAScene,
        hass,
        zone_key: str | None = None,
    ) -> None:
        """Initialise a command cover backed by TWC scenarios."""
        self.hass = hass
        self._grouping_key = grouping_key
        self._scenes = scenes
        self._representative_scene = representative_scene
        self._device = representative_scene._device
        self._zone_key = zone_key
        stable_key = grouping_key.replace(":", "_")
        self._attr_unique_id = f"{stable_key}_twc_shutter_cover"
        self._attr_translation_key = (
            f"tywell_shutters_{zone_key}" if zone_key else "tywell_shutters"
        )
        self._subscribed_devices: set[TydomDevice] = set()
        self._pending_action: str | None = None

    def refresh_scenes(self, representative_scene: HAScene | None = None) -> None:
        """Refresh scenario and target references after discovery changes."""
        if representative_scene is not None:
            self._representative_scene = representative_scene
            self._device = representative_scene._device
        self._refresh_target_subscriptions()
        if getattr(self, "entity_id", None):
            self.async_write_ha_state()

    @property
    def supported_features(self) -> CoverEntityFeature:
        """Expose only commands for which TYDOM supplied a scenario."""
        features = CoverEntityFeature(0)
        if "open" in self._scenes:
            features |= CoverEntityFeature.OPEN
        if "close" in self._scenes:
            features |= CoverEntityFeature.CLOSE
        if "stop" in self._scenes:
            features |= CoverEntityFeature.STOP
        return features

    @property
    def available(self) -> bool:
        """Require the two directional scenarios and an online hub."""
        hub = self._get_hub()
        return (
            "open" in self._scenes
            and "close" in self._scenes
            and hub is not None
            and getattr(hub, "online", True)
        )

    @property
    def device_info(self) -> DeviceInfo | None:
        """Attach the cover to its resolved physical Tywell controller."""
        scene = self._representative_scene
        find_controller = getattr(scene, "_find_tywell_device", None)
        if callable(find_controller):
            zone = self._zone_key
            if zone is None:
                get_zone = getattr(scene, "_get_zone_from_scene", None)
                if callable(get_zone):
                    zone = get_zone()
            controller_id = find_controller(zone)
            if controller_id is not None:
                hub = self._get_hub()
                ha_devices = getattr(hub, "ha_devices", {})
                controller_entity = ha_devices.get(controller_id)
                if controller_entity is None:
                    controller_entity = next(
                        (
                            entity
                            for entity in ha_devices.values()
                            if getattr(
                                getattr(entity, "_device", None),
                                "source_device_id",
                                None,
                            )
                            == controller_id
                        ),
                        None,
                    )
                if controller_entity is not None:
                    controller_info = getattr(controller_entity, "device_info", None)
                    if controller_info is not None:
                        return controller_info
        return scene.device_info

    def _target_device_ids(self) -> set[str]:
        """Return targets shared by the Open and Close scenarios."""
        action_targets = [
            scene._get_affected_device_ids()
            for action in ("open", "close")
            if (scene := self._scenes.get(action)) is not None
        ]
        if not action_targets:
            return set()
        first_targets = action_targets[0]
        if any(targets != first_targets for targets in action_targets[1:]):
            return set()
        return set(first_targets)

    def _target_cover_entities(self) -> list[CoverEntity]:
        """Resolve scenario targets to existing Home Assistant covers."""
        hub = self._get_hub()
        if hub is None:
            return []
        entities = []
        for device_id in self._target_device_ids():
            entity = getattr(hub, "ha_devices", {}).get(device_id)
            if isinstance(entity, CoverEntity):
                entities.append(entity)
        return entities

    def _target_positions(self) -> list[int] | None:
        """Return every target position when complete feedback is available."""
        target_ids = self._target_device_ids()
        entities = self._target_cover_entities()
        if not target_ids or len(entities) != len(target_ids):
            return None
        positions = []
        for entity in entities:
            position = getattr(entity, "current_cover_position", None)
            if position is None:
                return None
            try:
                positions.append(max(0, min(100, int(float(position)))))
            except (TypeError, ValueError):
                return None
        return positions

    def _terminal_state(self) -> str | None:
        """Return a definitive endpoint reached by every target."""
        positions = self._target_positions()
        if positions:
            if all(position == 0 for position in positions):
                return "closed"
            if all(position == 100 for position in positions):
                return "open"
            return None

        entities = self._target_cover_entities()
        if entities and all(entity.is_closed is True for entity in entities):
            return "closed"
        return None

    @property
    def current_cover_position(self) -> int | None:
        """Return the mean target position when every target reports one."""
        if self._pending_action is not None:
            return None
        positions = self._target_positions()
        if not positions:
            return None
        return round(sum(positions) / len(positions))

    @property
    def is_closed(self) -> bool | None:
        """Aggregate closed state only when every target reports feedback."""
        if self._pending_action in {"open", "close"}:
            return False
        if self._pending_action == "stop":
            return None

        terminal_state = self._terminal_state()
        if terminal_state is not None:
            return terminal_state == "closed"

        target_ids = self._target_device_ids()
        entities = self._target_cover_entities()
        if not target_ids or len(entities) != len(target_ids):
            return None
        states = [entity.is_closed for entity in entities]
        if any(state is None for state in states):
            return None
        return all(states)

    @property
    def assumed_state(self) -> bool:
        """Keep both directions available until every target reaches an end."""
        return self._pending_action is not None or self._terminal_state() is None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose scenario and target identifiers for diagnostics."""
        return {
            "scenario_ids": {
                action: getattr(scene._device, "scene_id", scene._device._id)
                for action, scene in sorted(self._scenes.items())
            },
            "target_device_ids": sorted(self._target_device_ids()),
        }

    async def async_added_to_hass(self) -> None:
        """Subscribe to position updates from every resolved target."""
        await super().async_added_to_hass()
        self._refresh_target_subscriptions()

    async def async_will_remove_from_hass(self) -> None:
        """Remove target callbacks."""
        for device in self._subscribed_devices:
            device.remove_callback(self._handle_target_update)
        self._subscribed_devices.clear()
        await super().async_will_remove_from_hass()

    def _refresh_target_subscriptions(self) -> None:
        """Synchronise callbacks with the scenarios' current targets."""
        hub = self._get_hub()
        if hub is None:
            return
        wanted = {
            device
            for device_id in self._target_device_ids()
            if (device := getattr(hub, "devices", {}).get(device_id)) is not None
        }
        for device in self._subscribed_devices - wanted:
            device.remove_callback(self._handle_target_update)
        for device in wanted - self._subscribed_devices:
            device.register_callback(self._handle_target_update)
        self._subscribed_devices = wanted

    def _handle_target_update(self) -> None:
        """Publish aggregate state when a target cover changes."""
        self._pending_action = None
        self.async_write_ha_state()

    async def _activate(self, action: str) -> None:
        """Activate the Delta Dore scenario for one cover action."""
        scene = self._scenes.get(action)
        if scene is None:
            raise HomeAssistantError(f"Tywell {action} scenario is unavailable")
        self._pending_action = action
        if getattr(self, "entity_id", None):
            self.async_write_ha_state()
        try:
            await scene._device.activate()
        except Exception:
            self._pending_action = None
            if getattr(self, "entity_id", None):
                self.async_write_ha_state()
            raise

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Replay TWC_UP using the Tydom-configured shutter targets."""
        await self._activate("open")

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Replay TWC_DOWN using the Tydom-configured shutter targets."""
        await self._activate("close")

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Replay TWC_STOP using the Tydom-configured shutter targets."""
        await self._activate("stop")


class HAMoment(SwitchEntity, HAEntity):
    """Representation of a Tydom Moment/Program."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, device: TydomMoment, hass) -> None:
        """Initialize HAMoment."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_moment"
        self._attr_name = None  # primary entity inherits device name

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the gateway device."""
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": "Delta Dore",
            "model": "Tydom Moment",
        }
        if gateway_registry_device_id := _get_tydom_gateway_registry_device_id(
            self.hass, self._device
        ):
            info["via_device_id"] = gateway_registry_device_id
        return info

    @property
    def is_on(self) -> bool:
        """Return True if moment is active (not suspended)."""
        return not self._device.is_suspended

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Resume the moment (turn off suspension)."""
        await self._device.suspend_moment(suspend=False, suspend_to=0)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Suspend the moment indefinitely."""
        await self._device.suspend_moment(suspend=True, suspend_to=-1)
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes for the moment."""
        attrs: dict[str, Any] = {
            "moment_id": self._device.moment_id,
            "suspended": self._device.is_suspended,
            "suspend_to": self._device.suspend_to,
        }

        # Add all moment data
        if self._device.moment_data:
            for key, value in self._device.moment_data.items():
                if key not in ["id", "name"]:
                    attrs[key] = value

        return attrs


class HASwitch(SwitchEntity, HAEntity):
    """Representation of a Tydom Switch."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_icon = "mdi:toggle-switch"

    sensor_classes = {
        "energyInstantTotElecP": SensorDeviceClass.POWER,
        "energyTotIndexWatt": SensorDeviceClass.ENERGY,
    }
    state_classes = {
        "energyInstantTotElecP": SensorStateClass.MEASUREMENT,
        "energyTotIndexWatt": SensorStateClass.TOTAL_INCREASING,
    }
    units = {
        "energyInstantTotElecP": UnitOfPower.WATT,
        "energyTotIndexWatt": UnitOfEnergy.WATT_HOUR,
    }

    def __init__(self, device: TydomDevice, hass) -> None:
        """Initialize HASwitch."""
        self.hass = hass
        self._device = device
        self._registered_sensors = []
        self._device._ha_device = self
        self._attr_unique_id = f"{self._device.device_id}_switch"
        self._attr_name = None  # primary entity inherits device name

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    @property
    def is_on(self) -> bool:
        """Return true if switch is on."""
        # Check for common on/off attributes
        if hasattr(self._device, "level"):
            level = getattr(self._device, "level", None)
            return bool(level != 0 if level is not None else False)
        if hasattr(self._device, "on"):
            return bool(getattr(self._device, "on", False))
        if hasattr(self._device, "state"):
            state = getattr(self._device, "state", None)
            return state == "ON" if state is not None else False
        return False

    @property
    def icon(self) -> str:
        """Return the icon for the switch based on state."""
        if self.is_on:
            return "mdi:toggle-switch"
        else:
            return "mdi:toggle-switch-off"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        attrs: dict[str, Any] = {}
        return attrs

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        if hasattr(self._device, "turn_on"):
            await self._device.turn_on()
        elif hasattr(self._device, "set_level"):
            await self._device.set_level(100)
        else:
            # Generic approach: try to set level to 100 or on to true
            if hasattr(self._device, "level"):
                await self._device._tydom_client.put_devices_data(
                    self._device._id, self._device._endpoint, "level", "100"
                )
            elif hasattr(self._device, "on"):
                await self._device._tydom_client.put_devices_data(
                    self._device._id, self._device._endpoint, "on", "true"
                )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        if hasattr(self._device, "turn_off"):
            await self._device.turn_off()
        elif hasattr(self._device, "set_level"):
            await self._device.set_level(0)
        else:
            # Generic approach: try to set level to 0 or on to false
            if hasattr(self._device, "level"):
                await self._device._tydom_client.put_devices_data(
                    self._device._id, self._device._endpoint, "level", "0"
                )
            elif hasattr(self._device, "on"):
                await self._device._tydom_client.put_devices_data(
                    self._device._id, self._device._endpoint, "on", "false"
                )


class HAGroupEntity(HAEntity):
    """Shared behaviour for native Home Assistant group entities."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, device: TydomGroup, hass) -> None:
        """Initialise common group entity state."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._member_callbacks: dict[int, TydomDevice] = {}
        self._attr_name = None

    async def async_added_to_hass(self) -> None:
        """Subscribe to state updates from every current group member."""
        await super().async_added_to_hass()
        self._register_member_callbacks()

    async def async_will_remove_from_hass(self) -> None:
        """Remove callbacks registered on member devices."""
        self._remove_member_callbacks()
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    def _remove_member_callbacks(self) -> None:
        """Remove every member callback registered by this entity."""
        for member in self._member_callbacks.values():
            member.remove_callback(self._handle_member_update)
        self._member_callbacks.clear()

    def _handle_member_update(self) -> None:
        """Refresh the native group after a member update."""
        if self._state_updates_ready():
            self.async_write_ha_state()

    def _state_updates_ready(self) -> bool:
        """Return whether Home Assistant has fully registered this entity."""
        return self.hass is not None and getattr(self, "entity_id", None) is not None

    def get_sensors(self) -> list:
        """Do not expose internal group membership as sensors."""
        return []

    def _member_devices(self) -> list[TydomDevice]:
        """Resolve and de-duplicate the protocol devices in this group."""
        hub = self._get_hub()
        if hub is None or not hasattr(hub, "devices"):
            return []

        members: list[TydomDevice] = []
        seen: set[int] = set()
        for member_id in self._device.device_ids:
            member = hub.devices.get(member_id)
            if member is None:
                member = next(
                    (
                        candidate
                        for stored_id, candidate in hub.devices.items()
                        if stored_id == member_id
                        or str(getattr(candidate, "device_id", "")) == member_id
                        or str(getattr(candidate, "_id", "")) == member_id
                    ),
                    None,
                )
            if member is None or isinstance(member, TydomGroup):
                continue
            member_identity = id(member)
            if member_identity in seen:
                continue
            seen.add(member_identity)
            members.append(member)
        return members

    def _register_member_callbacks(self) -> None:
        """Refresh aggregate state whenever any member publishes an update."""
        for member in self._member_devices():
            member_identity = id(member)
            if member_identity in self._member_callbacks:
                continue
            member.register_callback(self._handle_member_update)
            self._member_callbacks[member_identity] = member

    def refresh_members(self) -> None:
        """Attach members discovered after the group and refresh its HA state."""
        if not self._state_updates_ready():
            return
        self._register_member_callbacks()
        self._handle_member_update()

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the gateway device."""
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": "Delta Dore",
            "model": f"Tydom {self._device.group_usage.title()} Group",
        }
        if gateway_registry_device_id := _get_tydom_gateway_registry_device_id(
            self.hass, self._device
        ):
            info["via_device_id"] = gateway_registry_device_id
        return info

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes for the group."""
        members = self._member_devices()
        attrs: dict[str, Any] = {
            "group_id": self._device.group_id,
            "group_usage": getattr(self._device, "group_usage", None),
            "device_count": len(members),
        }

        if members:
            attrs["device_ids"] = [member.device_id for member in members]
            attrs["device_names"] = [member.device_name for member in members]
            attrs["device_types"] = [member.device_type for member in members]

        return attrs

    async def _control_group_devices(self, action: str, **kwargs: Any) -> bool:
        """Control all devices in the group with a specific action.

        Args:
            action: The action to perform (turn_on, turn_off, open, close, stop, set_position)
            **kwargs: Additional arguments for the action (e.g., position for set_position)

        """
        group_usage = getattr(self._device, "group_usage", None) or ""
        hub_instance = self._get_hub()

        if not hub_instance or not hasattr(hub_instance, "devices"):
            LOGGER.warning(
                "Cannot control group %s: hub not available", self._device.device_name
            )
            return False

        members = self._member_devices()
        LOGGER.info(
            "Group %s (%s) action %s - controlling %d device(s)",
            self._device.device_name,
            group_usage,
            action,
            len(members),
        )

        tasks = []
        for device in members:
            try:
                if group_usage in ("shutter", "awning"):
                    # Cover control
                    if action == "open":
                        movement = "down" if group_usage == "awning" else "up"
                        if hasattr(device, movement):
                            tasks.append(getattr(device, movement)())
                        elif hasattr(device, "open"):
                            tasks.append(device.open())
                        elif (
                            hasattr(device, "_tydom_client")
                            and hasattr(device, "_id")
                            and hasattr(device, "_endpoint")
                        ):
                            tasks.append(
                                device._tydom_client.put_devices_data(
                                    device._id,
                                    device._endpoint,
                                    "levelCmd",
                                    "DOWN" if group_usage == "awning" else "UP",
                                )
                            )
                    elif action == "close":
                        movement = "up" if group_usage == "awning" else "down"
                        if hasattr(device, movement):
                            tasks.append(getattr(device, movement)())
                        elif hasattr(device, "close"):
                            tasks.append(device.close())
                        elif (
                            hasattr(device, "_tydom_client")
                            and hasattr(device, "_id")
                            and hasattr(device, "_endpoint")
                        ):
                            tasks.append(
                                device._tydom_client.put_devices_data(
                                    device._id,
                                    device._endpoint,
                                    "levelCmd",
                                    "UP" if group_usage == "awning" else "DOWN",
                                )
                            )
                    elif action == "stop":
                        if hasattr(device, "stop"):
                            tasks.append(device.stop())
                        elif (
                            hasattr(device, "_tydom_client")
                            and hasattr(device, "_id")
                            and hasattr(device, "_endpoint")
                        ):
                            tasks.append(
                                device._tydom_client.put_devices_data(
                                    device._id, device._endpoint, "levelCmd", "STOP"
                                )
                            )
                    elif action == "set_position" and "position" in kwargs:
                        position = kwargs["position"]
                        if hasattr(device, "set_position"):
                            tasks.append(device.set_position(position))
                        elif (
                            hasattr(device, "_tydom_client")
                            and hasattr(device, "_id")
                            and hasattr(device, "_endpoint")
                        ):
                            # Convert position (0-100) to levelCmd value
                            tasks.append(
                                device._tydom_client.put_devices_data(
                                    device._id,
                                    device._endpoint,
                                    "levelCmd",
                                    str(
                                        100 - position
                                        if group_usage == "awning"
                                        else position
                                    ),
                                )
                            )
                elif group_usage in ("light", "plug"):
                    # Light/plug control
                    if action == "turn_on":
                        if hasattr(device, "turn_on"):
                            # For lights, try to get brightness from kwargs or use None
                            if group_usage == "light":
                                tasks.append(device.turn_on(kwargs.get("brightness")))
                            else:
                                tasks.append(device.turn_on())
                        elif (
                            hasattr(device, "_tydom_client")
                            and hasattr(device, "_id")
                            and hasattr(device, "_endpoint")
                        ):
                            tasks.append(
                                device._tydom_client.put_devices_data(
                                    device._id, device._endpoint, "levelCmd", "ON"
                                )
                            )
                    elif action == "turn_off":
                        if hasattr(device, "turn_off"):
                            tasks.append(device.turn_off())
                        elif (
                            hasattr(device, "_tydom_client")
                            and hasattr(device, "_id")
                            and hasattr(device, "_endpoint")
                        ):
                            tasks.append(
                                device._tydom_client.put_devices_data(
                                    device._id, device._endpoint, "levelCmd", "OFF"
                                )
                            )
            except Exception as e:
                LOGGER.warning(
                    "Error controlling device %s in group %s with action %s: %s",
                    device.device_id,
                    self._device.device_name,
                    action,
                    e,
                )

        # Execute all commands concurrently
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            successful = len(tasks) == len(members)
            for result in results:
                if isinstance(result, Exception):
                    successful = False
                    LOGGER.warning(
                        "Group %s action %s failed for a member: %s",
                        self._device.device_name,
                        action,
                        result,
                    )
            LOGGER.debug(
                "Group %s action %s completed", self._device.device_name, action
            )
            return successful
        else:
            LOGGER.warning(
                "No devices could be controlled for group %s with action %s",
                self._device.device_name,
                action,
            )
            return False

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on all devices in the group (for lights/plugs)."""
        await self._control_group_devices("turn_on", **kwargs)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off all devices in the group (for lights/plugs)."""
        await self._control_group_devices("turn_off", **kwargs)

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open all covers in the group (for shutters/awnings)."""
        await self._control_group_devices("open", **kwargs)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close all covers in the group (for shutters/awnings)."""
        await self._control_group_devices("close", **kwargs)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop all covers in the group (for shutters/awnings)."""
        await self._control_group_devices("stop", **kwargs)

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Set position for all covers in the group (for shutters/awnings).

        Args:
            position: Position (0-100) for the covers
            **kwargs: Additional arguments passed to the control method

        """
        await self._control_group_devices("set_position", **kwargs)

    async def async_activate_scenario(self, scenario_id: str) -> None:
        """Activate a scenario on this group."""
        await self._device.activate_scenario(scenario_id)


class HALightGroup(LightEntity, HAGroupEntity):
    """A non-empty TYDOM light group represented as a native light."""

    _ASSUMED_STATE_TIMEOUT = 30
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_icon = "mdi:lightbulb-group"
    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}

    def __init__(self, device: TydomGroup, hass) -> None:
        """Initialise the light group."""
        HAGroupEntity.__init__(self, device, hass)
        self._attr_unique_id = f"{device.device_id}_light_group"
        self._assumed_is_on: bool | None = None
        self._assumed_state_task: asyncio.Task | None = None

    async def async_added_to_hass(self) -> None:
        """Subscribe to member light updates."""
        await super().async_added_to_hass()
        self._register_member_callbacks()

    async def async_will_remove_from_hass(self) -> None:
        """Remove callbacks registered on member lights."""
        self._clear_assumed_state()
        self._remove_member_callbacks()
        if self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Return the shared TYDOM group device information."""
        return HAGroupEntity.device_info.fget(self)  # type: ignore[union-attr]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return group membership details."""
        return HAGroupEntity.extra_state_attributes.fget(self)  # type: ignore[union-attr]

    @property
    def is_on(self) -> bool | None:
        """Report on when any member light is on."""
        if self._assumed_is_on is not None:
            return self._assumed_is_on

        states = self._reported_member_states()
        return any(states) if states else None

    def _reported_member_states(self) -> list[bool]:
        """Return the currently reported on/off state of each known member."""
        states: list[bool] = []
        for member in self._member_devices():
            level = getattr(member, "level", None)
            if level is not None:
                with suppress(TypeError, ValueError):
                    states.append(float(level) != 0)
        return states

    def _handle_member_update(self) -> None:
        """Reconcile an assumed group state with reported member states."""
        if not self._state_updates_ready():
            return
        if self._assumed_is_on is not None:
            members = self._member_devices()
            states = self._reported_member_states()
            if len(states) == len(members) and all(
                state is self._assumed_is_on for state in states
            ):
                self._clear_assumed_state()
        self.async_write_ha_state()

    def _set_assumed_state(self, is_on: bool) -> None:
        """Publish an immediate state while TYDOM refreshes every member."""
        self._clear_assumed_state()
        self._assumed_is_on = is_on
        create_task = getattr(self.hass, "async_create_task", asyncio.create_task)
        self._assumed_state_task = create_task(self._expire_assumed_state())
        self.async_write_ha_state()

    def _clear_assumed_state(self) -> None:
        """Clear an optimistic state and cancel its expiry task."""
        task = self._assumed_state_task
        self._assumed_state_task = None
        self._assumed_is_on = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def _expire_assumed_state(self) -> None:
        """Fall back to reported member state if refreshes do not converge."""
        try:
            await asyncio.sleep(self._ASSUMED_STATE_TIMEOUT)
        except asyncio.CancelledError:
            return
        self._assumed_state_task = None
        self._assumed_is_on = None
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on every member light."""
        if await self._control_group_devices("turn_on", **kwargs):
            self._set_assumed_state(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off every member light."""
        if await self._control_group_devices("turn_off", **kwargs):
            self._set_assumed_state(False)


class HACoverGroup(CoverEntity, HAGroupEntity):
    """A non-empty TYDOM shutter or awning group represented as a cover."""

    _ASSUMED_STATE_TIMEOUT = 30
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_supported_features = (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
    )

    def __init__(self, device: TydomGroup, hass) -> None:
        """Initialise the cover group."""
        HAGroupEntity.__init__(self, device, hass)
        self._attr_unique_id = f"{device.device_id}_cover_group"
        if device.group_usage == "awning":
            self._attr_device_class = CoverDeviceClass.AWNING
            self._attr_icon = "mdi:awning-outline"
        else:
            self._attr_device_class = CoverDeviceClass.SHUTTER
            self._attr_icon = "mdi:window-shutter"
        self._assumed_is_closed: bool | None = None
        self._assumed_state_task: asyncio.Task | None = None

    async def async_added_to_hass(self) -> None:
        """Subscribe to member cover updates."""
        await super().async_added_to_hass()
        self._register_member_callbacks()

    async def async_will_remove_from_hass(self) -> None:
        """Remove callbacks registered on member covers."""
        self._clear_assumed_state()
        self._remove_member_callbacks()
        if self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Return the shared TYDOM group device information."""
        return HAGroupEntity.device_info.fget(self)  # type: ignore[union-attr]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return group membership details."""
        return HAGroupEntity.extra_state_attributes.fget(self)  # type: ignore[union-attr]

    @property
    def is_closed(self) -> bool | None:
        """Report closed only when every member has closed-position feedback."""
        if self._assumed_is_closed is not None:
            return self._assumed_is_closed

        members = self._member_devices()
        states = self._reported_member_closed_states()
        if not members or len(states) != len(members):
            return None
        return all(states)

    def _reported_member_closed_states(self) -> list[bool]:
        """Return the reported closed state of each member with feedback."""
        members = self._member_devices()
        if not members:
            return []

        states: list[bool] = []
        closed_position = 100 if self._device.group_usage == "awning" else 0
        for member in members:
            position = getattr(member, "position", None)
            if position is None:
                continue
            try:
                states.append(float(position) == closed_position)
            except (TypeError, ValueError):
                continue
        return states

    def _handle_member_update(self) -> None:
        """Reconcile an assumed group state with reported member positions."""
        if not self._state_updates_ready():
            return
        if self._assumed_is_closed is not None:
            members = self._member_devices()
            states = self._reported_member_closed_states()
            if len(states) == len(members) and all(
                state is self._assumed_is_closed for state in states
            ):
                self._clear_assumed_state()
        self.async_write_ha_state()

    def _set_assumed_state(self, is_closed: bool) -> None:
        """Publish an immediate state while TYDOM refreshes every member."""
        self._clear_assumed_state()
        self._assumed_is_closed = is_closed
        create_task = getattr(self.hass, "async_create_task", asyncio.create_task)
        self._assumed_state_task = create_task(self._expire_assumed_state())
        self.async_write_ha_state()

    def _clear_assumed_state(self) -> None:
        """Clear an optimistic state and cancel its expiry task."""
        task = self._assumed_state_task
        self._assumed_state_task = None
        self._assumed_is_closed = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def _expire_assumed_state(self) -> None:
        """Fall back to member positions if refreshes do not converge."""
        try:
            await asyncio.sleep(self._ASSUMED_STATE_TIMEOUT)
        except asyncio.CancelledError:
            return
        self._assumed_state_task = None
        self._assumed_is_closed = None
        self.async_write_ha_state()

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open every member cover."""
        if await self._control_group_devices("open", **kwargs):
            self._set_assumed_state(False)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close every member cover."""
        if await self._control_group_devices("close", **kwargs):
            self._set_assumed_state(True)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop every member cover."""
        await self._control_group_devices("stop", **kwargs)


class HASwitchGroup(SwitchEntity, HAGroupEntity):
    """A non-empty TYDOM plug group represented as a native switch."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_icon = "mdi:power-socket-eu"

    def __init__(self, device: TydomGroup, hass) -> None:
        """Initialise the switch group."""
        HAGroupEntity.__init__(self, device, hass)
        self._attr_unique_id = f"{device.device_id}_switch_group"

    async def async_added_to_hass(self) -> None:
        """Subscribe to member switch updates."""
        await super().async_added_to_hass()
        self._register_member_callbacks()

    async def async_will_remove_from_hass(self) -> None:
        """Remove callbacks registered on member switches."""
        self._remove_member_callbacks()
        if self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Return the shared TYDOM group device information."""
        return HAGroupEntity.device_info.fget(self)  # type: ignore[union-attr]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return group membership details."""
        return HAGroupEntity.extra_state_attributes.fget(self)  # type: ignore[union-attr]

    @property
    def is_on(self) -> bool | None:
        """Report on when any member switch is on."""
        states: list[bool] = []
        for member in self._member_devices():
            if hasattr(member, "on"):
                states.append(bool(member.on))
            elif hasattr(member, "level"):
                with suppress(TypeError, ValueError):
                    states.append(float(member.level) != 0)
        return any(states) if states else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on every member switch."""
        await self._control_group_devices("turn_on", **kwargs)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off every member switch."""
        await self._control_group_devices("turn_off", **kwargs)


class HAButton(ButtonEntity, HAEntity):
    """Representation of a Tydom Button."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_icon = "mdi:button-cursor"

    def __init__(
        self,
        device: TydomDevice,
        hass,
        action_name: str,
        action_method: str,
        icon: str | None = None,
        primary: bool = False,
    ) -> None:
        """Initialize HAButton."""
        self.hass = hass
        self._device = device
        self._registered_sensors = []
        self._device._ha_device = self
        self._action_name = action_name
        self._action_method = action_method
        self._attr_unique_id = f"{self._device.device_id}_button_{action_name}"
        self._attr_name = None if primary else action_name
        if icon is not None:
            self._attr_icon = icon

        if not primary:
            set_entity_name(self, action_name)

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        registry_device_id = str(
            getattr(self._device, "registry_device_id", self._device.device_id)
        )
        registry_device_name = str(
            getattr(self._device, "registry_device_name", self._device.device_name)
        )
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, registry_device_id)},
            "name": registry_device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    async def async_press(self) -> None:
        """Handle the button press."""
        # Execute the action method on the device
        if hasattr(self._device, self._action_method):
            method = getattr(self._device, self._action_method)
            if callable(method):
                if inspect.iscoroutinefunction(method):
                    await method()
                else:
                    method()
        else:
            # Generic approach: send a command
            await self._device._tydom_client.put_devices_data(
                self._device._id, self._device._endpoint, self._action_method, "ON"
            )


class HACoverFavouriteButton(HAButton):
    """Button to recall one gateway-advertised cover favourite position."""

    def __init__(self, device: TydomShutter, hass, number: int) -> None:
        """Initialise the favourite-position button."""
        self._favourite_number = number
        super().__init__(
            device,
            hass,
            f"favourite_position_{number}",
            "recall_favourite_position",
            icon="mdi:star" if number == 1 else "mdi:star-outline",
        )

    async def async_press(self) -> None:
        """Recall this favourite position."""
        await self._device.recall_favourite_position(self._favourite_number)


ASSOCIATION_COMMAND = "modeAsso"
IDENTIFY_COMMAND = "localisation"
_COMMAND_START_VALUE = "START"


def supports_command(device: Any, command: str) -> bool:
    """Return whether an endpoint advertises a writable START command."""
    metadata = getattr(device, "_metadata", None)
    if not isinstance(metadata, dict):
        return False
    command_metadata = metadata.get(command)
    if not isinstance(command_metadata, dict):
        return False
    permission = str(command_metadata.get("permission", "")).lower()
    values = command_metadata.get("enum_values")
    return (
        "w" in permission
        and isinstance(values, list)
        and _COMMAND_START_VALUE in values
    )


async def start_command(device: Any, command: str) -> None:
    """Run an association or localisation command advertised by a device."""
    if not supports_command(device, command):
        raise ValueError(f"Device does not support the {command} command")
    endpoint_id = getattr(device, "_endpoint", None)
    if endpoint_id is None:
        raise ValueError("Device has no TYDOM endpoint")
    await device._tydom_client.put_devices_data(
        device._id,
        endpoint_id,
        command,
        _COMMAND_START_VALUE,
    )


class HADeviceAssociationButton(ButtonEntity, HAEntity):
    """Button for an association capability advertised by one product."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    entity_profile_essential = False

    def __init__(self, device: TydomDevice, hass, command: str) -> None:
        """Initialise an association or physical-identification button."""
        action_name, icon = {
            ASSOCIATION_COMMAND: (
                "Démarrer le mode association",
                "mdi:link-variant-plus",
            ),
            IDENTIFY_COMMAND: ("Identifier l'appareil", "mdi:map-marker-radius"),
        }[command]
        self.hass = hass
        self._device = device
        self._association_command = command
        self._attr_icon = icon
        self._attr_name = action_name
        self._attr_unique_id = f"{device.device_id}_button_{command}"

        set_entity_name(
            self,
            "association_mode" if command == ASSOCIATION_COMMAND else "identify_device",
        )

    async def async_added_to_hass(self) -> None:
        """Refresh when the associated product is updated."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)

    async def async_will_remove_from_hass(self) -> None:
        """Detach the update callback without replacing the primary entity."""
        self._device.remove_callback(self.async_write_ha_state)
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Attach this control to the existing physical product."""
        if isinstance(self._device, TydomInterrupter):
            return self._enrich_device_info(
                {
                    "identifiers": {
                        (DOMAIN, f"interrupter_{self._device.physical_device_id}")
                    },
                    "name": self._device.interrupter_name,
                    "manufacturer": "Delta Dore",
                    "model": self._device.interrupter_model,
                }
            )

        if isinstance(self._device, TydomRemoteControl):
            return self._enrich_device_info(
                {
                    "identifiers": {
                        (
                            DOMAIN,
                            f"remote_control_{self._device.physical_device_id}",
                        )
                    },
                    "name": self._device.remote_name,
                    "manufacturer": "Delta Dore",
                    "model": self._device.remote_model,
                }
            )

        # Auxiliary protocol endpoints (e.g. the weather endpoint grouped
        # under a Tywell controller) share a physical registry identity with
        # their parent.  The control must use that same identity: otherwise
        # Home Assistant creates a separate generic ``Produit N`` device only
        # to host the button.
        registry_device_id = str(
            getattr(self._device, "registry_device_id", self._device.device_id)
        )
        grouped_with_parent = registry_device_id != self._device.device_id
        registry_device_name = str(
            getattr(
                self._device,
                "registry_device_name",
                getattr(self._device, "device_name", self._device.device_id),
            )
        )
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, registry_device_id)},
            "name": registry_device_name
            if grouped_with_parent
            else getattr(self._device, "device_name", self._device.device_id),
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    async def async_press(self) -> None:
        """Run the START command advertised by this endpoint."""
        await start_command(self._device, self._association_command)


class HADeviceRemovalButton(HADeviceAssociationButton):
    """Control for permanently removing one product."""

    # This is an administrative gateway operation, never a day-to-day device
    # control.  Keeping it in Configuration also avoids confusing it with the
    # event entities which report real presses on physical remotes.
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, device: TydomDevice, hass, removal_callback=None) -> None:
        """Initialise a permanent-removal control.

        The gateway is the one exceptional device: removing it would sever the
        entire integration, so keep that control opt-in.  Radio products remain
        immediately removable by default.
        """
        self.hass = hass
        self._device = device
        self._removal_callback = removal_callback
        self._attr_icon = "mdi:link-variant-remove"
        self._attr_entity_registry_enabled_default = not isinstance(device, Tydom)
        if isinstance(device, (TydomInterrupter, TydomRemoteControl)):
            button_number = getattr(device, "button_number", None)
            self._attr_name = (
                f"Dissocier le bouton {button_number}"
                if button_number is not None
                else "Dissocier ce bouton"
            )
        else:
            self._attr_name = "Dissocier définitivement l'appareil"
        self._attr_unique_id = f"{device.device_id}_button_remove_association"

        if isinstance(device, (TydomInterrupter, TydomRemoteControl)):
            number = getattr(device, "button_number", None)
            set_entity_name(
                self,
                "remove_button" if number is None else "remove_numbered_button",
                placeholders=None if number is None else {"button_number": str(number)},
            )
        else:
            set_entity_name(self, "remove_device")

    @property
    def available(self) -> bool:
        """Keep this explicit user control available whenever its product exists."""
        return self._device is not None

    async def async_press(self) -> None:
        """Permanently remove this product from its TYDOM gateway."""
        if self._removal_callback is None:
            raise HomeAssistantError(
                "No safe TYDOM product-removal workflow is available"
            )
        await self._removal_callback(self._device)


class HAGroupableProductFinalizeAssociationButton(HADeviceAssociationButton):
    """Finalize the configuration of one discovered multi-channel product."""

    _attr_icon = "mdi:form-select"

    def __init__(
        self,
        device: TydomDevice,
        hass,
        product_label: str,
        channel: str,
        usage_label: str,
        callback,
    ) -> None:
        """Initialise the safe post-discovery configuration action."""
        self.hass = hass
        self._device = device
        self._product_label = product_label
        self._channel = channel
        self._callback = callback
        self._attr_name = f"Configurer {channel} comme {usage_label}"
        self._attr_unique_id = f"{device.device_id}_button_finalize_{product_label.lower().replace(' ', '_')}"

        key = {
            "télécommande": "finalize_remote",
            "clavier": "finalize_keypad",
            "interrupteur": "finalize_switch",
        }.get(usage_label, "finalize_association")
        placeholders = {"channel": channel}
        if key == "finalize_association":
            placeholders["usage"] = usage_label
        set_entity_name(self, key, placeholders=placeholders)

    async def async_press(self) -> None:
        """Persist the selected channel with its official product metadata."""
        await self._callback(self._device, self._channel)


class _GatewayAssociationEntity:
    """Shared Home Assistant device information for gateway controls."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, tydom_hub) -> None:
        """Attach a control to its configured TYDOM gateway."""
        self._hub = tydom_hub
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, tydom_hub.hub_id)},
            # Match the gateway entity's canonical name, regardless of load order.
            name=tydom_hub.hub_id,
            manufacturer=tydom_hub.manufacturer,
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to selection changes made by companion controls."""
        await super().async_added_to_hass()
        self._hub.register_association_control(self)

    async def async_will_remove_from_hass(self) -> None:
        """Stop receiving selection changes after removal."""
        self._hub.unregister_association_control(self)
        await super().async_will_remove_from_hass()


class HAGatewayGeneralClimateSelect(_GatewayAssociationEntity, SelectEntity):
    """Explicit general heating/air conditioning control on the gateway."""

    _attr_entity_category = None
    _attr_icon = "mdi:home-thermometer"
    _attr_should_poll = True

    def __init__(self, tydom_hub) -> None:
        """Attach the general control to the configured gateway."""
        super().__init__(tydom_hub)
        self._attr_unique_id = f"{tydom_hub.hub_id}_general_climate_mode"
        set_entity_name(self, "general_climate_mode")

    @property
    def available(self) -> bool:
        """Return whether the gateway has advertised this optional feature."""
        state = self._hub._tydom_client.general_climate
        return self._hub.online and bool(state.support) and state.mode is not None

    @property
    def options(self) -> list[str]:
        """Return only modes supported by this gateway."""
        return self._hub._tydom_client.general_climate.options

    @property
    def current_option(self) -> str | None:
        """Return the authoritative general mode."""
        return self._hub._tydom_client.general_climate.current_option

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the underlying HVAC mode and absence deadline."""
        state = self._hub._tydom_client.general_climate
        return {"hvac_mode": state.mode, "absence_to": state.absence_to}

    async def async_update(self) -> None:
        """Refresh as a fallback when older firmware omits general-state pushes."""
        await self._hub._tydom_client.get_home_climate_data()

    async def async_select_option(self, option: str) -> None:
        """Send the explicitly selected general command."""
        await self._hub._tydom_client.set_general_climate_mode(option)

    async def async_added_to_hass(self) -> None:
        """Subscribe to general-mode feedback."""
        await SelectEntity.async_added_to_hass(self)
        self._hub._tydom_client.general_climate.add_listener(self.async_write_ha_state)

    async def async_will_remove_from_hass(self) -> None:
        """Release the general-mode subscription."""
        self._hub._tydom_client.general_climate.remove_listener(
            self.async_write_ha_state
        )
        await SelectEntity.async_will_remove_from_hass(self)


class HAGatewayAssociationCategorySelect(_GatewayAssociationEntity, SelectEntity):
    """Choose the intended usage before choosing a product family."""

    _attr_icon = "mdi:shape-outline"

    def __init__(self, tydom_hub) -> None:
        """Initialise the association-category selector."""
        super().__init__(tydom_hub)
        self._attr_unique_id = f"{tydom_hub.hub_id}_association_category"
        self._attr_name = "1. Catégorie à associer"

        set_entity_name(self, "association_category")

    @property
    def options(self) -> list[str]:
        """Return the product categories from the official workflow."""
        return list(self._hub.association_categories)

    @property
    def current_option(self) -> str:
        """Return the selected product category."""
        return self._hub.association_category

    async def async_select_option(self, option: str) -> None:
        """Select a category and reset the product selection if needed."""
        self._hub.set_association_category(option)


class HAGatewayAssociationProductSelect(_GatewayAssociationEntity, SelectEntity):
    """Choose a product family compatible with the selected category."""

    _attr_icon = "mdi:devices"

    def __init__(self, tydom_hub) -> None:
        """Initialise the product-family selector."""
        super().__init__(tydom_hub)
        self._attr_unique_id = f"{tydom_hub.hub_id}_association_product"
        self._attr_name = "2. Produit à associer"

        set_entity_name(self, "association_product")

    @property
    def options(self) -> list[str]:
        """Return products for the selected category only."""
        return list(self._hub.association_product_labels)

    @property
    def current_option(self) -> str:
        """Return the selected product-family label."""
        return self._hub.association_product_label

    async def async_select_option(self, option: str) -> None:
        """Select the protocol profile represented by an option."""
        self._hub.set_association_product(option)


class HAGatewayAssociationChannelSelect(_GatewayAssociationEntity, SelectEntity):
    """Choose an independently associated channel where the product has one."""

    _attr_icon = "mdi:gesture-tap-button"

    def __init__(self, tydom_hub) -> None:
        """Initialise the physical-channel selector."""
        super().__init__(tydom_hub)
        self._attr_unique_id = f"{tydom_hub.hub_id}_association_channel"
        self._attr_name = "3. Voie à associer"

        set_entity_name(self, "association_channel")

    @property
    def available(self) -> bool:
        """Only expose this selector for products with independent channels."""
        return bool(self._hub.association_channel_labels)

    @property
    def options(self) -> list[str]:
        """Return physical channels documented for the selected product."""
        return list(self._hub.association_channel_labels)

    @property
    def current_option(self) -> str | None:
        """Return the selected physical channel."""
        return self._hub.association_channel_label

    @property
    def extra_state_attributes(self) -> dict[str, list[str]]:
        """Show the model-specific physical procedure in the entity dialog."""
        return {"instructions": list(self._hub.association_instructions)}

    async def async_select_option(self, option: str) -> None:
        """Select a physical channel."""
        self._hub.set_association_channel(option)


class HAGatewayAssociationUsageSelect(_GatewayAssociationEntity, SelectEntity):
    """Choose the supported application usage for the selected product."""

    _attr_icon = "mdi:format-list-bulleted-type"

    def __init__(self, tydom_hub) -> None:
        """Initialise the product-usage selector."""
        super().__init__(tydom_hub)
        self._attr_unique_id = f"{tydom_hub.hub_id}_association_usage"
        self._attr_name = "4. Usage / type d'association"

        set_entity_name(self, "association_usage")

    @property
    def options(self) -> list[str]:
        """Return only usages documented for the selected product."""
        return list(self._hub.association_usage_labels)

    @property
    def current_option(self) -> str:
        """Return the selected application usage."""
        return self._hub.association_usage_label

    async def async_select_option(self, option: str) -> None:
        """Select a valid product usage and its exact discovery recipe."""
        self._hub.set_association_usage(option)


class HAGatewayAssociationNameText(_GatewayAssociationEntity, TextEntity):
    """Choose the optional product name before starting its association."""

    _attr_icon = "mdi:form-textbox"
    _attr_mode = TextMode.TEXT
    _attr_native_max = 64

    def __init__(self, tydom_hub) -> None:
        """Initialise the optional association-name field."""
        super().__init__(tydom_hub)
        self._attr_unique_id = f"{tydom_hub.hub_id}_association_name"
        self._attr_name = "Nom de l'appareil (facultatif)"

        self.entity_description = TextEntityDescription(key="association_name")
        set_entity_name(self, "association_name")

    @property
    def available(self) -> bool:
        """Show the field for every product the gateway can associate."""
        return self._hub.association_name_supported

    @property
    def native_value(self) -> str:
        """Return the optional name, or an empty field by default."""
        return self._hub.association_name

    async def async_set_value(self, value: str) -> None:
        """Store the value until the selected association is finalised."""
        self._hub.set_association_name(value)


class HAGatewayAssociationGuideButton(_GatewayAssociationEntity, ButtonEntity):
    """Display a model-specific association procedure in Home Assistant."""

    _attr_icon = "mdi:book-open-variant"

    def __init__(self, tydom_hub) -> None:
        """Initialise the association guide button."""
        super().__init__(tydom_hub)
        self._attr_unique_id = f"{tydom_hub.hub_id}_association_guide"
        self._attr_name = "5. Afficher le guide d'association"

        set_entity_name(self, "association_guide")

    @property
    def available(self) -> bool:
        """Only show a guide when the selected product has one."""
        return bool(self._hub.association_instructions)

    async def async_press(self) -> None:
        """Open the selected procedure in the local HA guide dialog."""
        channel = self._hub.association_channel_label
        title = f"{self._hub.association_product_label} — guide d'association"
        if channel:
            title = f"{title} ({channel})"
        overview_id, illustration_ids, stepwise_illustrations = (
            self._hub.association_illustration_layout
        )
        overview = (
            get_association_illustration_data_url(overview_id)
            if overview_id is not None
            else None
        )
        illustrations = [
            image
            for image_id in illustration_ids
            if (image := get_association_illustration_data_url(image_id)) is not None
        ]
        start_association_entity_id = None
        try:
            from homeassistant.helpers import entity_registry as er

            registry = er.async_get(self.hass)
            start_association_entity_id = registry.async_get_entity_id(
                "button",
                DOMAIN,
                f"{self._hub.hub_id}_start_product_association",
            )
        except (AttributeError, KeyError, TypeError):
            # The guide remains usable during setup before the companion
            # button has been registered. The normal configuration page still
            # exposes the action in that short-lived situation.
            pass
        self.hass.bus.async_fire(
            ASSOCIATION_GUIDE_EVENT,
            {
                "title": title,
                "instructions": list(self._hub.association_instructions),
                "overview": overview,
                "illustrations": illustrations,
                "illustration_mode": ("steps" if stepwise_illustrations else "gallery"),
                "illustration_step_indexes": list(
                    getattr(self._hub, "association_illustration_step_indexes", ())
                ),
                "gateway_listening_step_indexes": list(
                    getattr(
                        self._hub,
                        "association_gateway_listening_step_indexes",
                        (),
                    ),
                ),
                "start_association_entity_id": start_association_entity_id,
            },
        )


class HAGatewayStartAssociationButton(_GatewayAssociationEntity, ButtonEntity):
    """Start the generic add-product workflow on the selected gateway."""

    _attr_icon = "mdi:link-plus"

    def __init__(self, tydom_hub) -> None:
        """Initialise the start-association button."""
        super().__init__(tydom_hub)
        self._attr_unique_id = f"{tydom_hub.hub_id}_start_product_association"
        self._attr_name = "6. Lancer l'écoute de la passerelle"

        set_entity_name(self, "start_product_association")

    @property
    def available(self) -> bool:
        """Disable the action if the category has no local install profile."""
        return self._hub.association_product_supported

    async def async_press(self) -> None:
        """Start association using the selected product family."""
        await self._hub.start_selected_product_association()


class HAAlarmAcknowledgeButton(ButtonEntity, HAEntity):
    """Button which acknowledges pending TYXAL alarm events."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_translation_key = "acknowledge_events"
    _attr_icon = "mdi:notification-clear-all"

    def __init__(self, device: TydomAlarm, hass) -> None:
        """Initialise the alarm acknowledgement button."""
        self.hass = hass
        self._device = device
        self._attr_unique_id = f"{device.device_id}_acknowledge_events"

    @property
    def device_info(self) -> DeviceInfo:
        """Link the button to the existing TYXAL alarm device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    async def async_press(self) -> None:
        """Acknowledge every pending alarm event."""
        await self._device.acknowledge_events()


class HACancelBoostButton(ButtonEntity, HAEntity):
    """Button which cancels an active Boost on an area-backed TRV."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_translation_key = "cancel_boost"
    _attr_icon = "mdi:timer-off-outline"

    def __init__(self, device: TydomBoiler, hass) -> None:
        """Initialise the TRV Boost cancellation button."""
        self.hass = hass
        self._device = device
        self._attr_unique_id = f"{device.device_id}_cancel_boost"

    @property
    def available(self) -> bool:
        """Expose the control only while the TRV reports an active Boost."""
        return super().available and self._device.boost_active

    @property
    def device_info(self) -> DeviceInfo:
        """Link the button to the physical radiator thermostat."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    async def async_added_to_hass(self) -> None:
        """Refresh availability whenever TYDOM publishes area state."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)

    async def async_will_remove_from_hass(self) -> None:
        """Remove the update callback when Home Assistant removes the button."""
        self._device.remove_callback(self.async_write_ha_state)
        await super().async_will_remove_from_hass()

    async def async_press(self) -> None:
        """Cancel the active Boost without changing the normal setpoint."""
        await self._device.cancel_boost()


class HAAlarmPendingEventsSensor(SensorEntity, HAEntity):
    """Dashboard-friendly view of unacknowledged TYXAL alarm events."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_translation_key = "pending_alarm_events"
    _attr_icon = "mdi:shield-alert-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    entity_profile_essential = True

    def __init__(self, device: TydomAlarm, hass) -> None:
        """Initialise the pending-events sensor."""
        self.hass = hass
        self._device = device
        self._attr_unique_id = f"{device.device_id}_pending_alarm_events"
        self._last_unacked_state = bool(getattr(device, "unackedEvent", False))
        self._refresh_task = None
        self._automatic_history_supported = True

    @property
    def native_value(self) -> int | None:
        """Return the number of cached unacknowledged events."""
        events = self._device.pending_events
        return None if events is None else len(events)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the bounded TYXAL event list for dashboards and automations."""
        events = self._device.pending_events
        if events is None:
            return {}
        return {
            "events": events,
            "latest_event": events[0] if events else None,
        }

    @property
    def device_info(self) -> DeviceInfo:
        """Link the sensor to the existing TYXAL alarm device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    async def async_added_to_hass(self) -> None:
        """Fetch pending events initially and react to alarm supervision pushes."""
        await super().async_added_to_hass()
        self._device.register_callback(self._handle_alarm_update)
        if self._last_unacked_state:
            self._schedule_refresh()
        else:
            self._device.clear_pending_events()
            self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        """Remove the alarm-state callback and cancel an outstanding refresh."""
        self._device.remove_callback(self._handle_alarm_update)
        if self._refresh_task is not None:
            self._refresh_task.cancel()
        await super().async_will_remove_from_hass()

    def _handle_alarm_update(self) -> None:
        """Refresh history when TYXAL reports a new unacknowledged condition."""
        unacked = bool(getattr(self._device, "unackedEvent", False))
        should_refresh = unacked and (
            not self._last_unacked_state or self._device.pending_events is None
        )
        self._last_unacked_state = unacked

        if not unacked:
            self._device.clear_pending_events()
        elif should_refresh:
            self._schedule_refresh()
        self.async_write_ha_state()

    def _schedule_refresh(self) -> None:
        """Schedule one history request without delaying entity setup."""
        if not self._automatic_history_supported:
            return
        if self._refresh_task is None or self._refresh_task.done():
            self._refresh_task = self.hass.async_create_task(
                self._async_refresh_events(),
                "Refresh TYXAL unacknowledged events",
            )

    async def _async_refresh_events(self) -> None:
        """Fetch the bounded list advertised by the TYXAL history endpoint."""
        try:
            await self._device.get_events(
                "UNACKED_EVENTS",
                timeout=_AUTOMATIC_ALARM_HISTORY_TIMEOUT,
                log_timeout=False,
            )
        except Exception:
            # Some TYDOM2 gateways expose ``unackedEvent`` but never answer
            # the optional detailed-history request. Probe once per load, then
            # retain the pushed boolean as the authoritative state.
            self._automatic_history_supported = False
            LOGGER.debug(
                "Detailed unacknowledged-event history is unavailable for %s; "
                "automatic refresh disabled until the integration is reloaded",
                self._device.device_id,
                exc_info=True,
            )


class HAReloadButton(ButtonEntity):
    """Button entity for reloading all devices."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_icon = "mdi:reload"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hub, hass) -> None:
        """Initialize HAReloadButton."""
        self.hass = hass
        self._hub = hub
        self._attr_unique_id = f"{hub.hub_id}_reload_devices"
        self._attr_name = "Recharger les appareils"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, hub.hub_id)},
            name=hub.hub_id,
            manufacturer=hub.manufacturer,
        )
        hub.register_association_control(self)

        set_entity_name(self, "reload_devices")

    @property
    def available(self) -> bool:
        """Avoid concurrent inventory rebuilds from the gateway page."""
        return not self._hub.inventory_syncing

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Expose explicit progress instead of making disappearance look final."""
        return {"synchronisation": self._hub.inventory_sync_status}

    async def async_press(self) -> None:
        """Handle the button press."""
        await self._hub.reload_devices_with_status()


class HARefreshEnergyButton(ButtonEntity):
    """Button entity to poll Tywatt energy cdata (energyInstant, etc.) on demand.

    Attached to the Tywatt device itself (not the Tydom gateway), as a regular
    control -- not a config/diagnostic entity.
    """

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_icon = "mdi:refresh"
    _attr_translation_key = "refresh_energy"

    def __init__(self, hub, hass, energy_ha_device: "HAEnergy") -> None:
        """Initialize HARefreshEnergyButton."""
        self.hass = hass
        self._hub = hub
        self._energy_ha_device = energy_ha_device
        self._device_id = energy_ha_device._device._id
        self._endpoint_id = energy_ha_device._device.device_endpoint
        self._attr_unique_id = (
            f"{energy_ha_device._device.device_id}_refresh_energy_data"
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Attach to the same device as the Tywatt sensors."""
        return self._energy_ha_device.device_info

    async def async_press(self) -> None:
        """Handle the button press."""
        await self._hub.refresh_energy_now(self._device_id, self._endpoint_id)


class HANumber(NumberEntity, HAEntity):
    """Representation of a Tydom Number."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        device: TydomDevice,
        hass,
        attribute_name: str,
        min_value: float | None = None,
        max_value: float | None = None,
        step: float | None = None,
        unit: str | None = None,
    ) -> None:
        """Initialize HANumber."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attribute_name = attribute_name
        self._attr_unique_id = f"{self._device.device_id}_number_{attribute_name}"
        self._attr_name = attribute_name
        if min_value is not None:
            self._attr_native_min_value = min_value
        if max_value is not None:
            self._attr_native_max_value = max_value
        self._attr_native_step = step or 1.0
        self._attr_native_unit_of_measurement = unit

        set_entity_name(self, attribute_name)

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    @property
    def native_value(self) -> float | None:
        """Return the current value."""
        value = getattr(self._device, self._attribute_name, None)
        if value is not None:
            try:
                return float(value)
            except (ValueError, TypeError):
                return None
        return None

    async def async_set_native_value(self, value: float) -> None:
        """Set the value."""
        await self._device._tydom_client.put_devices_data(
            self._device._id, self._device._endpoint, self._attribute_name, str(value)
        )


class HASelect(SelectEntity, HAEntity):
    """Representation of a Tydom Select."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        device: TydomDevice,
        hass,
        attribute_name: str,
        options: list[str],
    ) -> None:
        """Initialize HASelect."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._attribute_name = attribute_name
        self._attr_unique_id = f"{self._device.device_id}_select_{attribute_name}"
        self._attr_name = attribute_name
        self._attr_options = options

        set_entity_name(self, attribute_name)

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)

    @property
    def current_option(self) -> str | None:
        """Return the current selected option."""
        value = getattr(self._device, self._attribute_name, None)
        if value is not None and str(value) in self._attr_options:
            return str(value)
        return None

    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        await self._device._tydom_client.put_devices_data(
            self._device._id, self._device._endpoint, self._attribute_name, option
        )


class HARemoteEvent(EventEntity, HAEntity):
    """Representation of a physical remote-control button."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = EventDeviceClass.BUTTON
    _attr_event_types = ["press_end", "long_press_end"]
    _attr_icon = "mdi:remote"

    def __init__(self, device: TydomRemoteControl, hass) -> None:
        """Initialise a remote-control button event."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._last_event_sequence = device.event_sequence
        self._attr_unique_id = f"{self._device.device_id}_remote_event"
        button_number = device.button_number
        if button_number is None:
            self._attr_name = device.device_name
        else:
            self._attr_translation_key = "remote_button"
            self._attr_translation_placeholders = {
                "button_number": str(button_number),
            }

    async def async_added_to_hass(self) -> None:
        """Listen for fresh actions from this physical button endpoint."""
        await super().async_added_to_hass()
        self._device.register_callback(self._handle_device_update)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the remote-action callback."""
        self._device.remove_callback(self._handle_device_update)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    def _handle_device_update(self) -> None:
        """Emit one Home Assistant event for each fresh TYDOM action."""
        sequence = self._device.event_sequence
        if sequence <= self._last_event_sequence:
            return

        self._last_event_sequence = sequence
        action = str(getattr(self._device, "action", "IDLE"))
        if action == "IDLE":
            return

        event_type = "long_press_end" if action.endswith("_LONG") else "press_end"
        self._trigger_event(
            event_type,
            {
                "action": action,
                "configured_action": self._device._configured_action,
            },
        )
        self.async_write_ha_state()

    def get_sensors(self) -> list:
        """Do not expose transient actions as ordinary sensors."""
        return []

    @property
    def device_info(self) -> DeviceInfo:
        """Group every button under the physical remote control."""
        return self._enrich_device_info(
            {
                "identifiers": {
                    (DOMAIN, f"remote_control_{self._device.physical_device_id}")
                },
                "name": self._device.remote_name,
                "manufacturer": "Delta Dore",
                "model": self._device.remote_model,
            }
        )


class HARemoteBattery(BinarySensorEntity, HAEntity):
    """Battery-defect diagnostic shared by all endpoints of one remote."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "battdefect"

    def __init__(self, device: TydomRemoteControl, hass) -> None:
        """Initialise the physical remote battery diagnostic."""
        self.hass = hass
        self._device = device
        self._devices: dict[str, TydomRemoteControl] = {}
        self._callbacks: dict[str, Any] = {}
        self._battery_defect: bool | None = None
        self._attr_unique_id = (
            f"remote_control_{device.physical_device_id}_battery_defect"
        )
        self.add_device(device)

        set_entity_name(self, "battDefect")

    def add_device(self, device: TydomRemoteControl) -> None:
        """Include another button endpoint in the physical battery diagnostic."""
        if device.device_id in self._devices:
            return

        self._devices[device.device_id] = device

        def handle_update() -> None:
            value = getattr(device, "battDefect", None)
            if value is not None:
                self._battery_defect = bool(value)
            self.async_write_ha_state()

        self._callbacks[device.device_id] = handle_update
        device.register_callback(handle_update)
        initial_value = getattr(device, "battDefect", None)
        if initial_value is not None:
            self._battery_defect = bool(initial_value)

    async def async_will_remove_from_hass(self) -> None:
        """Remove callbacks from every endpoint of the physical remote."""
        for device_id, device in self._devices.items():
            device.remove_callback(self._callbacks[device_id])
        await super().async_will_remove_from_hass()

    @property
    def is_on(self) -> bool | None:
        """Return whether TYDOM reports a remote battery defect."""
        return self._battery_defect

    @property
    def device_info(self) -> DeviceInfo:
        """Attach the diagnostic to the same physical remote as its buttons."""
        return self._enrich_device_info(
            {
                "identifiers": {
                    (DOMAIN, f"remote_control_{self._device.physical_device_id}")
                },
                "name": self._device.remote_name,
                "manufacturer": "Delta Dore",
                "model": self._device.remote_model,
            }
        )


class HAEvent(EventEntity, HAEntity):
    """Representation of a Tydom Event."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, device: TydomDevice, hass, event_type: str) -> None:
        """Initialize HAEvent."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._event_type = event_type
        self._attr_unique_id = f"{self._device.device_id}_event_{event_type}"
        self._attr_name = event_type
        self._attr_event_types = [event_type]

        set_entity_name(self, event_type)

    async def async_added_to_hass(self) -> None:
        """Refresh on every device push (see HACover for the MRO rationale)."""
        await super().async_added_to_hass()
        self._device.register_callback(self.async_write_ha_state)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the push callback registered in async_added_to_hass."""
        self._device.remove_callback(self.async_write_ha_state)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        device_info = self._get_device_info()
        info: DeviceInfo = {
            "identifiers": {(DOMAIN, self._device.device_id)},
            "name": self._device.device_name,
            "manufacturer": device_info["manufacturer"],
        }
        if "model" in device_info:
            info["model"] = device_info["model"]
        return self._enrich_device_info(info)


class HAInterrupterEvent(EventEntity, HAEntity):
    """Representation of a physical wall-switch button."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = EventDeviceClass.BUTTON
    _attr_event_types = ["press_end", "long_press_end"]
    _attr_icon = "mdi:light-switch"

    def __init__(self, device: TydomInterrupter, hass) -> None:
        """Initialise a wall-switch button event."""
        self.hass = hass
        self._device = device
        self._device._ha_device = self
        self._last_event_sequence = device.event_sequence
        self._attr_unique_id = f"{self._device.device_id}_interrupter_event"
        if device.button is None:
            self._attr_name = device.device_name
        else:
            self._attr_translation_key = "interrupter_button"
            self._attr_translation_placeholders = {
                "button_number": str(device.button),
            }

    async def async_added_to_hass(self) -> None:
        """Listen for fresh actions from this physical button endpoint."""
        await super().async_added_to_hass()
        self._device.register_callback(self._handle_device_update)
        self._device._ha_device = self

    async def async_will_remove_from_hass(self) -> None:
        """Remove the wall-switch action callback."""
        self._device.remove_callback(self._handle_device_update)
        if hasattr(self._device, "_ha_device") and self._device._ha_device is self:
            self._device._ha_device = None
        await super().async_will_remove_from_hass()

    def _handle_device_update(self) -> None:
        """Emit one Home Assistant event for each fresh TYDOM action."""
        sequence = self._device.event_sequence
        if sequence <= self._last_event_sequence:
            return

        self._last_event_sequence = sequence
        action = str(getattr(self._device, "action", "IDLE"))
        if action == "IDLE":
            return

        event_type = "long_press_end" if action.endswith("_LONG") else "press_end"
        self._trigger_event(
            event_type,
            {
                "action": action,
                "configured_action": self._device._configured_action,
            },
        )
        self.async_write_ha_state()

    def get_sensors(self) -> list:
        """Do not expose transient actions as ordinary sensors."""
        return []

    @property
    def device_info(self) -> DeviceInfo:
        """Group both buttons under the physical wall switch."""
        return self._enrich_device_info(
            {
                "identifiers": {
                    (DOMAIN, f"interrupter_{self._device.physical_device_id}")
                },
                "name": self._device.interrupter_name,
                "manufacturer": "Delta Dore",
                "model": self._device.interrupter_model,
            }
        )


class HAInterrupterBattery(BinarySensorEntity, HAEntity):
    """Battery-defect diagnostic shared by both wall-switch endpoints."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "battdefect"

    def __init__(self, device: TydomInterrupter, hass) -> None:
        """Initialise the physical wall-switch battery diagnostic."""
        self.hass = hass
        self._device = device
        self._devices: dict[str, TydomInterrupter] = {}
        self._callbacks: dict[str, Any] = {}
        self._battery_defect: bool | None = None
        self._attr_unique_id = f"interrupter_{device.physical_device_id}_battery_defect"
        self.add_device(device)

        set_entity_name(self, "battDefect")

    def add_device(self, device: TydomInterrupter) -> None:
        """Include another button endpoint in the battery diagnostic."""
        if device.device_id in self._devices:
            return

        self._devices[device.device_id] = device

        def handle_update() -> None:
            value = getattr(device, "battDefect", None)
            if value is not None:
                self._battery_defect = bool(value)
            self.async_write_ha_state()

        self._callbacks[device.device_id] = handle_update
        device.register_callback(handle_update)
        initial_value = getattr(device, "battDefect", None)
        if initial_value is not None:
            self._battery_defect = bool(initial_value)

    async def async_will_remove_from_hass(self) -> None:
        """Remove callbacks from both physical button endpoints."""
        for device_id, device in self._devices.items():
            device.remove_callback(self._callbacks[device_id])
        await super().async_will_remove_from_hass()

    @property
    def is_on(self) -> bool | None:
        """Return whether TYDOM reports a wall-switch battery defect."""
        return self._battery_defect

    @property
    def device_info(self) -> DeviceInfo:
        """Attach the diagnostic to the same physical wall switch."""
        return self._enrich_device_info(
            {
                "identifiers": {
                    (DOMAIN, f"interrupter_{self._device.physical_device_id}")
                },
                "name": self._device.interrupter_name,
                "manufacturer": "Delta Dore",
                "model": self._device.interrupter_model,
            }
        )
