"""The Detailed Delta Dore Tydom Push integration."""

from __future__ import annotations

import asyncio
from hashlib import sha256
from pathlib import Path

import homeassistant.helpers.config_validation as cv
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_PASSWORD, CONF_PIN, Platform
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.device_registry import DeviceEntry

from . import hub
from .const import (
    DOMAIN,
    CONF_TYDOM_PASSWORD,
    CONF_ZONES_HOME,
    CONF_ZONES_AWAY,
    CONF_ZONES_NIGHT,
    CONF_REFRESH_INTERVAL,
    CONF_ENTITY_MODE,
    ENTITY_MODE_ALL,
    LOGGER,
)
from .device_removal import can_remove_device
from .entity_profile import EntityProfile
from .ha_entities import ASSOCIATION_COMMAND, IDENTIFY_COMMAND, start_command
from .hub import (
    remove_product_association,
    start_product_association,
)
from .schedule import async_register_schedule_service

# Config schema for hassfest validation
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# List of platforms to support. There should be a matching .py file for each,
# eg <cover.py> and <sensor.py>
PLATFORMS: list[str] = [
    # Platform.ALARM_CONTROL_PANEL,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.SENSOR,
    Platform.LOCK,
    Platform.LIGHT,
    Platform.UPDATE,
    Platform.ALARM_CONTROL_PANEL,
    Platform.WEATHER,
    Platform.BINARY_SENSOR,
    Platform.SCENE,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.TEXT,
    Platform.EVENT,
]

