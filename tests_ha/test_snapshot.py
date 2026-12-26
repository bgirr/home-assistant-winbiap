"""Last-known data survives outages, partial failures and HA restarts."""

import asyncio
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.winbiap.api import (
    WinBiapCannotConnect,
    WinBiapInvalidAuth,
    WinBiapUnsupportedPage,
)
from custom_components.winbiap.coordinator import WinBiapCoordinator
from custom_components.winbiap.models import (
    WinBiapAccount,
    WinBiapBalance,
    WinBiapLoan,
    WinBiapReservation,
    WinBiapWishlistItem,
)
from custom_components.winbiap.snapshot import decode_account, encode_account

ACCOUNT = WinBiapAccount(
    loans=(WinBiapLoan("book", "Synthetic title", date(2030, 1, 2), renewable=False),),
    reservations=(
        WinBiapReservation("reserved", "Synthetic", pickup_deadline=date(2030, 1, 3)),
    ),
    fees=WinBiapBalance(Decimal("2.50"), "EUR"),
    wishlist=(WinBiapWishlistItem("wish", "Synthetic"),),
)


def test_snapshot_roundtrip():
    assert decode_account(json.loads(json.dumps(encode_account(ACCOUNT)))) == ACCOUNT
    assert decode_account(encode_account(WinBiapAccount(()))) == WinBiapAccount(())


@pytest.mark.parametrize(
    "error",
    [
        WinBiapCannotConnect("request_failed"),
        WinBiapCannotConnect("http_400", category="http", http_status=400),
        WinBiapCannotConnect(
            "http_429", category="rate_limited", http_status=429, retry_after=7200
        ),
        WinBiapCannotConnect("account_session_expired", category="session_expired"),
        WinBiapUnsupportedPage("browser_verification_required"),
        WinBiapInvalidAuth(),
        TimeoutError(),
    ],
)
def test_outage_restart_recovery_and_real_empty(tmp_path, error):
    async def run():
        hass = HomeAssistant(str(tmp_path))
        entry = SimpleNamespace(
            entry_id="test", async_on_unload=Mock(), async_start_reauth=Mock()
        )
        client = SimpleNamespace(async_get_account=AsyncMock(return_value=ACCOUNT))
        try:
            first = WinBiapCoordinator(hass, entry, client)
            assert await first._async_update_data() == ACCOUNT
            timestamp = first.freshness()["last_successful_update"]
            assert timestamp and not first.freshness()["data_stale"]
            client.async_get_account.side_effect = error
            assert await first._async_update_data() == ACCOUNT
            assert first.freshness()["data_stale"]
            assert first.freshness()["http_status"] == getattr(
                error, "http_status", None
            )
            if getattr(error, "retry_after", 0):
                assert first.update_interval.total_seconds() >= error.retry_after
            assert first.freshness()["last_successful_update"] == timestamp
            restored = WinBiapCoordinator(hass, entry, client)
            assert await restored._async_update_data() == ACCOUNT
            assert restored.freshness()["last_successful_update"] == timestamp
            assert restored.freshness()["data_stale"]
            if isinstance(error, WinBiapInvalidAuth):
                entry.async_start_reauth.assert_called_with(hass)
            if isinstance(error, WinBiapInvalidAuth):
                # Auth failures require reauthentication/reload, no background retry.
                client.async_get_account.reset_mock()
                assert await restored._async_update_data() == ACCOUNT
                client.async_get_account.assert_not_called()
                restored = WinBiapCoordinator(hass, entry, client)
            # Explicit empty data is authoritative, never sticky old loans.
            client.async_get_account.side_effect = None
            client.async_get_account.return_value = WinBiapAccount(
                (), (), WinBiapBalance(Decimal(0), "EUR"), ()
            )
            empty = await restored._async_update_data()
            assert (
                empty.loans == () and empty.reservations == () and empty.wishlist == ()
            )
            assert empty.fees.amount == 0
            assert not restored.freshness()["data_stale"]
            assert restored.refresh_error is None
            assert restored.freshness()["http_status"] is None
        finally:
            await hass.async_stop(force=True)

    asyncio.run(run())


def test_partial_failure_retains_only_failed_sections(tmp_path):
    async def run():
        hass = HomeAssistant(str(tmp_path))
        entry = SimpleNamespace(entry_id="test", async_on_unload=Mock())
        client = SimpleNamespace(async_get_account=AsyncMock(return_value=ACCOUNT))
        try:
            coordinator = WinBiapCoordinator(hass, entry, client)
            await coordinator._async_update_data()
            old_fee_time = coordinator.freshness("fees")["last_successful_update"]
            client.async_get_account.return_value = replace(
                ACCOUNT, loans=(), reservations=(), fees=None, wishlist=None
            )
            data = await coordinator._async_update_data()
            assert data.loans == () and data.reservations == ()
            assert data.fees == ACCOUNT.fees and data.wishlist == ACCOUNT.wishlist
            assert coordinator.stale_sections == {"fees", "wishlist"}
            assert (
                coordinator.freshness("fees")["last_successful_update"] == old_fee_time
            )
            assert not coordinator.freshness()["data_stale"]
        finally:
            await hass.async_stop(force=True)

    asyncio.run(run())


@pytest.mark.parametrize("corrupt", [False, True])
def test_no_snapshot_does_not_invent_zero(tmp_path, corrupt):
    async def run():
        hass = HomeAssistant(str(tmp_path))
        entry = SimpleNamespace(entry_id="test", async_on_unload=Mock())
        client = SimpleNamespace(
            async_get_account=AsyncMock(side_effect=WinBiapCannotConnect())
        )
        try:
            coordinator = WinBiapCoordinator(hass, entry, client)
            if corrupt:
                await coordinator._store.async_save(
                    {"account": {"loans": [{"due_date": "broken"}]}}
                )
            with pytest.raises(UpdateFailed):
                await coordinator._async_update_data()
            assert coordinator._snapshot is None
        finally:
            await hass.async_stop(force=True)

    asyncio.run(run())


