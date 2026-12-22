"""Tydom message parsing."""

import asyncio
import contextlib
import copy
import inspect
import json
import re
import time
from dataclasses import dataclass
from functools import partial
from http.client import HTTPMessage, LineTooLong
from http.client import HTTPResponse as CoreHTTPResponse
from io import BytesIO
from typing import TYPE_CHECKING, Any, TypedDict, cast

from ..const import LOGGER
from .tydom_devices import (
    Tydom,
    TydomAlarm,
    TydomBoiler,
    TydomDevice,
    TydomDoor,
    TydomEnergy,
    TydomGarage,
    TydomGate,
    TydomGroup,
    TydomInterrupter,
    TydomLight,
    TydomSwitch,
    TydomPlug,
    TydomRemoteControl,
    TydomShutter,
    TydomSmoke,
    TydomWindow,
    TydomWeather,
    TydomWater,
    TydomThermo,
    TydomSun,
    TydomScene,
    is_binary_tyxia_receiver_profile,
    is_physical_tywell_control_profile,
    is_tywell_control_type,
    resolve_device_model,
)


def _sanitize_uri(uri: str) -> str:
    """Redact credentials carried by legacy TYDOM query parameters."""
    return re.sub(
        r"([?&](?:password|pwd|passwd|token|access_token)=)[^&\s]*",
        r"\1***",
        uri,
        flags=re.IGNORECASE,
    )


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .tydom_client import TydomClient

_MAX_REPLIES_SIZE = 5
"""Maximal number of replies to keep track of."""

_ENDPOINT_WARNING_MILESTONES = {1, 10, 100, 1000}
"""Per-session endpoint issue counts which remain visible as warnings."""

_CLIMATE_META_KEYS = frozenset({"heatSetpoint", "coolSetpoint", "thermicLevel"})
"""Thermostat-only endpoint metadata keys that cannot describe a conso endpoint."""

_OPTIONAL_PATHS = frozenset(
    {"/moments/file", "/scenarios/file", "/home/hvac/data", "/home/absence"}
)
"""Feature endpoints absent from some older TYDOM gateway firmware."""

_HISTO_END_INDEX = 255
"""Index value (0xFF) of the sentinel element closing an histo reply stream.

Some firmwares never send an EOR flag; they mark the end of the enumeration
with a last element carrying index 255 and invalid event data instead.
"""

_ENERGY_INSTANT_DIVISORS = {
    "ELEC_A": 100,
    "ELEC_W": 1,
}
"""Divisors used by TYDOM for supported instantaneous measurements."""


def _is_hvac_radiator_profile(metadata: Any) -> bool:
    """Recognise the reported writable X3D radiator profile conservatively.

    The generic ``hvac`` usage is also used by other products. Only promote
    endpoints with the observed setpoint, mode and override capabilities from
    /devices/meta. Command metadata from /devices/cmeta is a different protocol
    and must not be treated as permission to write /devices/data.
    """
    if not isinstance(metadata, dict):
        return False

    def supports(name: str, permissions: str, values: set[str] | None = None) -> bool:
        entry = metadata.get(name)
        if not isinstance(entry, dict):
            return False
        permission = entry.get("permission")
        if not isinstance(permission, str) or not set(permissions).issubset(permission):
            return False
        if values is None:
            return True
        advertised = entry.get("enum_values")
        return (
            isinstance(advertised, list)
            and all(isinstance(value, str) for value in advertised)
            and values.issubset(advertised)
        )

    return (
        supports("heatSetpoint", "rw")
        and supports("setpoint", "rw")
        and supports("overrideSetpoint", "rw")
        and supports("localMode", "rw", {"NORMAL", "STOP", "ANTI_FROST", "ABSENCE"})
        and supports("useMode", "rw", {"SCHED", "OVERRIDE", "MANUAL"})
        and supports("thermicLevel", "rw", {"STOP", "ANTI_FROST"})
        and supports("overrideThermicLevel", "rw", {"STOP", "ANTI_FROST"})
        and supports("comfortMode", "w", {"STOP", "HEATING"})
        and supports("authorization", "r", {"STOP", "HEATING"})
    )


def _parse_energy_cdata_element(
    element: Any, *, allow_legacy_histo: bool = False
) -> dict[str, int | float]:
    """Extract sensor values from one successful energy cdata element.

    Older TYDOM firmware exposes consumption readings through generic
    ``dest``/``counter`` or ``period``/uppercase-value shapes. Keep accepting
    those shapes. ``energyHisto`` is only interpreted this way when cmeta
    identifies a legacy endpoint without the current energy commands; modern
    replies contain history samples rather than live sensor readings.
    """
    if not isinstance(element, dict) or element.get("status", "OK") != "OK":
        return {}

    name = element.get("name")
    parameters = element.get("parameters")
    values = element.get("values")
    if not isinstance(parameters, dict) or not isinstance(values, dict):
        return {}

    if name == "energyIndex":
        destination = parameters.get("dest")
        counter = values.get("counter")
        if isinstance(destination, str) and destination.startswith("TEMP_"):
            return {}
        if (
            isinstance(destination, str)
            and isinstance(counter, (int, float))
            and not isinstance(counter, bool)
        ):
            return {f"{name}_{destination}": counter}

    if name == "energyInstant":
        unit = parameters.get("unit")
        measure = values.get("measure")
        if (
            isinstance(unit, str)
            and unit in _ENERGY_INSTANT_DIVISORS
            and isinstance(measure, (int, float))
            and not isinstance(measure, bool)
        ):
            return {f"{name}_{unit}": measure / _ENERGY_INSTANT_DIVISORS[unit]}

    if name == "energyDistrib":
        return {
            f"{name}_{key}": value
            for key, value in values.items()
            if isinstance(key, str)
            and key.isupper()
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        }

    if name == "energyHisto" and not allow_legacy_histo:
        return {}

    destination = parameters.get("dest")
    counter = values.get("counter")
    if (
        isinstance(name, str)
        and name
        and isinstance(destination, str)
        and not destination.startswith("TEMP_")
        and isinstance(counter, (int, float))
        and not isinstance(counter, bool)
    ):
        return {f"{name}_{destination}": counter}

    if parameters.get("period") is not None and isinstance(name, str) and name:
        return {
            f"{name}_{key}": value
            for key, value in values.items()
            if isinstance(key, str)
            and key.isupper()
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        }

    return {}


_EMPTY_CDATA_EOR_GRACE = 0.1
"""Seconds to wait for TYXAL data sent just after an early empty EOR."""


def _is_tyxia_4910_other(uid: str) -> bool:
    """Identify a binary TYXIA 4910 configured under the TYDOM 'others' usage."""
    if str(device_tutorial_id.get(uid, "")).lower() != "9_tyxia_modulaire_serie4900":
        return False
    return is_binary_tyxia_receiver_profile(device_metadata.get(uid))


def _is_unconfigured_x3d_remote(uid: str, endpoint: dict[str, Any]) -> bool:
    """Return whether an endpoint is a radio remote without TYDOM config data.

    A freshly discovered X3D remote is not returned in ``/configs/file`` on
    some TYDOM gateways. Its metadata is nevertheless distinctive: the only
    usable state is an action with REMOTE validity. Keeping it visible allows
    the user to receive button events and to remove the radio association from
    Home Assistant.
    """
    action_metadata = device_metadata.get(uid, {}).get("action", {})
    if action_metadata.get("validity") != "REMOTE":
        return False

    data = endpoint.get("data", [])
    return any(
        item.get("name") == "action" and item.get("validity") == "upToDate"
        for item in data
        if isinstance(item, dict)
    )


def _has_configured_remote_button(device_id: str | int) -> bool:
    """Return whether one button of this physical remote is configured.

    TYDOM continues to report every radio endpoint of a remote after a single
    button is removed from ``/configs/file``. Those endpoints must not become
    a second generic unconfigured remote: configured sibling buttons already
    represent the physical product.
    """
    physical_device_id = str(device_id)
    return any(
        str(config.get("device_id")) == physical_device_id
        and config.get("usage") == "remoteControl"
        for config in endpoint_config.values()
    )


def _has_configured_interrupter_button(device_id: str | int) -> bool:
    """Return whether one button of this physical wall switch is configured."""
    physical_device_id = str(device_id)
    return any(
        str(config.get("device_id")) == physical_device_id
        for config in interrupter_endpoint_config.values()
    )


def _has_current_action(endpoint: dict[str, Any]) -> bool:
    """Return whether an endpoint currently exposes a usable radio action."""
    return any(
        item.get("name") == "action" and item.get("validity") == "upToDate"
        for item in endpoint.get("data", [])
        if isinstance(item, dict)
    )


def _action_from_endpoint(endpoint: dict[str, Any]) -> str:
    """Extract the non-idle action emitted by a newly discovered endpoint."""
    return next(
        (
            str(item.get("value"))
            for item in endpoint.get("data", [])
            if isinstance(item, dict)
            and item.get("name") == "action"
            and item.get("value") != "IDLE"
        ),
        "TOGGLE",
    )


def _sibling_info(
    info_by_endpoint: dict[str, dict[str, Any]], device_id: str | int
) -> dict[str, Any]:
    """Copy physical-product information from any configured sibling endpoint."""
    physical_device_id = str(device_id)
    return next(
        (
            info.copy()
            for info in info_by_endpoint.values()
            if str(info.get("physical_device_id")) == physical_device_id
        ),
        {},
    )


