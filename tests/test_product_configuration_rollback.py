"""Tests for the gateway files left behind when a product change fails."""

import copy
from functools import partial
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from custom_components.deltadore_tydom.hub import (
    configure_tyxia_2600_interrupter,
    remove_product_association,
)
from custom_components.deltadore_tydom.tydom.tydom_client import (
    TydomClientApiClientCommunicationError,
)
from custom_components.deltadore_tydom.tydom.tydom_devices import TydomRemoteControl

NEWER_ENDPOINT = {"id_device": 7, "id_endpoint": 1}
NEWER_MEMBERSHIP = {"id": 85, "devices": [{"id": 7, "endpoints": [{"id": 1}]}]}


class _Gateway:
    """Keep the files and products of a gateway that can fail one request."""

    def __init__(self, endpoints: list[int], failing: str, applied: bool) -> None:
        """Pair product 42 and choose which request fails.

        ``applied`` tells whether the gateway carried out the failing request
        and only its reply was lost, or refused it.
        """
        self.config = {
            "endpoints": [
                {"id_device": 42, "id_endpoint": endpoint} for endpoint in endpoints
            ],
            "groups": [{"id": 84, "type": "relatedendpoints"}] if endpoints else [],
        }
        self.groups = {
            "groups": [
                {
                    "id": 84,
                    "devices": [
                        {"id": 42, "endpoints": [{"id": item} for item in endpoints]}
                    ],
                }
            ]
            if endpoints
            else []
        }
        self.products = {"42"}
        self.original = copy.deepcopy((self.config, self.groups))
        self.last_read = {}
        self.files_after_failure = None
        self.inventory_available = True
        self.config_readable = True
        self.failing = failing
        self.after_failure = lambda: None
        self._applied = applied

    @property
    def files(self) -> tuple[dict, dict]:
        """Return both files as the gateway stores them."""
        return self.config, self.groups

    def add_product(self, *names: str) -> None:
        """Add product 7 to the given files, as another application would."""
        if "config" in names:
            self.config["endpoints"].append(NEWER_ENDPOINT)
        if "groups" in names:
            self.groups["groups"].append(NEWER_MEMBERSHIP)

    def _request(self, name: str, apply) -> None:
        """Carry out one request, failing the chosen one the first time."""
        if name != self.failing:
            apply()
            return
        self.failing = ""
        if self._applied:
            apply()
        self.after_failure()
        self.files_after_failure = copy.deepcopy(self.files)
        raise TydomClientApiClientCommunicationError(name)

    async def get_config_file_document(self) -> dict:
        """Return the configuration file."""
        if not self.config_readable:
            raise TydomClientApiClientCommunicationError("unreadable")
        self.last_read["config"] = copy.deepcopy(self.config)
        return copy.deepcopy(self.config)

    async def get_groups_file_document(self) -> dict:
        """Return the groups file."""
        self.last_read["groups"] = copy.deepcopy(self.groups)
        return copy.deepcopy(self.groups)

    async def post_config_file_document(self, document: dict) -> None:
        """Replace the configuration file."""
        self._request(
            "config", lambda: setattr(self, "config", copy.deepcopy(document))
        )

    async def post_groups_file_document(self, document: dict) -> None:
        """Replace the groups file."""
        self._request(
            "groups", lambda: setattr(self, "groups", copy.deepcopy(document))
        )

    async def delete_device(self, device_id: str) -> None:
        """Unpair one product."""
        self._request("delete", lambda: self.products.discard(device_id))

    async def has_device(self, device_id: str) -> bool:
        """Return whether a product is still paired."""
        if not self.inventory_available:
            raise TydomClientApiClientCommunicationError("inventory")
        return device_id in self.products


async def _remove_standalone(gateway: _Gateway) -> None:
    """Remove a product that has no dedicated association group."""
    await remove_product_association(SimpleNamespace(_id="42", _tydom_client=gateway))


async def _remove_grouped(gateway: _Gateway) -> None:
    """Remove a product together with its dedicated association group."""
    await remove_product_association(
        SimpleNamespace(_id="42", association_group_id="84", _tydom_client=gateway)
    )


async def _remove_button(gateway: _Gateway) -> None:
    """Remove one button while its sibling stays configured."""
    await remove_product_association(
        TydomRemoteControl(
            gateway,
            "42_1",
            "42",
            "Button 1",
            "remoteControl",
            "1",
            None,
            None,
            {"physical_device_id": "42", "group_id": "84", "button_number": 1},
        )
    )


async def _configure(gateway: _Gateway) -> None:
    """Configure the first button of a newly paired wall switch."""
    await configure_tyxia_2600_interrupter(
        SimpleNamespace(_id="42", _endpoint="1", _tydom_client=gateway), "Bouton A"
    )


REMOVALS = {"standalone": _remove_standalone, "grouped": _remove_grouped}
CHANGES = {
    **{name: (change, [1, 2]) for name, change in REMOVALS.items()},
    "button": (_remove_button, [1, 2]),
    "configure": (_configure, []),
}