def test_recorder_recovery_does_not_claim_successful_poll(tmp_path):
    async def run():
        hass = HomeAssistant(str(tmp_path))
        entry = SimpleNamespace(entry_id="test", async_on_unload=Mock())
        client = SimpleNamespace(
            async_get_account=AsyncMock(side_effect=WinBiapCannotConnect())
        )
        try:
            coordinator = WinBiapCoordinator(hass, entry, client)
            stamp = "2026-09-25T13:55:17+00:00"
            await coordinator._store.async_save(
                {
                    "account": encode_account(ACCOUNT),
                    "section_updated": {"loans": stamp},
                    "section_origins": {"loans": "recorder_recovery"},
                }
            )
            assert await coordinator._async_update_data() == ACCOUNT
            assert coordinator.freshness()["last_successful_update"] is None
            assert coordinator.freshness()["last_known_update"] == stamp
            assert coordinator.freshness()["data_stale"]
        finally:
            await hass.async_stop(force=True)

    asyncio.run(run())


def test_retry_schedule_and_success_reset(tmp_path):
    async def run():
        from datetime import datetime

        hass = HomeAssistant(str(tmp_path))
        entry = SimpleNamespace(entry_id="test", async_on_unload=Mock())
        client = SimpleNamespace(
            async_get_account=AsyncMock(return_value=ACCOUNT), fetch_method="browser"
        )
        try:
            coordinator = WinBiapCoordinator(hass, entry, client)
            await coordinator._async_update_data()
            stamp = coordinator.freshness()["last_successful_update"]
            client.async_get_account.side_effect = WinBiapCannotConnect()
            for minutes in (5, 15, 30, 60, 60):
                assert await coordinator._async_update_data() == ACCOUNT
                assert coordinator.update_interval.total_seconds() == minutes * 60
                assert datetime.fromisoformat(
                    coordinator.next_attempt
                ) > datetime.fromisoformat(coordinator.last_attempt)
                assert coordinator.freshness()["last_successful_update"] == stamp
            client.async_get_account.side_effect = WinBiapCannotConnect(
                category="rate_limited", retry_after=7200
            )
            await coordinator._async_update_data()
            assert coordinator.update_interval.total_seconds() == 7200
            client.async_get_account.side_effect = None
            await coordinator._async_update_data()
            assert coordinator.failure_count == 0
            assert coordinator.update_interval.total_seconds() == 1800
            assert coordinator.freshness()["fetch_method"] == "browser"
        finally:
            await hass.async_stop(force=True)

    asyncio.run(run())


def test_private_browser_session_store_and_entry_removal(tmp_path):
    from unittest.mock import patch

    from homeassistant.helpers.storage import Store

    from custom_components.winbiap import async_remove_entry
    from custom_components.winbiap.api import WinBiapClient
    from custom_components.winbiap.browser import BrowserClient

    async def run():
        hass = HomeAssistant(str(tmp_path))
        store = Store(hass, 1, "winbiap.session.synthetic", private=True)
        client = BrowserClient(
            "https://example.org/demo/",
            "CARD",
            "PASSWORD",
            str(tmp_path),
            session_store=store,
        )
        client._account_url = "https://example.org/demo/user/loans.aspx"
        client._ensure_browser = AsyncMock()
        client._context = SimpleNamespace(
            storage_state=AsyncMock(
                return_value={
                    "cookies": [
                        {
                            "domain": "example.org",
                            "name": "session",
                            "value": "SYNTHETIC_TOKEN",
                        }
                    ],
                    "origins": [],
                }
            )
        )
        try:
            with patch.object(
                WinBiapClient, "async_get_account", AsyncMock(return_value=ACCOUNT)
            ):
                assert await client.async_get_account() == ACCOUNT
            file = tmp_path / ".storage/winbiap.session.synthetic"
            assert file.stat().st_mode & 0o777 == 0o600
            raw = file.read_text()
            assert "PASSWORD" not in raw and "CARD" not in raw
            assert (await store.async_load())["state"]["cookies"][0][
                "value"
            ] == "SYNTHETIC_TOKEN"
            await async_remove_entry(hass, SimpleNamespace(entry_id="synthetic"))
            assert not file.exists()
        finally:
            await hass.async_stop()

    asyncio.run(run())


def test_upgrade_replaces_old_loan_list_on_first_success(tmp_path):
    async def run():
        hass = HomeAssistant(str(tmp_path))
        entry = SimpleNamespace(entry_id="upgrade", async_on_unload=Mock())
        old = replace(
            ACCOUNT,
            loans=(*ACCOUNT.loans, WinBiapLoan("detail", "Notice", date(2029, 12, 27))),
        )
        client = SimpleNamespace(
            async_get_account=AsyncMock(side_effect=[old, TimeoutError(), ACCOUNT])
        )
        try:
            await WinBiapCoordinator(hass, entry, client)._async_update_data()
            upgraded = WinBiapCoordinator(hass, entry, client)
            assert await upgraded._async_update_data() == old
            assert upgraded.freshness()["data_stale"]
            assert await upgraded._async_update_data() == ACCOUNT
            assert not upgraded.freshness()["data_stale"]
            saved = await upgraded._store.async_load()
            assert decode_account(saved["account"]) == ACCOUNT
        finally:
            await hass.async_stop(force=True)

    asyncio.run(run())
