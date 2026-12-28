"""Tests for product changes made at the same time on one gateway."""

import asyncio
import copy
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from custom_components.deltadore_tydom import hub
from custom_components.deltadore_tydom.tydom.tydom_client import (
    TydomClientApiClientCommunicationError,
)

LIGHT = hub.StandaloneAssociationRecipe("light", "Light", "picto")


class _Gateway:
    """Keep the files and products of a gateway that answers after a while."""

    def __init__(self) -> None:
        """Pair four products, the last one still without configuration."""
        self.config = {
            "endpoints": [{"id_device": item, "id_endpoint": 1} for item in (1, 2, 3)],
            "groups": [{"id": 9, "type": "user"}],
        }
        self.groups = {
            "groups": [
                {
                    "id": 9,
                    "devices": [
                        {"id": item, "endpoints": [{"id": 1}]} for item in (1, 2, 3)
                    ],
                }
            ]
        }
        self.products = {1, 2, 3, 4}
        self.refused = None
        self.refusing = asyncio.Event()

    @property
    def configured(self) -> tuple[set[int], set[int]]:
        """Return the products of each file."""
        return (
            {endpoint["id_device"] for endpoint in self.config["endpoints"]},
            {
                member["id"]
                for group in self.groups["groups"]
                for member in group["devices"]
            },
        )


class _Client:
    """One connection to the gateway; two config entries have one each."""

    def __init__(self, gateway: _Gateway, mac: str = "001122AABBCC") -> None:
        """Connect to a gateway."""
        self._gateway = gateway
        self._mac = mac

    async def get_config_file_document(self) -> dict:
        """Return the configuration file."""
        await asyncio.sleep(0)
        return copy.deepcopy(self._gateway.config)

    async def get_groups_file_document(self) -> dict:
        """Return the groups file."""
        await asyncio.sleep(0)
        return copy.deepcopy(self._gateway.groups)

    async def post_config_file_document(self, document: dict) -> None:
        """Replace the configuration file."""
        await asyncio.sleep(0)
        self._gateway.config = copy.deepcopy(document)

    async def post_groups_file_document(self, document: dict) -> None:
        """Replace the groups file."""
        await asyncio.sleep(0)
        self._gateway.groups = copy.deepcopy(document)

    async def delete_device(self, device_id: str) -> None:
        """Unpair one product, unless the gateway refuses."""
        await asyncio.sleep(0)
        if int(device_id) == self._gateway.refused:
            self._gateway.refusing.set()
            raise TydomClientApiClientCommunicationError("refused")
        self._gateway.products.discard(int(device_id))

    async def has_device(self, device_id: str) -> bool:
        """Return whether a product is still paired."""
        await asyncio.sleep(0)
        return int(device_id) in self._gateway.products


def _device(client: _Client, device_id: int) -> SimpleNamespace:
    """Return a product as seen through one connection."""
    return SimpleNamespace(_id=str(device_id), _endpoint="1", _tydom_client=client)


class SimultaneousProductChangeTests(IsolatedAsyncioTestCase):
    """Start two changes together, and expect the result of both."""

    def setUp(self) -> None:
        """Start without a lock from another event loop."""
        patcher = patch.dict(hub._FILE_LOCKS, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gateway = _Gateway()
        self.client = _Client(self.gateway)

    async def test_two_removals(self) -> None:
        """Neither product stays in the files."""
        await asyncio.gather(
            hub.remove_product_association(_device(self.client, 1)),
            hub.remove_product_association(_device(self.client, 2)),
        )
        self.assertEqual(self.gateway.configured, ({3}, {3}))
        self.assertEqual(self.gateway.products, {3, 4})

    async def test_removal_and_pairing_from_two_config_entries(self) -> None:
        """The two entries of one gateway can write its MAC address differently."""
        other = _Client(self.gateway, self.client._mac.lower())
        await asyncio.gather(
            hub.remove_product_association(_device(self.client, 1)),
            hub.configure_standalone_product(_device(other, 4), LIGHT, None),
        )
        self.assertEqual(self.gateway.configured, ({2, 3, 4}, {2, 3}))

    async def test_failed_removal_is_undone_before_the_next_change(self) -> None:
        """The second change does not start from the first one's failed version."""
        self.gateway.refused = 1

        async def remove_during_the_undo() -> None:
            await self.gateway.refusing.wait()
            await hub.remove_product_association(_device(self.client, 2))

        results = await asyncio.gather(
            hub.remove_product_association(_device(self.client, 1)),
            remove_during_the_undo(),
            return_exceptions=True,
        )
        self.assertIsInstance(results[0], TydomClientApiClientCommunicationError)
        self.assertIsNone(results[1])
        self.assertEqual(self.gateway.configured, ({1, 3}, {1, 3}))

    async def test_two_channels_of_one_new_product(self) -> None:
        """Both channels end up in one group."""
        product = hub.GROUPABLE_ASSOCIATION_BY_LABEL["TYXIA 2600"]
        first, second = _device(self.client, 4), _device(self.client, 4)
        second._endpoint = "2"
        await asyncio.gather(
            hub.configure_groupable_product(first, product, "Bouton A"),
            hub.configure_groupable_product(second, product, "Bouton B"),
        )
        self.assertEqual(
            [group["devices"] for group in self.gateway.groups["groups"][1:]],
            [[{"id": 4, "endpoints": [{"id": 1}, {"id": 2}]}]],
        )

    async def test_another_gateway_does_not_wait(self) -> None:
        """A change stuck on one gateway leaves the others usable."""
        silent = _Client(_Gateway(), "001122DDEEFF")
        silent.get_config_file_document = asyncio.Event().wait
        stuck = asyncio.create_task(hub.remove_product_association(_device(silent, 1)))
        self.addCleanup(stuck.cancel)
        await asyncio.sleep(0)
        await asyncio.wait_for(
            hub.remove_product_association(_device(self.client, 1)), timeout=1
        )
        self.assertEqual(self.gateway.configured, ({2, 3}, {2, 3}))