class ProductConfigurationRollbackTests(IsolatedAsyncioTestCase):
    """Undo a failed change in both gateway files, but never a newer one."""

    async def test_failed_write_restores_both_files(self) -> None:
        """A write is undone even when only its reply was lost."""
        for name, (change, endpoints) in CHANGES.items():
            for failing in ("config", "groups"):
                for applied in (True, False):
                    with self.subTest(change=name, failing=failing, applied=applied):
                        gateway = _Gateway(endpoints, failing, applied)

                        with self.assertRaisesRegex(
                            TydomClientApiClientCommunicationError, failing
                        ):
                            await change(gateway)

                        self.assertEqual(gateway.files, gateway.original)
                        self.assertEqual(gateway.products, {"42"})
                        # Home Assistant keeps what it read last.
                        self.assertEqual(
                            (gateway.last_read["config"], gateway.last_read["groups"]),
                            gateway.original,
                        )

    async def test_failed_write_keeps_a_newer_change(self) -> None:
        """A file changed by someone else since our write is left untouched.

        Our own change then stays in that file, even though the other one is
        restored.
        """
        for name, (change, endpoints) in CHANGES.items():
            for failing, changed in (
                ("config", "config"),
                ("groups", "groups"),
                ("groups", "config"),
            ):
                for applied in (True, False):
                    with self.subTest(
                        change=name, failing=failing, changed=changed, applied=applied
                    ):
                        gateway = _Gateway(endpoints, failing, applied)
                        gateway.after_failure = partial(gateway.add_product, changed)

                        with self.assertRaisesRegex(
                            TydomClientApiClientCommunicationError, failing
                        ):
                            await change(gateway)

                        config, groups = gateway.original
                        if changed == "config":
                            config = gateway.files_after_failure[0]
                            self.assertIn(NEWER_ENDPOINT, config["endpoints"])
                        else:
                            groups = gateway.files_after_failure[1]
                            self.assertIn(NEWER_MEMBERSHIP, groups["groups"])
                        self.assertEqual(gateway.files, (config, groups))

    async def test_lost_delete_reply_completes_the_removal(self) -> None:
        """A product that is gone must not come back in the files."""
        for name, remove in REMOVALS.items():
            with self.subTest(removal=name):
                gateway = _Gateway([1, 2], "delete", applied=True)

                await remove(gateway)

                self.assertEqual(gateway.products, set())
                self.assertEqual(
                    gateway.files, ({"endpoints": [], "groups": []}, {"groups": []})
                )

    async def test_refused_delete_restores_both_files(self) -> None:
        """A product that is still paired keeps its configuration."""
        for name, remove in REMOVALS.items():
            for inventory_available in (True, False):
                with self.subTest(removal=name, inventory=inventory_available):
                    gateway = _Gateway([1, 2], "delete", applied=False)
                    gateway.inventory_available = inventory_available

                    with self.assertRaisesRegex(
                        TydomClientApiClientCommunicationError, "delete"
                    ):
                        await remove(gateway)

                    self.assertEqual(gateway.files, gateway.original)

    async def test_refused_delete_keeps_a_newer_change(self) -> None:
        """A newer change is kept, even if product 42 stays out of its file."""
        for name, remove in REMOVALS.items():
            for changed in (("config", "groups"), ("groups",)):
                with self.subTest(removal=name, changed=changed):
                    gateway = _Gateway([1, 2], "delete", applied=False)
                    gateway.after_failure = partial(gateway.add_product, *changed)

                    with self.assertRaisesRegex(
                        TydomClientApiClientCommunicationError, "delete"
                    ):
                        await remove(gateway)

                    self.assertEqual(gateway.products, {"42"})
                    self.assertEqual(
                        gateway.config,
                        {"endpoints": [NEWER_ENDPOINT], "groups": []}
                        if "config" in changed
                        else gateway.original[0],
                    )
                    self.assertEqual(gateway.groups, {"groups": [NEWER_MEMBERSHIP]})

    async def test_unreadable_file_is_restored_only_if_acknowledged(self) -> None:
        """Without a reading, only an acknowledged write is known to be ours."""
        for name, remove in REMOVALS.items():
            for failing in ("delete", "config"):
                with self.subTest(removal=name, failing=failing):
                    gateway = _Gateway([1, 2], failing, applied=failing == "config")
                    gateway.after_failure = partial(
                        setattr, gateway, "config_readable", False
                    )

                    with self.assertRaisesRegex(
                        TydomClientApiClientCommunicationError, failing
                    ):
                        await remove(gateway)

                    self.assertEqual(
                        gateway.files,
                        gateway.original
                        if failing == "delete"
                        else gateway.files_after_failure,
                    )

    async def test_retry_cleans_up_after_an_unknown_delete(self) -> None:
        """Files restored for a product that is gone can be removed again."""
        for name, remove in REMOVALS.items():
            with self.subTest(removal=name):
                gateway = _Gateway([1, 2], "delete", applied=True)
                gateway.inventory_available = False
                with self.assertRaisesRegex(
                    TydomClientApiClientCommunicationError, "delete"
                ):
                    await remove(gateway)
                self.assertEqual(gateway.files, gateway.original)

                # The gateway may refuse to delete a product it no longer has.
                gateway.inventory_available = True
                gateway.failing = "delete"
                await remove(gateway)

                self.assertEqual(
                    gateway.files, ({"endpoints": [], "groups": []}, {"groups": []})
                )