def _unconfigured_x3d_product(
    endpoint: dict[str, Any], device_id: str | int
) -> tuple[str, str] | None:
    """Return a safe fallback type/name for a newly discovered X3D product.

    Some older gateways announce a successful product association through
    ``POST /devices/access`` before, or instead of, adding the product to
    ``/configs/file``. The access event contains the radio profile, which is
    enough to expose the two non-ambiguous products currently supported here.
    A previously associated Tywatt has no later access event, but its
    ``energyIndexHeatGas`` state is likewise unambiguous. Persisting the
    inferred mapping lets the following ``/devices/meta`` and ``/devices/data``
    events create the normal HA entities.
    """
    access = endpoint.get("access")
    profiles = {
        "meter": ("conso", f"X3D meter {device_id}"),
        "temperature": ("sensorThermo", f"X3D temperature sensor {device_id}"),
    }
    if isinstance(access, dict) and access.get("protocol") == "X3D":
        return profiles.get(access.get("profile"))

    data_names = {
        item.get("name")
        for item in endpoint.get("data", [])
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    if "energyIndexHeatGas" in data_names:
        return profiles["meter"]
    return None


# Device dict for parsing
device_name = {}
device_endpoint = {}
device_type = {}
device_metadata = {}
device_command_metadata = {}
device_tutorial_id = {}
interrupter_endpoint_config = {}
interrupter_info = {}
scenario_metadata = {}  # Store scenario metadata from /configs/file
groups_metadata = {}  # Store group metadata from /configs/file: {group_id: {"usage": "light", "name": "TOTAL"}}
groups_data = {}  # Store groups data: {group_id: {"devices": [device_ids], "name": group_name}}
endpoint_config = {}  # Store endpoint-specific configuration from /configs/file
remote_control_info = {}  # Store physical remote and button details by endpoint UID
# Configuration endpoint ownership and file snapshots are scoped to a gateway.
# The entity lookup maps remain keyed by TYDOM endpoint UID for compatibility.
_configured_endpoint_data_by_gateway: dict[str, dict[str, dict[str, Any]]] = {}
_removed_configured_radio_endpoint_uids_by_gateway: dict[str, set[str]] = {}
groups_file_data: dict[str, Any] | None = None

SUPPORTED_CONTROL_GROUP_USAGES = {"awning", "light", "plug", "shutter"}
TOTAL_GROUP_NAMES = {
    "awning": "All awnings",
    "light": "All lights",
    "plug": "All plugs",
    "shutter": "All shutters",
}


def _remote_control_model(tutorial_id: str) -> str:
    """Return a friendly model name from a TYDOM tutorial identifier."""
    return (
        resolve_device_model(tutorial_id, "remoteControl")
        or "Delta Dore remote control"
    )


def _infer_separately_paired_tyxia_2600() -> None:
    """Identify the two endpoint records of a separately paired TYXIA 2600."""
    configs_by_device: dict[str, list[tuple[str, dict]]] = {}
    for unique_id, config in endpoint_config.items():
        if config.get("usage") == "interrupter":
            configs_by_device.setdefault(str(config["device_id"]), []).append(
                (unique_id, config)
            )

    for endpoint_items in configs_by_device.values():
        if len(endpoint_items) != 2:
            continue
        configs = [config for _, config in endpoint_items]
        if any(config.get("tutorial_id") for config in configs):
            continue

        names = [str(config.get("name", "")) for config in configs]
        has_numbered_switch = any(
            re.fullmatch(r"Interrupteur\s+\d+", name, flags=re.IGNORECASE)
            for name in names
        )
        has_common_button = any(
            re.fullmatch(r"CG_DD_COMMON_BUTTON[AB]", name, flags=re.IGNORECASE)
            for name in names
        )
        if not (has_numbered_switch and has_common_button):
            continue

        for unique_id, config in endpoint_items:
            config["tutorial_id"] = "switch_tyxia2600"
            device_tutorial_id[unique_id] = "switch_tyxia2600"


def _refresh_remote_control_info() -> None:
    """Combine endpoint configuration with related-endpoint group metadata."""
    remote_control_info.clear()

    for unique_id, config in endpoint_config.items():
        if config.get("usage") != "remoteControl":
            continue

        physical_device_id = str(config["device_id"])
        group_id = None
        group_name = f"Remote control {physical_device_id}"
        group_tutorial_id = ""

        for candidate_id, group in groups_data.items():
            group_metadata = groups_metadata.get(candidate_id, {})
            group_usage = group.get("usage") or group_metadata.get("usage")
            if group_usage != "remoteControl":
                continue
            if physical_device_id in group.get("devices", []):
                group_id = candidate_id
                group_name = (
                    group_metadata.get("name") or group.get("name") or group_name
                )
                group_tutorial_id = str(group_metadata.get("tutorial_id", ""))
                break

        endpoint_tutorial_id = str(config.get("tutorial_id", ""))
        tutorial_id = group_tutorial_id or endpoint_tutorial_id
        remote_control_info[unique_id] = {
            "physical_device_id": physical_device_id,
            "group_id": group_id,
            "name": group_name,
            "model": _remote_control_model(tutorial_id),
            "button_number": config.get("button_number"),
            "configured_action": config.get("configured_action", "TOGGLE"),
        }


@dataclass(frozen=True)
class AreaDeviceReference:
    """Identify a device endpoint receiving area state or telemetry."""

    uid: str
    device_id: str
    endpoint_id: str
    telemetry_only: bool = False


_AREA_CONTROL_ATTRIBUTES = {
    "authorization",
    "setpoint",
    "heatSetpoint",
    "coolSetpoint",
}

_AREA_TELEMETRY_ATTRIBUTES = {
    "hygroIn",
    "anticipcoeff",
    "anticpcoeff",
}


def _is_physical_tywell_control_endpoint(
    uid: str, metadata: dict | None, data: dict | None
) -> bool:
    """Return whether an unlinked endpoint exposes physical Tywell controls.

    Some installations advertise the wall controller itself as
    ``re2020ControlBoiler`` without linking it to an area. Prefer Delta Dore's
    explicit tutorial identifier, then fall back to controller-only
    capabilities when configuration metadata is incomplete. Orphaned thermal
    proxies must not create misleading climate entities.
    """
    return is_physical_tywell_control_profile(
        device_tutorial_id.get(uid),
        device_type.get(uid),
        metadata,
        data,
    )


def _area_metadata_score(metadata: dict) -> int:
    """Measure how much writable HVAC information metadata contains."""
    return sum(attribute in metadata for attribute in _AREA_CONTROL_ATTRIBUTES)


def _area_control_metadata(parsed: list[dict]) -> dict[str, dict]:
    """Return the strongest writable HVAC metadata found for each area."""
    controls: dict[str, tuple[int, dict]] = {}
    for raw_device in parsed:
        device_id = raw_device.get("id")
        for endpoint in raw_device.get("endpoints", []):
            endpoint_id = endpoint.get("id")
            link = endpoint.get("link")
            if (
                device_id is None
                or endpoint_id is None
                or not isinstance(link, dict)
                or link.get("type") != "area"
                or link.get("id") is None
            ):
                continue

            uid = f"{endpoint_id}_{device_id}"
            metadata = device_metadata.get(uid, {})
            score = _area_metadata_score(metadata)
            area_id = str(link["id"])
            if score > controls.get(area_id, (-1, {}))[0]:
                controls[area_id] = (score, metadata)

    return {area_id: metadata for area_id, (_, metadata) in controls.items()}


class Reply(TypedDict):
    """cdata request reply."""

    transaction_id: str
    """Transaction ID."""
    events: list[dict]
    """Raw reply events."""
    done: bool
    """Whether all reply events have been received or not."""


def _interrupter_model(tutorial_id: str) -> str:
    """Return a friendly wall-switch model from its tutorial identifier."""
    if tutorial_id.startswith("switch_tyxia2310"):
        return "TYXIA 2310"
    if tutorial_id.startswith("switch_tyxia2600"):
        return "TYXIA 2600"
    if tutorial_id.startswith("switch_tyxia2700"):
        return "TYXIA 2700"
    return "Delta Dore wall switch"


def _is_ungrouped_tyxia_2600(endpoint_configs: list[dict]) -> bool:
    """Recognise a TYXIA 2600 whose two outputs were paired separately."""
    if len(endpoint_configs) != 2:
        return False

    names = [str(config.get("name", "")) for config in endpoint_configs]
    return any(
        re.fullmatch(r"Interrupteur\s+\d+", name, flags=re.IGNORECASE) for name in names
    ) and any(
        re.fullmatch(r"CG_DD_COMMON_BUTTON[AB]", name, flags=re.IGNORECASE)
        for name in names
    )


def _refresh_interrupter_info() -> None:
    """Combine button endpoint configuration with its physical device group."""
    interrupter_info.clear()

    configs_by_device: dict[str, list[tuple[str, dict]]] = {}
    for unique_id, config in interrupter_endpoint_config.items():
        configs_by_device.setdefault(str(config["device_id"]), []).append(
            (unique_id, config)
        )

    for physical_device_id, endpoint_items in configs_by_device.items():
        endpoint_configs = [config for _, config in endpoint_items]
        group_id = None
        friendly_names = [
            str(config.get("name", ""))
            for config in endpoint_configs
            if config.get("name")
            and not re.fullmatch(
                r"CG_DD_COMMON_BUTTON[A-Z0-9]+",
                str(config["name"]),
                flags=re.IGNORECASE,
            )
        ]
        group_name = friendly_names[0] if friendly_names else "Wall switch"
        group_tutorial_id = ""

        for candidate_id, group in groups_data.items():
            group_metadata = groups_metadata.get(candidate_id, {})
            group_usage = group.get("usage") or group_metadata.get("usage")
            if group_usage != "interrupter":
                continue
            if physical_device_id in group.get("devices", []):
                group_id = candidate_id
                group_name = (
                    group_metadata.get("name") or group.get("name") or group_name
                )
                group_tutorial_id = str(group_metadata.get("tutorial_id", ""))
                break

        if not group_tutorial_id and _is_ungrouped_tyxia_2600(endpoint_configs):
            group_tutorial_id = "switch_tyxia2600"

        assigned_buttons = {
            str(config["button"])
            for config in endpoint_configs
            if config.get("button") in {"A", "B"}
        }
        missing_buttons = {"A", "B"} - assigned_buttons
        missing_configs = [
            config for config in endpoint_configs if config.get("button") is None
        ]
        if (
            len(endpoint_configs) == 2
            and len(missing_configs) == 1
            and len(missing_buttons) == 1
        ):
            missing_configs[0]["button"] = missing_buttons.pop()

        for unique_id, config in endpoint_items:
            endpoint_tutorial_id = str(config.get("tutorial_id", ""))
            button = config.get("button")
            if button is not None:
                device_name[unique_id] = f"Button {button}"
            interrupter_info[unique_id] = {
                "physical_device_id": physical_device_id,
                "group_id": group_id,
                "name": group_name,
                "model": _interrupter_model(group_tutorial_id or endpoint_tutorial_id),
                "button": button,
                "configured_action": config.get("configured_action", "TOGGLE"),
            }


def _has_writable_comfort_mode(metadata: dict[str, Any] | None) -> bool:
    """Return whether an endpoint drives its own thermostat via comfortMode.

    A writable ``comfortMode`` register means the endpoint accepts heat/cool/
    stop commands directly and reports its own mode and setpoints. Such a
    thermostat is authoritative on its own endpoint and must not be treated as a
    passive member of the area it is grouped into. (#463, Tybox Home RF 210)
    """
    if not isinstance(metadata, dict):
        return False
    comfort_mode = metadata.get("comfortMode")
    return (
        isinstance(comfort_mode, dict)
        and "w" in comfort_mode.get("permission", "")
        and bool(comfort_mode.get("enum_values"))
    )


class MessageHandler:
    """Handle incoming Tydom messages."""

    def __init__(self, tydom_client: "TydomClient", cmd_prefix: bytes) -> None:
        """Initialize MessageHandler."""
        self.tydom_client = tydom_client
        self.cmd_prefix = cmd_prefix
        gateway_id = getattr(tydom_client, "id", None)
        self._gateway_id = str(
            gateway_id if gateway_id is not None else id(tydom_client)
        )
        self._config_file_data: dict[str, Any] | None = None
        self._removed_configured_radio_endpoint_uids = (
            _removed_configured_radio_endpoint_uids_by_gateway.setdefault(
                self._gateway_id, set()
            )
        )
        self._cdata_replies: list[Reply] = []
        self._end_reply_events: dict[str, asyncio.Event] = {}
        self._cdata_poll_events: dict[str, asyncio.Event] = {}
        # Tracked GET .../cdata requests: TYXAL acknowledges them with an empty
        # 200 before streaming the data and the EOR marker.
        self._cdata_get_transactions: set[str] = set()
        self._reply_errors: dict[str, str] = {}
        self._alarm_command_waiters: dict[
            tuple[str, str, str], list[asyncio.Future[dict[str, Any]]]
        ] = {}
        self._home_zone_state: dict[tuple[str, str], Any] = {}
        self._area_devices: dict[str, dict[str, AreaDeviceReference]] = {}
        self._area_data: dict[str, dict[str, Any]] = {}
        self._area_metadata: dict[str, dict] = {}
        self._endpoint_issue_counts: dict[tuple[Any, Any, str, Any], int] = {}

    def _record_endpoint_issue(
        self,
        device_id: Any,
        endpoint_id: Any,
        issue: str,
        detail: Any,
        name: str,
        resolution: str = "retaining the previous state",
    ) -> None:
        """Rate-limit a repeated endpoint problem while retaining diagnostics."""
        key = (device_id, endpoint_id, issue, detail)
        occurrences = self._endpoint_issue_counts.get(key, 0) + 1
        self._endpoint_issue_counts[key] = occurrences

        log = (
            LOGGER.warning
            if occurrences in _ENDPOINT_WARNING_MILESTONES
            else LOGGER.debug
        )
        log(
            "TYDOM endpoint %s: device_id=%s, endpoint_id=%s, name=%s, "
            "detail=%s, occurrences=%s; %s",
            issue,
            device_id,
            endpoint_id,
            name,
            detail,
            occurrences,
            resolution,
        )

    def get_reply(self, transaction_id: str) -> Reply | None:
        """
        Get the reply to a request.

        If the reply is incomplete, this will return None.

        Args:
            transaction_id: The transaction ID of the request.

        Returns:
            The reply or None if no reply found.

        """
        reply = None
        self._cdata_get_transactions.discard(transaction_id)

        for r in self._cdata_replies:
            if r["transaction_id"] == transaction_id:
                reply = r
                break

        if reply is not None:
            if reply["done"]:
                self._cdata_replies.remove(reply)
            else:
                LOGGER.debug(
                    "Try to get partial reply to request %s: %s",
                    transaction_id,
                    reply["events"],
                )
                reply = None

        return reply

    def remove_reply(self, transaction_id: str) -> None:
        """
        Remove a pending reply to prevent memory leaks.

        This should be called when a request times out or fails.

        Args:
            transaction_id: The transaction ID of the request to remove.

        """
        # Remove from cdata_replies
        for reply in self._cdata_replies[:]:
            if reply["transaction_id"] == transaction_id:
                self._cdata_replies.remove(reply)
                break

        # Remove from end_reply_events
        self._end_reply_events.pop(transaction_id, None)
        self._cdata_get_transactions.discard(transaction_id)
        LOGGER.debug("Removed pending reply for transaction_id: %s", transaction_id)

    def get_reply_error(self, transaction_id: str) -> str | None:
        """Return and forget a protocol error for one pending request."""
        return self._reply_errors.pop(transaction_id, None)

    def register_cdata_poll(self, transaction_id: str) -> asyncio.Event:
        """Register a waiter completed by the cdata stream's EOR marker."""
        event = asyncio.Event()
        self._cdata_poll_events[transaction_id] = event
        return event

    def complete_cdata_poll(self, transaction_id: str) -> None:
        """Complete a pending cdata poll after its stream has ended."""
        if event := self._cdata_poll_events.pop(transaction_id, None):
            event.set()

    def remove_cdata_poll(self, transaction_id: str) -> None:
        """Remove a cdata poll waiter after completion or timeout."""
        self._cdata_poll_events.pop(transaction_id, None)

    def create_alarm_command_waiter(
        self, device_id: str, endpoint_id: str, command: str
    ) -> asyncio.Future[dict[str, Any]]:
        """Wait for an asynchronous alarm command result broadcast by TYDOM."""
        key = (str(device_id), str(endpoint_id), command)
        waiter = asyncio.get_running_loop().create_future()
        self._alarm_command_waiters.setdefault(key, []).append(waiter)
        return waiter

    def remove_alarm_command_waiter(
        self,
        device_id: str,
        endpoint_id: str,
        command: str,
        waiter: asyncio.Future[dict[str, Any]],
    ) -> None:
        """Remove one alarm command waiter after completion or timeout."""
        key = (str(device_id), str(endpoint_id), command)
        waiters = self._alarm_command_waiters.get(key)
        if not waiters:
            return
        with contextlib.suppress(ValueError):
            waiters.remove(waiter)
        if not waiters:
            self._alarm_command_waiters.pop(key, None)

    def _resolve_alarm_command_waiter(
        self, device_id: str, endpoint_id: str, element: dict[str, Any]
    ) -> None:
        """Deliver a Transac-Id 0 alarm result to the command that sent it."""
        command = element.get("name")
        if not command or (element.get("values") or {}).get("result") is None:
            return
        key = (str(device_id), str(endpoint_id), command)
        waiters = self._alarm_command_waiters.get(key)
        while waiters:
            waiter = waiters.pop(0)
            if not waiter.done():
                waiter.set_result(element)
                break
        if not waiters:
            self._alarm_command_waiters.pop(key, None)

    def _complete_empty_cdata_reply(self, transaction_id: str) -> None:
        """Complete an EOR-only reply unless late TYXAL data completed it first."""
        if event := self._end_reply_events.pop(transaction_id, None):
            event.set()

    def _fail_tracked_cdata_reply(
        self,
        transaction_id: str | None,
        device_id: Any,
        endpoint: dict[str, Any],
    ) -> None:
        """Resolve a tracked cdata read whose endpoint reported an error."""
        if transaction_id in (None, "0"):
            return
        event = self._end_reply_events.get(transaction_id)
        if event is None:
            return
        self._reply_errors[transaction_id] = (
            f"endpoint {endpoint.get('id')} of device {device_id} "
            f"returned error {endpoint.get('error')}"
        )
        self.remove_reply(transaction_id)
        event.set()

    def _complete_empty_reply(self, transaction_id: str) -> None:
        """Complete a tracked request acknowledged without a response body."""
        event = self._end_reply_events.pop(transaction_id, None)
        if event is None:
            return

        self._cdata_replies.insert(
            0,
            Reply(transaction_id=transaction_id, events=[], done=True),
        )
        if len(self._cdata_replies) > _MAX_REPLIES_SIZE:
            self._cdata_replies.pop()
        event.set()

    async def route_response(self, bytes_str: bytes) -> list["TydomDevice"] | None:
        """
        Identify message type and dispatch the result.

        Args:
            bytes_str: Incoming message

        """
        if bytes_str is None:
            return None

        incoming = None
        stripped_msg = bytes_str.strip(self.cmd_prefix)

        try:
            status = None
            if stripped_msg.startswith(b"HTTP/"):
                parsed_message = _parse_response(stripped_msg)
                # Find Uri-Origin in header if available
                uri_origin = parsed_message.headers.get("Uri-Origin", "")
                status = parsed_message.status

            else:
                parsed_message = parse_request(stripped_msg)
                uri_origin = parsed_message.path
            transaction_id = parsed_message.headers.get("Transac-Id")

            if status is not None and status >= 400:
                if transaction_id:
                    self.complete_cdata_poll(transaction_id)
                if status == 404 and uri_origin in _OPTIONAL_PATHS:
                    self.tydom_client.mark_optional_path_unsupported(uri_origin)
                    LOGGER.debug(
                        "TYDOM gateway does not support optional endpoint %s",
                        uri_origin,
                    )
                    return None
                # The box rejected the request; surface the error body (an
                # HTML page naming the cause) instead of dropping it in the
                # html no-op, and resolve any pending reply right away
                # instead of letting it time out.
                LOGGER.warning(
                    "Request '%s' (%s) rejected with HTTP status %s: %s",
                    transaction_id,
                    _sanitize_uri(uri_origin),
                    status,
                    (parsed_message.body or b"")[:500],
                )
                if transaction_id and transaction_id in self._end_reply_events:
                    detail = (parsed_message.body or b"").decode(
                        "utf-8", errors="replace"
                    )
                    self._reply_errors[transaction_id] = (
                        f"HTTP {status}: {re.sub(r'<[^>]+>', ' ', detail).strip()}"
                    )
                    event = self._end_reply_events.get(transaction_id)
                    self.remove_reply(transaction_id)
                    if event is not None:
                        event.set()
                return None

            if status is not None and not parsed_message.body:
                # Successful GET/PUT requests can be acknowledged with an empty
                # body while the updated state arrives in a separate push. This
                # also happens for requests using the gateway's reserved
                # transaction id "0", which are not tracked as pending replies.
                # A ping is itself completed by this empty 200 response, so it
                # must still reach the liveness bookkeeping even though there is
                # no body to parse.
                if uri_origin == "/ping":
                    self.tydom_client.receive_pong()
                LOGGER.debug(
                    "Empty acknowledgment received for request '%s' (%s).",
                    transaction_id,
                    uri_origin,
                )
                if transaction_id in self._cdata_get_transactions:
                    # The cdata payload and its EOR follow this acknowledgment.
                    return None
                if transaction_id:
                    self._complete_empty_reply(transaction_id)
                return None

            try:
                devices = await self.parse_response(
                    parsed_message.body,
                    uri_origin,
                    parsed_message.headers.get("content-type"),
                    transaction_id=transaction_id if transaction_id else None,
                )
                # Most configuration endpoints respond with one JSON document,
                # not with cdata.  Preserve that document for callers which
                # deliberately wait for a fresh file before modifying it.
                # Streamed /devices/cdata messages of a tracked GET complete
                # themselves in parse_devices_cdata (histo waits for EOR); a
                # complete direct reply to that GET still completes here.
                if (
                    transaction_id
                    and transaction_id in self._end_reply_events
                    and not (
                        transaction_id in self._cdata_get_transactions
                        and uri_origin == "/devices/cdata"
                    )
                ):
                    self._cdata_get_transactions.discard(transaction_id)
                    event = self._end_reply_events.pop(transaction_id)
                    parsed: Any = parsed_message.body
                    with contextlib.suppress(json.decoder.JSONDecodeError):
                        parsed = json.loads(parsed_message.body or b"null")
                    self._cdata_replies.insert(
                        0,
                        Reply(
                            transaction_id=transaction_id, events=[parsed], done=True
                        ),
                    )
                    if len(self._cdata_replies) > _MAX_REPLIES_SIZE:
                        self._cdata_replies.pop()
                    event.set()
                return devices
            except BaseException as e:
                LOGGER.error(
                    "Error when parsing tydom message (%s)", bytes_str, exc_info=e
                )
            return None

        except Exception as ex:
            LOGGER.error(
                "Technical error when parsing tydom message (%s) : %s",
                bytes_str,
                ex,
                exc_info=ex,
            )
            LOGGER.debug("Incoming payload (%s)", incoming)
            raise Exception("Something really wrong happened!") from ex

    def prepare_request(
        self,
        method: str,
        url: str,
        body: dict | bytes | None = None,
        headers: dict | None = None,
        reply_event: asyncio.Event | None = None,
    ) -> tuple[str, bytes]:
        """
        Create request bytes message.

        If body is a dictionary, it should be json serializable.

        Args:
            method: HTTP method
            url: HTTP target URL
            body: [optional] Request body
            headers: [optional] Request headers
            reply_event: [optional] Event to wait for the reply completion

        Returns:
            Tuple (request transaction ID, request bytes message)

        """
        headers = headers or {}
        # Transaction ID is the current time in ms
        transaction_id = headers.get("Transac-Id", str(time.time_ns())[:13])
        headers["Transac-Id"] = transaction_id
        if body:
            if isinstance(body, dict):
                body = json.dumps(body).encode("ascii")
                headers["Content-Type"] = "application/json; charset=UTF-8"
            content_length = headers.get("Content-Length", str(len(body)))
            headers["Content-Length"] = content_length

        request = bytes(f"{method} {url} HTTP/1.1\r\n", "ascii")
        if len(headers):
            for k, v in headers.items():
                request += bytes(f"{k}: {v}\r\n", "ascii")

        if body:
            request += b"\r\n"
            request += cast(bytes, body) + b"\r\n"

        request += b"\r\n"

        if reply_event:
            self._end_reply_events[transaction_id] = reply_event
            if method.upper() == "GET" and "/cdata" in url.split("?", 1)[0]:
                self._cdata_get_transactions.add(transaction_id)

        return (transaction_id, request)

    async def parse_response(
        self,
        data: bytes | None,
        uri_origin: str,
        content_type: str | None,
        transaction_id: str | None,
    ) -> list[TydomDevice] | None:
        """
        Parse response.

        Args:
            data: Response body
            uri_origin: Response URL
            content_type: Response content type (can't be trusted)
            transaction_id: Response transaction ID

        Returns:
            List of Tydom devices if applicable.

        """

        async def no_op(message_type: str, *args):
            LOGGER.debug("%s response", message_type)

        async def event_message(*args):
            LOGGER.debug("Event message, refreshing...")
            await self.tydom_client.get_devices_data()
            refresh = getattr(self.tydom_client, "get_home_climate_data", None)
            if inspect.iscoroutinefunction(refresh):
                await refresh()

        async def ping_message(*args):
            self.tydom_client.receive_pong()

        async def home_climate_message(resource: str, parsed, *_args):
            self.tydom_client.general_climate.update(resource, parsed)

        MSG_MAPPING = {
            "/areas/data": self.parse_areas_data,
            "/home/hvac/data": partial(home_climate_message, "hvac"),
            "/home/absence": partial(home_climate_message, "absence"),
            "/configs/file": self.parse_config_data,
            "/configs/gateway/api_mode": partial(no_op, "msg_api_mode"),
            "/devices/data": self.parse_devices_data,
            "/devices/cdata": self.parse_devices_cdata,
            "/devices/cmeta": self.parse_cmeta_data,
            "/devices": partial(no_op, "msg_pairing"),
            "/devices/meta": self.parse_devices_metadata,
            "/events": event_message,
            "/groups/file": self.parse_groups_file,
            "/info": self.parse_msg_info,
            "/ping": ping_message,
            "/refresh/all": partial(no_op, "msg_refresh_all"),
            "/scenarios/file": self.parse_scenarios_file,
            "/moments/file": self.parse_moments_file,
        }

        parsed = data
        msg_type: (
            Callable[
                [bytes | dict | None, str | None], Awaitable[list[TydomDevice] | None]
            ]
            | None
        ) = None

        if data:
            if content_type == "application/json":
                # Content-Type is not reliable; it is use with text/html for example
                with contextlib.suppress(json.decoder.JSONDecodeError):
                    parsed = json.loads(data)
            elif content_type == "text/html":
                msg_type = partial(no_op, "msg_html")

        if msg_type is None:
            mapping_key = "/events" if uri_origin.startswith("/events/") else uri_origin
            msg_type = MSG_MAPPING.get(mapping_key)

            if msg_type is None and uri_origin:
                area_data = re.fullmatch(r"/areas/([^/]+)/data", uri_origin)
                if area_data:
                    msg_type = partial(
                        self.parse_areas_data, area_id=area_data.group(1)
                    )

            if msg_type is None and uri_origin:
                # Response to GET /devices/{id}/endpoints/{id}/data (adaptive
                # polling): a single flat {"id", "error", "data"} object, not
                # the list-of-devices shape parse_devices_data expects. Rebuild
                # the canonical shape using the ids from the URI (authoritative,
                # and device/endpoint ids can differ).
                endpoint_data = re.fullmatch(
                    r"/devices/(\d+)/endpoints/(\d+)/data", uri_origin
                )
                if endpoint_data and isinstance(parsed, dict):
                    parsed = [
                        {
                            "id": int(endpoint_data.group(1)),
                            "endpoints": [
                                {
                                    "id": int(endpoint_data.group(2)),
                                    "error": parsed.get("error", 0),
                                    "data": parsed.get("data", []),
                                }
                            ],
                        }
                    ]
                    msg_type = self.parse_devices_data

            if msg_type is None and data:
                first = data[:40]
                if b"doctype" in first:  # Content-Type header is not respected
                    msg_type = partial(no_op, "msg_html")
                elif b"id" in first:
                    msg_type = self.parse_devices_data

        if msg_type is None:
            LOGGER.warning("Unknown message type received %s: %s", uri_origin, data)
        else:
            LOGGER.debug("Message received from %s", uri_origin)
            try:
                return await msg_type(parsed, transaction_id)
            except Exception as e:
                LOGGER.error("Error on parsing tydom response (%s)", data, exc_info=e)
        LOGGER.debug("Incoming data parsed with success")

    async def parse_devices_metadata(self, parsed, transaction_id):
        """Parse metadata."""
        LOGGER.debug("metadata : %s", parsed)
        for device in parsed:
            id = device["id"]
            for endpoint in device["endpoints"]:
                id_endpoint = endpoint["id"]
                device_unique_id = str(id_endpoint) + "_" + str(id)
                device_metadata[device_unique_id] = {}
                for metadata in endpoint["metadata"]:
                    metadata_name = metadata["name"]
                    device_metadata[device_unique_id][metadata_name] = {}
                    for meta in metadata:
                        if meta == "name":
                            continue
                        device_metadata[device_unique_id][metadata_name][meta] = (
                            metadata[meta]
                        )
        return []

    async def parse_msg_info(self, parsed, transaction_id):
        """Parse message info."""
        LOGGER.debug("parse_msg_info : %s", parsed)

        return [
            Tydom(
                self.tydom_client,
                self.tydom_client.id,
                self.tydom_client.id,
                self.tydom_client.id,
                "Tydom Gateway",
                None,
                None,
                parsed,
            )
        ]

    @staticmethod
    async def get_device(
        tydom_client, last_usage, uid, device_id, name, endpoint=None, data=None
    ) -> TydomDevice | None:
        """Get device class from its last usage."""
        model = resolve_device_model(
            device_tutorial_id.get(uid),
            last_usage,
            device_metadata.get(uid),
            data,
        )
        if model is not None:
            data = dict(data or {})
            data.setdefault("productName", model)

        match last_usage:
            case "shutter" | "klineShutter" | "awning" | "swingShutter":
                return TydomShutter(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case (
                "window"
                | "windowFrench"
                | "windowSliding"
                | "klineWindowFrench"
                | "klineWindowSliding"
            ):
                return TydomWindow(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "belmDoor" | "klineDoor":
                return TydomDoor(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "garage_door" | "garage_door_horizontal":
                return TydomGarage(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "gate":
                return TydomGate(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "light":
                return TydomLight(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "conso":
                return TydomEnergy(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "sensorDFR":
                return TydomSmoke(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "re2020ControlBoiler":
                if data is None or data.get("area_id") is None:
                    metadata = device_metadata.get(uid)
                    if not _is_physical_tywell_control_endpoint(uid, metadata, data):
                        LOGGER.debug(
                            "Ignoring unlinked Tywell thermal endpoint %s (%s)",
                            uid,
                            name,
                        )
                        return None
                    LOGGER.debug(
                        "Keeping unlinked physical Tywell Control %s (%s) as sensors",
                        uid,
                        name,
                    )
                    return TydomDevice(
                        tydom_client,
                        uid,
                        device_id,
                        name,
                        last_usage,
                        endpoint,
                        metadata,
                        data,
                    )
                return TydomBoiler(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "re2020ControlPassive":
                return TydomDevice(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "interrupter":
                return TydomInterrupter(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                    interrupter_info.get(uid),
                )
            case "boiler" | "sh_hvac" | "electric" | "aeraulic":
                return TydomBoiler(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "hvac" if _is_hvac_radiator_profile(device_metadata.get(uid)):
                return TydomBoiler(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "alarm":
                return TydomAlarm(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                    command_metadata=device_command_metadata.get(uid),
                )
            case "weather":
                weather_device = TydomWeather(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
                physical_controllers = [
                    controller_uid
                    for controller_uid, controller_type in device_type.items()
                    if is_physical_tywell_control_profile(
                        device_tutorial_id.get(controller_uid),
                        controller_type,
                        device_metadata.get(controller_uid),
                    )
                ]
                if physical_controllers:
                    weather_device.group_with_registry_devices(
                        [
                            (
                                controller_uid,
                                device_name.get(controller_uid, "Tywell Control"),
                            )
                            for controller_uid in physical_controllers
                        ]
                    )
                return weather_device
            case "sensorDF":
                return TydomWater(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "sensorThermo":
                return TydomThermo(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "others" if _is_tyxia_4910_other(uid):
                return TydomSwitch(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "sensorSun":
                return TydomSun(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "plug":
                return TydomPlug(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )
            case "remoteControl":
                return TydomRemoteControl(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                    remote_control_info.get(uid),
                )
            case _:
                LOGGER.info(
                    "Unknown usage : %s for device_id %s, uid %s - creating generic sensor",
                    last_usage,
                    device_id,
                    uid,
                )
                return TydomDevice(
                    tydom_client,
                    uid,
                    device_id,
                    name,
                    last_usage,
                    endpoint,
                    device_metadata.get(uid),
                    data,
                )

    async def parse_config_data(self, parsed, transaction_id):
        """Parse config data for this gateway."""
        LOGGER.debug("parse_config_data : %s", parsed)
        if not isinstance(parsed, dict):
            LOGGER.warning("Ignoring malformed /configs/file response: %s", parsed)
            return []
        self._config_file_data = copy.deepcopy(parsed)

        # /configs/file is a complete snapshot for one gateway. Keep the
        # previous UID set per gateway so refreshing one entry cannot remove
        # another entry's endpoints from the shared lookup maps.
        previous_endpoint_data = _configured_endpoint_data_by_gateway.get(
            self._gateway_id, {}
        )
        previous_configured_uids = set(previous_endpoint_data)
        current_endpoint_data = {
            f"{endpoint['id_endpoint']}_{endpoint['id_device']}": {
                "usage": endpoint.get("last_usage") or "unknown"
            }
            for endpoint in parsed.get("endpoints", [])
            if isinstance(endpoint, dict)
            and "id_endpoint" in endpoint
            and "id_device" in endpoint
        }
        current_configured_uids = set(current_endpoint_data)
        self._removed_configured_radio_endpoint_uids.update(
            unique_id
            for unique_id in previous_configured_uids - current_configured_uids
            if previous_endpoint_data[unique_id].get("usage")
            in {"remoteControl", "interrupter"}
        )
        self._removed_configured_radio_endpoint_uids.difference_update(
            current_configured_uids
        )

        for unique_id in previous_configured_uids - current_configured_uids:
            still_configured_elsewhere = any(
                unique_id in endpoint_data
                for gateway_id, endpoint_data in _configured_endpoint_data_by_gateway.items()
                if gateway_id != self._gateway_id
            )
            if still_configured_elsewhere:
                continue
            device_name.pop(unique_id, None)
            device_type.pop(unique_id, None)
            device_endpoint.pop(unique_id, None)
            device_tutorial_id.pop(unique_id, None)
            interrupter_endpoint_config.pop(unique_id, None)
            endpoint_config.pop(unique_id, None)

        _configured_endpoint_data_by_gateway[self._gateway_id] = current_endpoint_data
        for i in parsed["endpoints"]:
            device_unique_id = str(i["id_endpoint"]) + "_" + str(i["id_device"])

            LOGGER.debug(
                "config_data device parsed : %s - %s", device_unique_id, i["name"]
            )
            device_tutorial_id[device_unique_id] = (i.get("widget_behavior") or {}).get(
                "tutorial_id", ""
            )

            device_name[device_unique_id] = i["name"]
            device_type[device_unique_id] = i["last_usage"] or "unknown"
            device_endpoint[device_unique_id] = i["id_endpoint"]
            widget_behavior = i.get("widget_behavior") or {}
            tutorial_id = str(widget_behavior.get("tutorial_id", ""))
            button_match = re.search(
                r"BUTTON(\d+)", str(i.get("name", ""))
            ) or re.search(r"_btn_(\d+)$", tutorial_id)
            endpoint_config[device_unique_id] = {
                "device_id": i["id_device"],
                "endpoint_id": i["id_endpoint"],
                "name": i.get("name", ""),
                "usage": i.get("last_usage") or "unknown",
                "tutorial_id": tutorial_id,
                "configured_action": widget_behavior.get("action", "TOGGLE"),
                "button_number": (
                    int(button_match.group(1)) if button_match is not None else None
                ),
            }

            if i.get("last_usage") == "remoteControl" and button_match is not None:
                device_name[device_unique_id] = f"Button {button_match.group(1)}"

            if i.get("last_usage") == "interrupter":
                widget_behavior = i.get("widget_behavior") or {}
                tutorial_id = str(widget_behavior.get("tutorial_id", ""))
                button_match = re.search(
                    r"BUTTON([A-Z0-9]+)", str(i.get("name", ""))
                ) or re.search(r"_btn_([a-z0-9]+)$", tutorial_id)
                button = button_match.group(1).upper() if button_match else None
                interrupter_endpoint_config[device_unique_id] = {
                    "device_id": i["id_device"],
                    "endpoint_id": i["id_endpoint"],
                    "name": i.get("name", ""),
                    "tutorial_id": tutorial_id,
                    "configured_action": widget_behavior.get("action", "TOGGLE"),
                    "button": button,
                }
                if button is not None:
                    device_name[device_unique_id] = f"Button {button}"

            if i["last_usage"] == "alarm":
                device_name[device_unique_id] = "Tyxal Alarm"

        _infer_separately_paired_tyxia_2600()

        # Parse scenarios metadata from /configs/file
        if "scenarios" in parsed and isinstance(parsed["scenarios"], list):
            for scenario in parsed["scenarios"]:
                if isinstance(scenario, dict) and "id" in scenario:
                    scenario_id = scenario["id"]
                    scenario_metadata[scenario_id] = {
                        "name": scenario.get("name", f"Scenario {scenario_id}"),
                        "type": scenario.get("type", "NORMAL"),
                        "picto": scenario.get("picto", ""),
                        "rule_id": scenario.get("rule_id", ""),
                    }
                    LOGGER.debug(
                        "Stored scenario metadata: id=%s, name=%s",
                        scenario_id,
                        scenario_metadata[scenario_id]["name"],
                    )

        # Parse groups metadata from /configs/file
        if "groups" in parsed and isinstance(parsed["groups"], list):
            for group in parsed["groups"]:
                if isinstance(group, dict) and "id" in group:
                    group_id = group.get("id")
                    group_id_str = str(group_id)
                    groups_metadata[group_id_str] = {
                        "usage": group.get("usage", ""),
                        "name": group.get("name", f"Group {group_id}"),
                        "group_all": bool(group.get("group_all", False)),
                        "is_group_user": bool(group.get("is_group_user", False)),
                        "tutorial_id": (group.get("widget_behavior") or {}).get(
                            "tutorial_id", ""
                        ),
                    }
                    LOGGER.debug(
                        "Stored group metadata: id=%s, usage=%s, name=%s",
                        group_id_str,
                        groups_metadata[group_id_str]["usage"],
                        groups_metadata[group_id_str]["name"],
                    )

        _refresh_remote_control_info()
        _refresh_interrupter_info()
        LOGGER.debug("Configuration updated")
        return []

    async def parse_cmeta_data(self, parsed, transaction_id):
        """Parse cmeta data."""
        LOGGER.debug("parse_cmeta_data : %s", parsed)
        for i in parsed:
            for endpoint in i["endpoints"]:
                command_metadata = endpoint.get("cmetadata", [])
                unique_id = f"{endpoint['id']}_{i['id']}"
                command_names = {
                    elem.get("name")
                    for elem in command_metadata
                    if isinstance(elem, dict) and isinstance(elem.get("name"), str)
                }
                device_command_metadata[unique_id] = {
                    elem["name"]: elem
                    for elem in command_metadata
                    if isinstance(elem, dict) and elem.get("name")
                }
                legacy_energy_histo_only = "energyHisto" in command_names and not {
                    "energyIndex",
                    "energyInstant",
                    "energyDistrib",
                }.intersection(command_names)
                if len(command_metadata) > 0:
                    for elem in command_metadata:
                        if elem["name"] == "energyIndex":
                            for params in elem["parameters"]:
                                if params["name"] == "dest":
                                    for dest in params["enum_values"]:
                                        url = (
                                            "/devices/"
                                            + str(i["id"])
                                            + "/endpoints/"
                                            + str(endpoint["id"])
                                            + "/cdata?name="
                                            + elem["name"]
                                            + "&dest="
                                            + dest
                                            + "&reset=false"
                                        )
                                        self.tydom_client.add_poll_device_url_5m(url)
                                        LOGGER.debug("Add poll device : %s", url)
                        elif elem["name"] == "energyInstant":
                            for params in elem["parameters"]:
                                if params["name"] == "unit":
                                    for unit in params["enum_values"]:
                                        # cmeta declares "reset" as a real
                                        # parameter of this cdata name, unlike
                                        # assumed earlier - keep it.
                                        url = (
                                            "/devices/"
                                            + str(i["id"])
                                            + "/endpoints/"
                                            + str(endpoint["id"])
                                            + "/cdata?name="
                                            + elem["name"]
                                            + "&unit="
                                            + unit
                                            + "&reset=false"
                                        )
                                        self.tydom_client.add_poll_device_url_5m(url)
                                        LOGGER.debug("Add poll device : " + url)
                        elif elem["name"] == "energyDistrib":
                            for params in elem["parameters"]:
                                if params["name"] == "src":
                                    for src in params["enum_values"]:
                                        url = (
                                            "/devices/"
                                            + str(i["id"])
                                            + "/endpoints/"
                                            + str(endpoint["id"])
                                            + "/cdata?name="
                                            + elem["name"]
                                            + "&period=YEAR&periodOffset=0&src="
                                            + src
                                        )
                                        self.tydom_client.add_poll_device_url_5m(url)
                                        LOGGER.debug("Add poll device : " + url)
                        elif elem["name"] == "energyHisto" and legacy_energy_histo_only:
                            # Older TYWATT firmware exposes its only usable
                            # readings through energyHisto. Poll it only when
                            # the endpoint does not advertise the current
                            # energy commands; history polling alongside those
                            # commands can starve their live counters (#485).
                            for params in elem.get("parameters", []):
                                if params.get("name") == "dest":
                                    for dest in params.get("enum_values", []):
                                        if not isinstance(dest, str):
                                            continue
                                        url = (
                                            "/devices/"
                                            + str(i["id"])
                                            + "/endpoints/"
                                            + str(endpoint["id"])
                                            + "/cdata?name=energyHisto&period=YEAR"
                                            + "&periodOffset=0&dest="
                                            + dest
                                        )
                                        self.tydom_client.add_poll_device_url_5m(url)
                                        LOGGER.debug("Add legacy energy poll: %s", url)

        LOGGER.debug("Metadata configuration updated")

    async def parse_devices_data(self, parsed, transaction_id):
        """Parse device data."""
        LOGGER.debug("parse_devices_data : %s", parsed)
        config_file_data = self._config_file_data
        removed_configured_radio_endpoint_uids = (
            self._removed_configured_radio_endpoint_uids
        )
        devices = []
        seen_unique_ids = {}  # Track unique_ids to detect collisions

        if isinstance(parsed, dict):
            # A bare device object would otherwise be iterated key by key,
            # logging one "Unsupported message" warning per key.
            parsed = [parsed]

        refresh_home = False
        for record in parsed:
            if not isinstance(record, dict):
                continue
            for endpoint in record.get("endpoints", []):
                uid = f"{endpoint.get('id')}_{record.get('id')}"
                for item in endpoint.get("data", []):
                    name = item.get("name")
                    if name not in {"authorization", "localMode", "thermicLevel"}:
                        continue
                    key = (uid, name)
                    value = item.get("value")
                    if (
                        key in self._home_zone_state
                        and self._home_zone_state[key] != value
                    ):
                        refresh_home = True
                    self._home_zone_state[key] = value

        for area_id, metadata in _area_control_metadata(parsed).items():
            if _area_metadata_score(metadata) >= _area_metadata_score(
                self._area_metadata.get(area_id, {})
            ):
                self._area_metadata[area_id] = metadata.copy()
        area_metadata = self._area_metadata

        for i in parsed:
            if "endpoints" in i:
                device_id = i["id"]
                for endpoint in i["endpoints"]:
                    endpoint_id = endpoint["id"]
                    unique_id = str(endpoint_id) + "_" + str(device_id)
                    if unique_id in removed_configured_radio_endpoint_uids:
                        LOGGER.debug(
                            "Ignoring radio data for removed configured endpoint %s",
                            unique_id,
                        )
                        continue

                    known_pending_endpoints = getattr(
                        self.tydom_client,
                        "_configless_remote_known_endpoint_ids",
                        set(),
                    )
                    generic_pending_endpoints = getattr(
                        self.tydom_client,
                        "_configless_remote_generic_endpoint_ids",
                        set(),
                    )
                    allow_pending_remote_discovery = getattr(
                        self.tydom_client,
                        "_allow_configless_remote_discovery",
                        False,
                    ) and (
                        unique_id not in known_pending_endpoints
                        or unique_id in generic_pending_endpoints
                    )
                    known_pending_standalone_device_ids = getattr(
                        self.tydom_client,
                        "_configless_standalone_known_device_ids",
                        set(),
                    )
                    allow_pending_standalone_discovery = (
                        getattr(
                            self.tydom_client,
                            "_allow_configless_standalone_discovery",
                            False,
                        )
                        and str(device_id) not in known_pending_standalone_device_ids
                    )

                    # Check for collisions
                    if unique_id in seen_unique_ids:
                        LOGGER.warning(
                            "Collision d'identifiant détectée : unique_id=%s déjà vu "
                            "(device_id=%s, endpoint_id=%s). "
                            "Appareil précédent : device_id=%s, endpoint_id=%s",
                            unique_id,
                            device_id,
                            endpoint_id,
                            seen_unique_ids[unique_id]["device_id"],
                            seen_unique_ids[unique_id]["endpoint_id"],
                        )

                    # Get device name and type first to check if device is registered
                    name_of_id = self.get_name_from_id(unique_id)
                    type_of_id = self.get_type_from_id(unique_id)

                    # A partially associated multi-button product is retained by
                    # TYDOM as an ``unknown`` "Produit N" configuration entry.
                    # It is not a new generic device: another configured endpoint
                    # of the same physical product identifies its family.  Restore
                    # the temporary endpoint to that family so Hub can finish the
                    # association and add it to the existing related-endpoint
                    # group.  Without this, the finalisation is never reached and
                    # the TYDOM application leaves the product under Non gere.
                    if (
                        config_file_data is not None
                        and type_of_id == "unknown"
                        and _has_current_action(endpoint)
                        and _has_configured_remote_button(device_id)
                    ):
                        name_of_id = f"X3D remote control {device_id}"
                        type_of_id = "remoteControl"
                        device_name[unique_id] = name_of_id
                        device_type[unique_id] = type_of_id
                        remote_info = _sibling_info(remote_control_info, device_id)
                        remote_info.update(
                            {
                                "physical_device_id": str(device_id),
                                "button_number": None,
                                "configured_action": _action_from_endpoint(endpoint),
                            }
                        )
                        remote_control_info[unique_id] = remote_info
                        LOGGER.info(
                            "Restored pending X3D remote endpoint "
                            "(device_id=%s, endpoint_id=%s)",
                            device_id,
                            endpoint_id,
                        )
                    elif (
                        config_file_data is not None
                        and type_of_id == "unknown"
                        and _has_current_action(endpoint)
                        and _has_configured_interrupter_button(device_id)
                    ):
                        name_of_id = f"X3D wall switch {device_id}"
                        type_of_id = "interrupter"
                        device_name[unique_id] = name_of_id
                        device_type[unique_id] = type_of_id
                        interrupter_details = _sibling_info(interrupter_info, device_id)
                        interrupter_details.update(
                            {
                                "physical_device_id": str(device_id),
                                "button": None,
                                "configured_action": _action_from_endpoint(endpoint),
                            }
                        )
                        interrupter_info[unique_id] = interrupter_details
                        LOGGER.info(
                            "Restored pending X3D wall-switch endpoint "
                            "(device_id=%s, endpoint_id=%s)",
                            device_id,
                            endpoint_id,
                        )
                    elif (
                        config_file_data is not None
                        and type_of_id == "unknown"
                        and _has_current_action(endpoint)
                        and allow_pending_remote_discovery
                    ):
                        name_of_id = f"X3D remote control {device_id}"
                        type_of_id = "remoteControl"
                        device_name[unique_id] = name_of_id
                        device_type[unique_id] = type_of_id
                        remote_control_info[unique_id] = {
                            "physical_device_id": str(device_id),
                            "name": name_of_id,
                            "model": "Delta Dore X3D remote control",
                            "button_number": 1,
                            "configured_action": _action_from_endpoint(endpoint),
                        }
                        LOGGER.info(
                            "Recovered pending standalone X3D remote endpoint "
                            "(device_id=%s, endpoint_id=%s)",
                            device_id,
                            endpoint_id,
                        )

                    if (
                        # Wait for /configs/file before treating an unknown
                        # endpoint as a generic remote.  During startup the
                        # data reply can arrive first; creating the fallback
                        # object then prevents a subsequently configured
                        # TYXIA 2600 button from becoming an interrupter.
                        config_file_data is not None
                        and (not name_of_id or not type_of_id)
                        and _is_unconfigured_x3d_remote(unique_id, endpoint)
                        and (
                            not _has_configured_remote_button(device_id)
                            or allow_pending_remote_discovery
                        )
                    ):
                        name_of_id = f"X3D remote control {device_id}"
                        type_of_id = "remoteControl"
                        device_name[unique_id] = name_of_id
                        device_type[unique_id] = type_of_id
                        remote_control_info.setdefault(
                            unique_id,
                            {
                                "physical_device_id": str(device_id),
                                "name": name_of_id,
                                "model": "Delta Dore X3D remote control",
                                "button_number": 1,
                                "configured_action": _action_from_endpoint(endpoint),
                            },
                        )
                        LOGGER.info(
                            "Discovered unconfigured X3D remote endpoint "
                            "(device_id=%s, endpoint_id=%s)",
                            device_id,
                            endpoint_id,
                        )

                    if (
                        config_file_data is not None
                        and (not name_of_id or not type_of_id)
                        and (
                            discovered_product := _unconfigured_x3d_product(
                                endpoint, device_id
                            )
                        )
                        is not None
                    ):
                        type_of_id, name_of_id = discovered_product
                        device_name[unique_id] = name_of_id
                        device_type[unique_id] = type_of_id
                        LOGGER.info(
                            "Discovered unconfigured X3D product "
                            "(device_id=%s, endpoint_id=%s, type=%s)",
                            device_id,
                            endpoint_id,
                            type_of_id,
                        )

                    if (
                        config_file_data is not None
                        and (not name_of_id or not type_of_id)
                        and allow_pending_standalone_discovery
                    ):
                        # Not every gateway creates the normal empty
                        # ``Produit N`` entry after a radio association.  The
                        # Hub has an explicitly selected one-endpoint workflow
                        # pending, so expose this new radio endpoint just long
                        # enough for it to write the missing configuration.
                        name_of_id = f"Produit {device_id}"
                        type_of_id = "unknown"
                        device_name[unique_id] = name_of_id
                        device_type[unique_id] = type_of_id
                        LOGGER.info(
                            "Discovered configless standalone endpoint "
                            "(device_id=%s, endpoint_id=%s)",
                            device_id,
                            endpoint_id,
                        )

                    # Check if device is registered in configuration
                    if not name_of_id or name_of_id == "":
                        LOGGER.warning(
                            "Endpoint ignoré (appareil non enregistré dans la configuration) : "
                            "device_id=%s, endpoint_id=%s, unique_id=%s",
                            device_id,
                            endpoint_id,
                            unique_id,
                        )
                        continue

                    if not type_of_id or type_of_id == "":
                        LOGGER.warning(
                            "Endpoint ignoré (type d'appareil inconnu) : "
                            "device_id=%s, endpoint_id=%s, unique_id=%s, name=%s",
                            device_id,
                            endpoint_id,
                            unique_id,
                            name_of_id,
                        )
                        continue

                    # Check for errors or missing data, but still try to create device
                    has_error = endpoint.get("error", 0) != 0
                    has_data = "data" in endpoint and len(endpoint.get("data", [])) > 0
                    valid_data = [
                        elem
                        for elem in endpoint.get("data", [])
                        if elem.get("validity") == "upToDate"
                    ]
                    # Gateway firmware quirk (issue #507): a periodic full
                    # refresh can report the frost-protection sub-block before
                    # it is populated — antiFrostSetpoint comes back null while
                    # antiFrostWhenOff defaults to false, both flagged
                    # "upToDate". A correcting frame restores the real values a
                    # few seconds later. Applying the transient false makes the
                    # "Frost protection" binary sensor flap, so drop
                    # antiFrostWhenOff whenever it arrives with a null
                    # antiFrostSetpoint in the same frame.
                    if any(
                        elem.get("name") == "antiFrostSetpoint"
                        and elem.get("value") is None
                        for elem in valid_data
                    ):
                        valid_data = [
                            elem
                            for elem in valid_data
                            if elem.get("name") != "antiFrostWhenOff"
                        ]
                    has_valid_data = bool(valid_data)

                    # Some TYWATT/Calybox gateways advertise phantom consumption
                    # endpoints with a thermostat profile in /devices/meta.
                    # The real meter has no such profile and provides its
                    # readings through /cdata. Command metadata in
                    # /devices/cmeta may be empty for the phantom endpoints.
                    endpoint_metadata = device_metadata.get(unique_id) or {}
                    if type_of_id == "conso" and _CLIMATE_META_KEYS.intersection(
                        endpoint_metadata
                    ):
                        self._record_endpoint_issue(
                            device_id,
                            endpoint_id,
                            "is a mis-advertised consumption endpoint "
                            "(thermostat metadata)",
                            None,
                            name_of_id,
                            resolution="skipping entity creation",
                        )
                        continue

                    # Some Zigbee gateways advertise a second, non-functional
                    # endpoint for each physical cover.  A successful endpoint
                    # with neither state nor capabilities cannot create a useful
                    # Home Assistant entity.  Keep endpoints with metadata so a
                    # temporarily silent or offline device is still discovered.
                    if (
                        not has_error
                        and not has_data
                        and type_of_id != "conso"
                        and not device_metadata.get(unique_id)
                        and not endpoint.get("link")
                        and _unconfigured_x3d_product(endpoint, device_id) is None
                    ):
                        LOGGER.debug(
                            "Ignoring empty endpoint placeholder "
                            "(device_id=%s, endpoint_id=%s, name=%s)",
                            device_id,
                            endpoint_id,
                            name_of_id,
                        )
                        continue

                    if has_error:
                        self._record_endpoint_issue(
                            device_id,
                            endpoint_id,
                            "reported an error",
                            endpoint.get("error"),
                            name_of_id,
                        )
                    elif not has_data and type_of_id != "conso":
                        self._record_endpoint_issue(
                            device_id,
                            endpoint_id,
                            "returned no regular data",
                            None,
                            name_of_id,
                        )
                    elif not has_data:
                        # Calybox/Tywatt consumption endpoints expose their values
                        # through /devices/cdata rather than /devices/data.
                        LOGGER.debug(
                            "Ignoring expected empty regular data for cdata endpoint "
                            "(device_id=%s, endpoint_id=%s, name=%s)",
                            device_id,
                            endpoint_id,
                            name_of_id,
                        )
                    elif not has_valid_data:
                        self._record_endpoint_issue(
                            device_id,
                            endpoint_id,
                            "returned no up-to-date data",
                            None,
                            name_of_id,
                        )

                    try:
                        data = {}
                        area_id = None
                        area_telemetry_only = False
                        passive_climate_uid = None

                        link = endpoint.get("link")
                        # An endpoint that exposes a writable ``comfortMode``
                        # drives its own thermostat (heat/cool/stop) directly, so
                        # its ``/devices/data`` state and setpoints are
                        # authoritative. Keep its thermostat control on that
                        # endpoint; the linked area aggregates a zone and can
                        # report a different/stale mode (e.g. a Tybox Home RF
                        # 210 reporting COOLING while the area still reads
                        # HEATING). Its sensor telemetry can still be useful.
                        # (#463)
                        # RE2020 wall controllers operate their linked area,
                        # even when their endpoint advertises comfortMode.
                        # Independent Tybox/Typass thermostats retain endpoint
                        # ownership and their own mode feedback (#463).
                        endpoint_controls_own_thermostat = not is_tywell_control_type(
                            type_of_id
                        ) and _has_writable_comfort_mode(device_metadata.get(unique_id))
                        if (
                            isinstance(link, dict)
                            and link.get("type") == "area"
                            and link.get("id") is not None
                        ):
                            area_id = str(link["id"])
                            reference_uid = unique_id
                            if type_of_id == "re2020ControlPassive":
                                passive_climate_uid = f"{unique_id}_area_climate"
                                reference_uid = passive_climate_uid
                                device_name[passive_climate_uid] = (
                                    f"{name_of_id} Thermostat"
                                )
                                device_type[passive_climate_uid] = "re2020ControlBoiler"
                                device_endpoint[passive_climate_uid] = endpoint_id
                                device_metadata[passive_climate_uid] = (
                                    area_metadata.get(
                                        area_id, device_metadata.get(unique_id, {})
                                    ).copy()
                                )
                            elif endpoint_controls_own_thermostat:
                                # Keep thermostat control on the physical endpoint,
                                # while retaining the area link for its read-only
                                # sensor data and diagnostic identifier.
                                data["area_id"] = area_id
                                data["_endpoint_controls_own_thermostat"] = True
                                area_telemetry_only = True
                            else:
                                data["area_id"] = area_id

                            if area_id is not None:
                                reference = AreaDeviceReference(
                                    uid=reference_uid,
                                    device_id=str(device_id),
                                    endpoint_id=str(endpoint_id),
                                    telemetry_only=area_telemetry_only,
                                )
                                self._area_devices.setdefault(area_id, {})[
                                    reference_uid
                                ] = reference

                        # Endpoint-level errors can accompany usable values. Trust
                        # each field's validity instead of discarding the full payload.
                        if has_valid_data:
                            for elem in valid_data:
                                element_name = elem["name"]
                                element_value = elem["value"]
                                data[element_name] = element_value

                        if (
                            area_id is not None
                            and area_id in self._area_data
                            and passive_climate_uid is None
                        ):
                            if area_telemetry_only:
                                for attribute in _AREA_TELEMETRY_ATTRIBUTES:
                                    if (
                                        attribute not in data
                                        and attribute in self._area_data[area_id]
                                    ):
                                        data[attribute] = self._area_data[area_id][
                                            attribute
                                        ]
                            else:
                                data.update(self._area_data[area_id])

                        # Create the device (even without data)
                        device = await MessageHandler.get_device(
                            self.tydom_client,
                            type_of_id,
                            unique_id,
                            device_id,
                            name_of_id,
                            endpoint_id,
                            data if data else None,
                        )
                        if device is not None:
                            devices.append(device)
                            seen_unique_ids[unique_id] = {
                                "device_id": device_id,
                                "endpoint_id": endpoint_id,
                            }
                            if has_valid_data:
                                LOGGER.info(
                                    "Device update (id=%s, endpoint=%s, name=%s, type=%s)",
                                    device_id,
                                    endpoint_id,
                                    name_of_id,
                                    type_of_id,
                                )
                            else:
                                LOGGER.debug(
                                    "Device created without fresh data "
                                    "(id=%s, endpoint=%s, name=%s, type=%s)",
                                    device_id,
                                    endpoint_id,
                                    name_of_id,
                                    type_of_id,
                                )

                            if passive_climate_uid is not None and area_id is not None:
                                climate_data = self._area_data.get(
                                    area_id, {"area_id": area_id}
                                ).copy()
                                for temperature_attribute in (
                                    "temperature",
                                    "ambientTemperature",
                                ):
                                    if temperature_attribute in data:
                                        climate_data[temperature_attribute] = data[
                                            temperature_attribute
                                        ]
                                climate_device = await MessageHandler.get_device(
                                    self.tydom_client,
                                    "re2020ControlBoiler",
                                    passive_climate_uid,
                                    device_id,
                                    device_name[passive_climate_uid],
                                    endpoint_id,
                                    climate_data,
                                )
                                if climate_device is not None:
                                    devices.append(climate_device)
                                    seen_unique_ids[passive_climate_uid] = {
                                        "device_id": device_id,
                                        "endpoint_id": endpoint_id,
                                    }
                                    LOGGER.debug(
                                        "Area climate created (area=%s, device=%s, "
                                        "endpoint=%s, name=%s)",
                                        area_id,
                                        device_id,
                                        endpoint_id,
                                        climate_device.device_name,
                                    )
                        else:
                            LOGGER.warning(
                                "Device non créé (get_device retourné None) : "
                                "device_id=%s, endpoint_id=%s, name=%s, type=%s",
                                device_id,
                                endpoint_id,
                                name_of_id,
                                type_of_id,
                            )
                    except Exception:
                        LOGGER.exception(
                            "msg_data error in parsing ! device_id=%s, endpoint_id=%s",
                            device_id,
                            endpoint_id,
                        )
            else:
                LOGGER.warning("Unsupported message received: %s", parsed)
        # Zone authorisation and general absence can change through the app or
        # a physical controller without a /home/* push. Read the general state;
        # never infer it from a zone's activity or from a frost-protection value.
        refresh = getattr(self.tydom_client, "get_home_climate_data", None)
        if refresh_home and inspect.iscoroutinefunction(refresh):
            await refresh()
        return devices

    async def parse_areas_data(
        self, parsed, transaction_id, area_id: str | None = None
    ):
        """Map area state onto the device endpoint linked to that area."""
        LOGGER.debug("parse_areas_data: %s", parsed)
        devices = []

        areas = parsed if isinstance(parsed, list) else [parsed]
        for area in areas:
            if not isinstance(area, dict):
                continue

            current_area_id = area_id if area_id is not None else area.get("id")
            if current_area_id is None:
                LOGGER.warning("Area data received without an area id: %s", area)
                continue

            current_area_id = str(current_area_id)
            if area.get("error", 0) != 0:
                LOGGER.warning(
                    "Ignoring area %s data with error %s",
                    current_area_id,
                    area.get("error"),
                )
                continue

            references = self._area_devices.get(current_area_id, {})
            if not references:
                LOGGER.debug(
                    "Caching data for area %s until a linked endpoint is discovered",
                    current_area_id,
                )

            data = {"area_id": current_area_id}
            for element in area.get("data", []):
                if (
                    isinstance(element, dict)
                    and element.get("validity") == "upToDate"
                    and "name" in element
                ):
                    data[element["name"]] = element.get("value")

            cached_data = self._area_data.setdefault(
                current_area_id, {"area_id": current_area_id}
            )
            cached_data.update(data)
            data = cached_data.copy()

            for reference in references.values():
                device_data = data
                if reference.telemetry_only:
                    device_data = {
                        attribute: value
                        for attribute, value in data.items()
                        if attribute in _AREA_TELEMETRY_ATTRIBUTES
                    }
                    if not device_data:
                        continue

                device = await MessageHandler.get_device(
                    self.tydom_client,
                    self.get_type_from_id(reference.uid),
                    reference.uid,
                    reference.device_id,
                    self.get_name_from_id(reference.uid),
                    reference.endpoint_id,
                    device_data,
                )
                if device is not None:
                    devices.append(device)
                    LOGGER.debug(
                        "Area update (area=%s, device=%s, endpoint=%s, name=%s)",
                        current_area_id,
                        reference.device_id,
                        reference.endpoint_id,
                        device.device_name,
                    )

        return devices

    async def parse_devices_cdata(self, parsed, transaction_id: str | None = None):
        """Parse devices cdata."""
        LOGGER.debug("parse_devices_cdata : %s", parsed)
        devices = []
        cdata_poll_complete = False

        for i in parsed:
            for endpoint in i["endpoints"]:
                if endpoint["error"] != 0:
                    cdata_poll_complete = True
                    self._fail_tracked_cdata_reply(
                        transaction_id, i.get("id"), endpoint
                    )
                    continue

                if endpoint["error"] == 0 and len(endpoint["cdata"]) > 0:
                    try:
                        device_id = i["id"]
                        endpoint_id = endpoint["id"]
                        unique_id = str(endpoint_id) + "_" + str(device_id)
                        name_of_id = self.get_name_from_id(unique_id)
                        type_of_id = self.get_type_from_id(unique_id)
                        energy_commands = device_command_metadata.get(unique_id, {})
                        allow_legacy_histo = "energyHisto" in energy_commands and not {
                            "energyIndex",
                            "energyInstant",
                            "energyDistrib",
                        }.intersection(energy_commands)

                        data = {}

                        for elem in endpoint["cdata"]:
                            if elem.get("EOR", False):
                                cdata_poll_complete = True

                            if type_of_id == "alarm":
                                self._resolve_alarm_command_waiter(
                                    device_id, endpoint_id, elem
                                )
                                values = elem.get("values") or {}
                                event = values.get("event")
                                if elem.get("name") == "eventAlarm" and isinstance(
                                    event, dict
                                ):
                                    data["eventAlarm"] = event

                            if type_of_id in {"conso", "plug"}:
                                data.update(
                                    _parse_energy_cdata_element(
                                        elem, allow_legacy_histo=allow_legacy_histo
                                    )
                                )

                            elif type_of_id == "alarm" and transaction_id not in (
                                None,
                                "0",
                            ):
                                reply = None
                                for r in self._cdata_replies:
                                    if r["transaction_id"] == transaction_id:
                                        reply = r
                                        break
                                if reply is None:
                                    reply = Reply(
                                        transaction_id=transaction_id,
                                        events=[],
                                        done=False,
                                    )
                                    self._cdata_replies.insert(0, reply)
                                    # Limit the number of tracked replies
                                    if len(self._cdata_replies) > _MAX_REPLIES_SIZE:
                                        forgotten_reply = self._cdata_replies.pop()
                                        LOGGER.warning(
                                            "Forget uncomplete request with transaction ID '%s'.",
                                            forgotten_reply["transaction_id"],
                                        )
                                        self._end_reply_events.pop(
                                            forgotten_reply["transaction_id"], None
                                        )

                                values = elem.get("values") or {}
                                if (
                                    elem.get("EOR", False)
                                    or values.get("index") == _HISTO_END_INDEX
                                ):
                                    LOGGER.debug(
                                        "End of reply for request '%s'.", transaction_id
                                    )
                                    reply["done"] = True
                                    if reply["events"]:
                                        # A streamed response has already
                                        # supplied its data, so EOR completes
                                        # it immediately.
                                        if (
                                            event := self._end_reply_events.pop(
                                                transaction_id, None
                                            )
                                        ) is not None:
                                            event.set()
                                    elif transaction_id in self._end_reply_events:
                                        # Some CS8000 firmware emits EOR a few
                                        # milliseconds before its single cdata
                                        # object. Give that object a brief
                                        # chance to arrive before treating the
                                        # response as genuinely empty.
                                        asyncio.get_running_loop().call_later(
                                            _EMPTY_CDATA_EOR_GRACE,
                                            self._complete_empty_cdata_reply,
                                            transaction_id,
                                        )
                                else:
                                    LOGGER.debug(
                                        "Catching new reply for request '%s'.",
                                        transaction_id,
                                    )
                                    reply["events"].append(elem)
                                    # Configuration reads and writes return one
                                    # cdata object. Unlike streamed history,
                                    # they do not require an EOR sentinel.
                                    if elem.get("name") != "histo":
                                        reply["done"] = True
                                        if (
                                            event := self._end_reply_events.pop(
                                                transaction_id, None
                                            )
                                        ) is not None:
                                            event.set()
                            else:
                                LOGGER.debug(
                                    "Ignore cdata message targetting '%s' (%s).",
                                    name_of_id,
                                    type_of_id,
                                )

                        if type_of_id in {"alarm", "conso"} and data:
                            device = await MessageHandler.get_device(
                                self.tydom_client,
                                type_of_id,
                                unique_id,
                                device_id,
                                name_of_id,
                                endpoint_id,
                                data,
                            )

                            if device is not None:
                                devices.append(device)
                                LOGGER.debug(
                                    "Device update (id=%s, endpoint=%s, name=%s, type=%s)",
                                    device_id,
                                    endpoint_id,
                                    name_of_id,
                                    type_of_id,
                                )
                    except Exception as e:
                        LOGGER.exception("Error when parsing msg_cdata", exc_info=e)

        if transaction_id and cdata_poll_complete:
            self.complete_cdata_poll(transaction_id)

        return devices

    async def parse_scenarios_file(self, parsed, transaction_id):
        """Parse scenarios file."""
        LOGGER.debug("parse_scenarios_file : %s", parsed)
        devices = []

        if not parsed or not isinstance(parsed, dict):
            return devices

        scenarios = parsed.get("scn", [])
        if not isinstance(scenarios, list):
            return devices

        for scenario in scenarios:
            if not isinstance(scenario, dict):
                continue

            scenario_id = scenario.get("id")

            if scenario_id is None:
                continue

            # Get scenario metadata from configs/file (stored in scenario_metadata dict)
            scenario_meta = scenario_metadata.get(scenario_id, {})
            scenario_name = scenario_meta.get("name", f"Scenario {scenario_id}")
            scenario_type = scenario_meta.get("type", "NORMAL")
            scenario_picto = scenario_meta.get("picto", "")
            scenario_rule_id = scenario_meta.get("rule_id", "")

            # Create unique ID for scene
            unique_id = f"scene_{scenario_id}"

            # Store scene info in device_name and device_type for consistency
            device_name[unique_id] = scenario_name
            device_type[unique_id] = "scene"

            # Merge scenario data with metadata
            scenario_data = {
                "scene_id": scenario_id,
                "name": scenario_name,
                "type": scenario_type,
                "picto": scenario_picto,
                "rule_id": scenario_rule_id,
                **scenario,  # Include grpAct, epAct, etc. from scenarios/file
            }

            # Create TydomScene device
            scene_device = TydomScene(
                self.tydom_client,
                unique_id,
                str(scenario_id),
                scenario_name,
                "scene",
                None,
                None,
                scenario_data,
            )
            devices.append(scene_device)
            LOGGER.debug(
                "Created scene: %s (id: %s, type: %s, picto: %s)",
                scenario_name,
                scenario_id,
                scenario_type,
                scenario_picto,
            )

        return devices

    async def parse_groups_file(self, parsed, transaction_id):
        """Parse groups file and create TydomGroup devices."""
        global groups_file_data
        LOGGER.debug("parse_groups_file : %s", parsed)
        devices = []
        # Store groups data for resolving grpAct in scenarios
        if parsed and isinstance(parsed, dict):
            groups_file_data = copy.deepcopy(parsed)
            groups = parsed.get("groups", [])
            if isinstance(groups, list):
                for group in groups:
                    if isinstance(group, dict) and "id" in group:
                        group_id = group.get("id")
                        group_id_str = str(group_id)

                        # Extract device IDs from the group
                        device_ids = []
                        devices_list = group.get("devices", [])
                        if isinstance(devices_list, list):
                            for device in devices_list:
                                if isinstance(device, dict):
                                    # Get device ID
                                    dev_id = device.get("id")
                                    if dev_id:
                                        device_ids.append(str(dev_id))

                                    # Also get endpoint IDs as they might be used as device IDs
                                    endpoints = device.get("endpoints", [])
                                    if isinstance(endpoints, list):
                                        for endpoint in endpoints:
                                            if isinstance(endpoint, dict):
                                                ep_id = endpoint.get("id")
                                                if ep_id:
                                                    ep_id_str = str(ep_id)
                                                    # Try format epId_devId if dev_id exists
                                                    if dev_id:
                                                        unique_id = (
                                                            f"{ep_id_str}_{dev_id}"
                                                        )
                                                        if unique_id not in device_ids:
                                                            device_ids.append(unique_id)
                                                    # Also add epId alone
                                                    if ep_id_str not in device_ids:
                                                        device_ids.append(ep_id_str)

                        # Get group metadata from /configs/file if available
                        group_meta = groups_metadata.get(group_id_str, {})
                        group_usage = group_meta.get("usage", "")
                        config_name = group_meta.get("name", "")

                        if (
                            config_name == "TOTAL"
                            and group_meta.get("group_all", False)
                            and group_usage in TOTAL_GROUP_NAMES
                        ):
                            group_name = TOTAL_GROUP_NAMES[group_usage]
                        elif config_name and config_name != f"Group {group_id}":
                            group_name = config_name
                        else:
                            group_name = f"Group {group_id}"

                        # Store group data
                        groups_data[group_id_str] = {
                            "devices": device_ids,
                            "name": group_name,
                            "usage": group_usage,
                        }

                        if not device_ids:
                            LOGGER.debug(
                                "Skipping empty %s group %s",
                                group_usage or "unknown",
                                group_id_str,
                            )
                            continue

                        if group_usage in {"remoteControl", "interrupter"}:
                            LOGGER.debug(
                                "Skipping non-controllable input group %s",
                                group_id_str,
                            )
                            continue

                        if group_usage not in SUPPORTED_CONTROL_GROUP_USAGES:
                            LOGGER.debug(
                                "Skipping unsupported %s group %s",
                                group_usage or "unknown",
                                group_id_str,
                            )
                            continue

                        group_device = TydomGroup(
                            self.tydom_client,
                            group_id_str,
                            group_name,
                            device_ids,
                            usage=group_usage,  # Pass usage for translation
                        )
                        devices.append(group_device)

                        LOGGER.debug(
                            "Created group: %s (%s) with %d device(s)",
                            group_id_str,
                            group_name,
                            len(device_ids),
                        )
                LOGGER.debug(
                    "Found and created %d groups",
                    len(groups) if isinstance(groups, list) else 0,
                )
                _refresh_remote_control_info()
                _refresh_interrupter_info()
        return devices

    async def parse_moments_file(self, parsed, transaction_id):
        """Parse moments file and create TydomMoment devices."""
        LOGGER.debug("parse_moments_file : %s", parsed)
        devices = []
        if parsed and isinstance(parsed, dict):
            moments = parsed.get("moments", [])
            if isinstance(moments, list):
                for moment in moments:
                    if isinstance(moment, dict) and "id" in moment:
                        moment_id = moment.get("id")
                        moment_id_str = str(moment_id)
                        moment_name = moment.get("name", f"Moment {moment_id}")

                        # Create TydomMoment device
                        # Import here to avoid circular import
                        from .tydom_devices import TydomMoment

                        moment_device = TydomMoment(
                            self.tydom_client,
                            moment_id_str,
                            moment_name,
                            moment,
                        )
                        devices.append(moment_device)

                        LOGGER.debug(
                            "Created moment: %s (%s)",
                            moment_id_str,
                            moment_name,
                        )
            LOGGER.debug(
                "Found and created %d moments/programs",
                len(moments) if isinstance(moments, list) else 0,
            )
        return devices

    # FUNCTIONS

    def get_type_from_id(self, id):
        """Get device type from id."""
        device_type_detected = ""
        if id in device_type:
            device_type_detected = device_type[id]
        else:
            LOGGER.warning("Unknown device type (%s)", id)
        return device_type_detected

    # Get pretty name for a device id
    def get_name_from_id(self, id):
        """Get device name from id."""
        name = ""
        if id in device_name:
            name = device_name[id]
        else:
            for deviceid in device_name:
                LOGGER.error("- device %s -> %s", deviceid, device_name[deviceid])
            LOGGER.warning("Unknown device name (%s)", id)
        return name


class BytesIOSocket:
    """BytesIOSocket."""

    def __init__(self, content):
        """Initialize a BytesIOSocket."""
        self.handle = BytesIO(content)

    def makefile(self, mode):
        """Get handle."""
        return self.handle


@dataclass(frozen=True)
class HTTPResponse:
    """HTTPResponse."""

    status: int
    headers: HTTPMessage
    body: bytes | None


def _parse_response(raw_message: bytes) -> HTTPResponse:
    sock = BytesIOSocket(raw_message)
    # CoreHTTPResponse expects a socket, but BytesIOSocket implements the interface
    response = CoreHTTPResponse(cast(Any, sock))
    response.begin()

    return HTTPResponse(
        status=response.status, headers=response.headers, body=response.read()
    )


_MAXLINE = 65536


class _FakeHTTPRequest(CoreHTTPResponse):
    def _read_status(self):
        # This is the only line that is different for a request vs a response
        # so we fake it.
        line = str(self.fp.readline(_MAXLINE + 1), "iso-8859-1")
        if len(line) > _MAXLINE:
            raise LineTooLong("status line")
        if self.debuglevel > 0:
            print("reply:", repr(line))  # noqa: T201
        if not line:
            raise ValueError("No request line")

        words = line.rstrip("\r\n").split()

        version = words[-1]

        if not version.startswith("HTTP/"):
            if hasattr(self, "_close_conn"):
                # _close_conn is a dynamic attribute added by http.client
                getattr(self, "_close_conn")()
            raise ValueError(line)

        command, path = words[:2]
        self.method = command
        self.path = path

        # Return fake status and reason to keep parsing the message
        return version, 200, ""


@dataclass(frozen=True)
class HTTPRequest:
    """HTTPRequest."""

    method: str
    path: str
    headers: HTTPMessage
    body: bytes | None


def parse_request(raw_request: bytes) -> HTTPRequest:
    """
    Parse a HTTP request sent through the websocket.

    Args:
        raw_request: Websocket message

    Returns:
        The parsed request.

    """
    sock = BytesIOSocket(raw_request)
    # _FakeHTTPRequest inherits from CoreHTTPResponse which expects a socket
    request = _FakeHTTPRequest(cast(Any, sock))
    request.begin()

    return HTTPRequest(
        method=request.method,
        path=request.path,
        headers=request.headers,
        body=request.read(),
    )