ASSOCIATION_GUIDE_FRONTEND_URL = f"/{DOMAIN}/frontend/association-guide.js"
ASSOCIATION_GUIDE_FRONTEND_PATH = (
    Path(__file__).parent / "frontend" / "association-guide.js"
)
# The mobile companion app can keep an older frontend asset in its WebView
# cache even after the custom integration has been updated.  Give each script
# revision its own URL so a fresh frontend bootstrap cannot reuse that asset.
ASSOCIATION_GUIDE_FRONTEND_VERSION = sha256(
    ASSOCIATION_GUIDE_FRONTEND_PATH.read_bytes()
).hexdigest()[:12]
ASSOCIATION_GUIDE_FRONTEND_RESOURCE_URL = (
    f"{ASSOCIATION_GUIDE_FRONTEND_URL}?v={ASSOCIATION_GUIDE_FRONTEND_VERSION}"
)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Delta Dore Tydom integration."""

    async_register_schedule_service(hass)
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                ASSOCIATION_GUIDE_FRONTEND_URL,
                str(ASSOCIATION_GUIDE_FRONTEND_PATH),
                cache_headers=False,
            )
        ]
    )
    add_extra_js_url(hass, ASSOCIATION_GUIDE_FRONTEND_RESOURCE_URL)

    def get_tydom_device(entity_id: str):
        """Return the TYDOM device represented by an integration entity."""
        for tydom_hub in hass.data.get(DOMAIN, {}).values():
            ha_device = getattr(tydom_hub, "ha_devices", {}).get(entity_id)
            device = getattr(ha_device, "_device", None)
            if device is not None:
                return device
        return None

    def get_tydom_device_from_target(call):
        """Resolve exactly one TYDOM product from an entity or device target."""
        entity_ids = call.data.get("entity_id", [])
        device_ids = call.data.get("device_id", [])
        if isinstance(entity_ids, str):
            entity_ids = [entity_ids]
        if isinstance(device_ids, str):
            device_ids = [device_ids]

        devices = {}
        for entity_id in entity_ids:
            device = get_tydom_device(entity_id)
            if device is not None:
                devices[id(device)] = device

        if device_ids:
            from homeassistant.helpers import device_registry as dr

            device_registry = dr.async_get(hass)
            for registry_device_id in device_ids:
                device_entry = device_registry.async_get(registry_device_id)
                if device_entry is None:
                    continue
                for domain, product_id in device_entry.identifiers:
                    if domain != DOMAIN:
                        continue
                    for tydom_hub in hass.data.get(DOMAIN, {}).values():
                        device = getattr(tydom_hub, "devices", {}).get(str(product_id))
                        if device is not None:
                            devices[id(device)] = device

        if len(devices) != 1:
            raise HomeAssistantError(
                "This action requires exactly one TYDOM product entity or device"
            )
        return next(iter(devices.values()))

    def get_tydom_hub(entity_id: str):
        """Return the configured gateway owning an integration entity."""
        for tydom_hub in hass.data.get(DOMAIN, {}).values():
            if entity_id in getattr(tydom_hub, "ha_devices", {}):
                return tydom_hub
        return None

    def get_target_hub(call):
        """Resolve a gateway from a config entry, or one of its entities."""
        entry_id = call.data.get("config_entry_id")
        if entry_id:
            tydom_hub = hass.data.get(DOMAIN, {}).get(entry_id)
            if tydom_hub is None:
                raise HomeAssistantError(f"TYDOM config entry {entry_id} was not found")
            return tydom_hub
        entity_ids = call.data.get("entity_id", [])
        if isinstance(entity_ids, str):
            entity_ids = [entity_ids]
        for entity_id in entity_ids:
            tydom_hub = get_tydom_hub(entity_id)
            if tydom_hub is not None:
                return tydom_hub
        device = get_tydom_device_from_target(call)
        for tydom_hub in hass.data.get(DOMAIN, {}).values():
            if device in getattr(tydom_hub, "devices", {}).values():
                return tydom_hub
        raise HomeAssistantError(
            "Product association requires one TYDOM entity, device, or config_entry_id"
        )

    async def handle_device_command(call, command: str) -> None:
        """Run an association-related command on one supported entity."""
        device = get_tydom_device_from_target(call)

        try:
            await start_command(device, command)
        except ValueError as err:
            raise HomeAssistantError(
                f"Cannot run {command} for {device.device_id}: {err}"
            ) from err

        LOGGER.info("Started %s for TYDOM device %s", command, device.device_id)

    async def handle_start_device_association(call) -> None:
        """Start association mode on a compatible TYDOM device."""
        await handle_device_command(call, ASSOCIATION_COMMAND)

    async def handle_identify_device(call) -> None:
        """Physically identify a compatible TYDOM device."""
        await handle_device_command(call, IDENTIFY_COMMAND)

    async def handle_start_product_association(call) -> dict[str, str | int]:
        """Start generic product association on a configured gateway."""
        tydom_hub = get_target_hub(call)
        profile = call.data.get("profile")
        if not profile:
            raise HomeAssistantError("Product association requires a profile")
        network = call.data.get("network")
        try:
            payload = await start_product_association(tydom_hub, profile, network)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        LOGGER.info(
            "Started product association on TYDOM config entry %s: %s",
            tydom_hub._entry.entry_id,
            payload,
        )
        return {"payload": payload}

    async def handle_remove_product_association(call) -> None:
        """Remove an associated product from its gateway after confirmation."""
        if not call.data.get("confirm"):
            raise HomeAssistantError(
                "Set confirm: true to remove the product from the TYDOM gateway"
            )
        device = get_tydom_device_from_target(call)
        try:
            await remove_product_association(device)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        LOGGER.warning("Removed TYDOM product %s from its gateway", device.device_id)

    hass.services.async_register(
        DOMAIN, "start_device_association", handle_start_device_association
    )
    hass.services.async_register(DOMAIN, "identify_device", handle_identify_device)
    hass.services.async_register(
        DOMAIN, "start_product_association", handle_start_product_association
    )
    hass.services.async_register(
        DOMAIN, "remove_product_association", handle_remove_product_association
    )

    # Enregistrer le service de rechargement une seule fois
    async def handle_reload_devices(call):
        """Handle reload_devices service call."""
        if DOMAIN not in hass.data or not hass.data[DOMAIN]:
            LOGGER.warning("Aucune entrée de configuration Tydom trouvée")
            return

        # Recharger toutes les entrées configurées
        LOGGER.info("Démarrage du rechargement de tous les appareils Tydom")
        for entry_id, tydom_hub in hass.data[DOMAIN].items():
            LOGGER.info("Rechargement de l'entrée de configuration: %s", entry_id)
            await tydom_hub.reload_devices()

    hass.services.async_register(DOMAIN, "reload_devices", handle_reload_devices)

    # Register service for activating scenarios on groups
    async def handle_activate_group_scenario(call):
        """Handle activate_group_scenario service call."""
        entity_id = call.data.get("entity_id")
        scenario_id = call.data.get("scenario_id")

        if not entity_id or not scenario_id:
            LOGGER.error("activate_group_scenario requires entity_id and scenario_id")
            return

        # Get the entity
        from homeassistant.helpers import entity_registry as er

        entity_registry = er.async_get(hass)
        entity_entry = entity_registry.async_get(entity_id)

        if not entity_entry:
            LOGGER.error("Entity %s not found", entity_id)
            return

        # Get the hub
        if DOMAIN not in hass.data or not hass.data[DOMAIN]:
            LOGGER.error("No Tydom hub found")
            return

        # Find the entity in the hub
        for _entry_id, tydom_hub in hass.data[DOMAIN].items():
            if entity_id in tydom_hub.ha_devices:
                ha_device = tydom_hub.ha_devices[entity_id]
                if hasattr(ha_device, "async_activate_scenario"):
                    await ha_device.async_activate_scenario(scenario_id)
                    LOGGER.info(
                        "Activated scenario %s on group %s", scenario_id, entity_id
                    )
                    return

        LOGGER.error("Group entity %s not found in any hub", entity_id)

    hass.services.async_register(
        DOMAIN, "activate_group_scenario", handle_activate_group_scenario
    )

    # Register service for creating/updating Tydom scenes
    async def handle_create_scene(call):
        """Handle create_scene service call."""
        entity_id = call.data.get("entity_id")
        entities = call.data.get("entities", {})

        if not entity_id:
            LOGGER.error("create_scene requires entity_id")
            return

        # Get the entity
        from homeassistant.helpers import entity_registry as er

        entity_registry = er.async_get(hass)
        entity_entry = entity_registry.async_get(entity_id)

        if not entity_entry:
            LOGGER.error("Entity %s not found", entity_id)
            return

        # Check if it's a scene entity from this integration
        if entity_entry.platform != DOMAIN or entity_entry.domain != "scene":
            LOGGER.error("Entity %s is not a Tydom scene", entity_id)
            return

        # Get the hub
        if DOMAIN not in hass.data or not hass.data[DOMAIN]:
            LOGGER.error("No Tydom hub found")
            return

        # Find the entity in the hub
        for _entry_id, tydom_hub in hass.data[DOMAIN].items():
            if entity_id in tydom_hub.ha_devices:
                ha_device = tydom_hub.ha_devices[entity_id]
                if hasattr(ha_device, "async_create"):
                    await ha_device.async_create(entities=entities)
                    LOGGER.info(
                        "Scene %s created/updated with %d entities",
                        entity_id,
                        len(entities),
                    )
                    return

        LOGGER.error("Scene entity %s not found in any hub", entity_id)

    hass.services.async_register(DOMAIN, "create_scene", handle_create_scene)

    # Register service for controlling groups
    async def handle_control_group(call):
        """Handle control_group service call."""
        from homeassistant.const import ATTR_ENTITY_ID
        from homeassistant.helpers import entity_registry as er

        entity_id = call.data.get(ATTR_ENTITY_ID)
        action = call.data.get("action")
        position = call.data.get("position")

        if not entity_id or not action:
            LOGGER.error("control_group requires entity_id and action")
            return

        # Get the entity
        entity_registry = er.async_get(hass)
        entity_entry = entity_registry.async_get(entity_id)

        if not entity_entry:
            LOGGER.error("Entity %s not found", entity_id)
            return

        # Get the hub
        if DOMAIN not in hass.data or not hass.data[DOMAIN]:
            LOGGER.error("No Tydom hub found")
            return

        # Find the entity in the hub
        for _entry_id, tydom_hub in hass.data[DOMAIN].items():
            if hasattr(tydom_hub, "ha_devices") and entity_id in tydom_hub.ha_devices:
                ha_device = tydom_hub.ha_devices[entity_id]
                if hasattr(ha_device, "_device") and hasattr(
                    ha_device._device, "group_id"
                ):
                    # It's a HAGroup entity
                    try:
                        if action == "turn_on":
                            if hasattr(ha_device, "async_turn_on"):
                                await ha_device.async_turn_on()
                        elif action == "turn_off":
                            if hasattr(ha_device, "async_turn_off"):
                                await ha_device.async_turn_off()
                        elif action == "open":
                            if hasattr(ha_device, "async_open_cover"):
                                await ha_device.async_open_cover()
                        elif action == "close":
                            if hasattr(ha_device, "async_close_cover"):
                                await ha_device.async_close_cover()
                        elif action == "stop":
                            if hasattr(ha_device, "async_stop_cover"):
                                await ha_device.async_stop_cover()
                        elif action == "set_position":
                            if hasattr(ha_device, "async_set_cover_position"):
                                if position is None:
                                    LOGGER.error(
                                        "position is required for set_position action"
                                    )
                                    return
                                await ha_device.async_set_cover_position(
                                    position=position
                                )
                        else:
                            LOGGER.error("Unknown action: %s", action)
                            return
                        LOGGER.info("Action %s executed on group %s", action, entity_id)
                        return
                    except Exception as e:
                        LOGGER.error(
                            "Error executing action %s on group %s: %s",
                            action,
                            entity_id,
                            e,
                            exc_info=True,
                        )
                        return

        LOGGER.error("Group entity %s not found in any hub", entity_id)

    hass.services.async_register(DOMAIN, "control_group", handle_control_group)

    # Register service for getting group devices
    async def handle_get_group_devices(call):
        """Handle get_group_devices service call."""
        from homeassistant.const import ATTR_ENTITY_ID
        from homeassistant.helpers import entity_registry as er

        entity_id = call.data.get(ATTR_ENTITY_ID)

        if not entity_id:
            LOGGER.error("get_group_devices requires entity_id")
            return

        # Get the entity
        entity_registry = er.async_get(hass)
        entity_entry = entity_registry.async_get(entity_id)

        if not entity_entry:
            LOGGER.error("Entity %s not found", entity_id)
            return

        # Get the hub
        if DOMAIN not in hass.data or not hass.data[DOMAIN]:
            LOGGER.error("No Tydom hub found")
            return

        # Find the entity in the hub
        for _entry_id, tydom_hub in hass.data[DOMAIN].items():
            if hasattr(tydom_hub, "ha_devices") and entity_id in tydom_hub.ha_devices:
                ha_device = tydom_hub.ha_devices[entity_id]
                if hasattr(ha_device, "_device") and hasattr(
                    ha_device._device, "group_id"
                ):
                    # It's a HAGroup entity
                    group_device = ha_device._device
                    devices_info = []

                    # Get device names from hub
                    if hasattr(tydom_hub, "devices"):
                        for device_id in group_device.device_ids:
                            device = tydom_hub.devices.get(device_id)
                            if device:
                                device_name = (
                                    getattr(device, "device_name", None)
                                    or f"Device {device_id}"
                                )
                                device_type = getattr(device, "device_type", "unknown")
                                devices_info.append(
                                    {
                                        "device_id": device_id,
                                        "name": device_name,
                                        "type": device_type,
                                    }
                                )

                    LOGGER.info(
                        "Group %s contains %d devices", entity_id, len(devices_info)
                    )
                    return {"devices": devices_info}

        LOGGER.error("Group entity %s not found in any hub", entity_id)
        return {"devices": []}

    hass.services.async_register(DOMAIN, "get_group_devices", handle_get_group_devices)

    # Panel and API routes removed - no longer needed

    return True


async def _teardown_hub(
    hass: HomeAssistant, entry: ConfigEntry, tydom_hub: hub.Hub
) -> None:
    """Stop the hub and remove it from hass.data when it is still registered."""
    await tydom_hub.async_shutdown()
    if hass.data.get(DOMAIN, {}).get(entry.entry_id) is tydom_hub:
        hass.data[DOMAIN].pop(entry.entry_id, None)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old entries.

    1.2: the Delta Dore account password is no longer stored. It is only
    needed to fetch the gateway password, which is what the integration
    uses; reconfiguring the entry asks for it again.
    """
    if entry.version > 1:
        return False
    if entry.version == 1 and entry.minor_version < 2:
        data = {k: v for k, v in entry.data.items() if k != CONF_PASSWORD}
        hass.config_entries.async_update_entry(entry, data=data, minor_version=2)
        LOGGER.debug("Removed the stored Delta Dore account password")
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Delta Dore Tydom from a config entry."""

    entry.async_on_unload(entry.add_update_listener(update_listener))
    # Store an instance of the "connecting" class that does the work of speaking
    # with your actual devices.
    zone_home = entry.data.get(CONF_ZONES_HOME) or ""
    zone_away = entry.data.get(CONF_ZONES_AWAY) or ""
    zone_night = entry.data.get(CONF_ZONES_NIGHT) or ""

    pin = entry.data.get(CONF_PIN) or ""

    refresh_interval = "30"
    if CONF_REFRESH_INTERVAL in entry.data:
        refresh_interval = entry.data[CONF_REFRESH_INTERVAL]

    existing_hub = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if existing_hub is not None:
        await existing_hub.async_shutdown()

    tydom_hub = hub.Hub(
        hass,
        entry,
        entry.data[CONF_HOST],
        entry.data[CONF_MAC],
        entry.data[CONF_TYDOM_PASSWORD],
        refresh_interval,
        str(zone_home),
        str(zone_away),
        str(zone_night),
        str(pin),
    )
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = tydom_hub

    try:
        connection = await tydom_hub.connect()
        entry.async_create_background_task(
            target=tydom_hub.setup(connection), hass=hass, name="Tydom"
        )
        entry.async_create_background_task(
            target=tydom_hub.ping(), hass=hass, name="Tydom ping"
        )
        entry.async_create_background_task(
            target=tydom_hub.watch_connection(), hass=hass, name="Tydom watchdog"
        )
        entry.async_create_background_task(
            target=tydom_hub.refresh_all(),
            hass=hass,
            name="Tydom refresh all metadata and data",
        )
        entry.async_create_background_task(
            target=tydom_hub.refresh_data_1s(), hass=hass, name="Tydom refresh data 1s"
        )
        entry.async_create_background_task(
            target=tydom_hub.refresh_data(), hass=hass, name="Tydom refresh data"
        )
        entry.async_create_background_task(
            target=tydom_hub.refresh_cdata(),
            hass=hass,
            name="Tydom refresh cdata",
        )

    except asyncio.CancelledError:
        await _teardown_hub(hass, entry, tydom_hub)
        raise
    except Exception as err:
        await _teardown_hub(hass, entry, tydom_hub)
        raise ConfigEntryNotReady from err

    # This creates each HA object for each platform your device requires.
    # It's done by calling the `async_setup_entry` function in each platform module.
    tydom_hub.entity_profile = EntityProfile(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    # This is called when an entry/configured device is to be removed. The class
    # needs to unload itself, and remove callbacks. See the classes for further
    # details
    tydom_hub = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if tydom_hub is not None:
        await tydom_hub.async_shutdown()
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)

    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    device_entry: DeviceEntry,
) -> bool:
    """Allow the user to remove a device owned by this TYDOM config entry."""
    can_remove = can_remove_device(
        device_entry,
        config_entry.entry_id,
    )

    if can_remove:
        LOGGER.info(
            "Allowing user-requested removal of TYDOM device registry entry %s; "
            "it may be rediscovered if the gateway still advertises it",
            device_entry.id,
        )
    else:
        LOGGER.warning(
            "Refusing removal of device registry entry %s because it is not "
            "owned by this TYDOM config entry",
            device_entry.id,
        )

    return can_remove


async def update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Update listener."""
    tydom_hub = hass.data[DOMAIN][entry.entry_id]
    tydom_hub.update_config(
        entry.data[CONF_REFRESH_INTERVAL],
        entry.data[CONF_ZONES_HOME],
        entry.data[CONF_ZONES_AWAY],
        entry.data[CONF_ZONES_NIGHT],
        str(entry.data.get(CONF_PIN) or ""),
    )
    tydom_hub.entity_profile.async_set_mode(
        entry.data.get(CONF_ENTITY_MODE, ENTITY_MODE_ALL)
    )
