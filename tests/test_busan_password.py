"""Busan password consent and one-click reauth, using only synthetic accounts."""

from dataclasses import asdict
from functools import partial
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from test_busan_sms import CONTRACTS, FakePortal
from test_ha import entry

from custom_components.busan_city_gas import _busan_settings, update_listener
from custom_components.busan_city_gas.config_flow import GasConfigFlow, GasOptionsFlow
from custom_components.busan_city_gas.const import DOMAIN
from custom_components.busan_city_gas.coordinator import AccountCoordinator
from custom_components.busan_city_gas.diagnostics import async_get_config_entry_diagnostics
from custom_components.busan_city_gas.portal import (
    AuthenticationError,
    PortalClient,
    contracts_from_html,
)


def account(hass, *, saved=False, legacy=False, provider="busan"):
    item = entry({"automatic_submission": True, "automatic_submission_confirmed": True})
    hass.config_entries._entries[item.entry_id] = item
    data = {
        **item.data,
        "provider_id": provider,
        "contracts": [asdict(contracts_from_html(CONTRACTS)[0])],
    }
    if saved:
        data["remember_password"] = True
    elif not legacy:
        data.pop("password")
    hass.config_entries.async_update_entry(item, data=data)
    if provider == "busan":
        item.add_update_listener(partial(update_listener, loaded_settings=_busan_settings(item)))
    return item


def reauth(hass, item):
    flow = GasConfigFlow()
    flow.hass, flow.context = hass, {"source": "reauth", "entry_id": item.entry_id}
    return flow


def options(hass, item):
    flow = GasOptionsFlow()
    flow.hass, flow.handler = hass, item.entry_id
    return flow


@pytest.fixture
def portal(monkeypatch):
    fake = FakePortal("Y")
    fake.passwords = []

    async def request(client, path, data=None):
        if path.endswith("loginProcess.do"):
            fake.passwords.append(data["pw"])
        return await fake.request(client, path, data)

    monkeypatch.setattr(PortalClient, "_request", request)
    return fake


@pytest.mark.parametrize("remember", [False, True])
async def test_new_account_password_storage_is_explicit(hass, portal, remember):
    flow = GasConfigFlow()
    flow.hass, flow.context = hass, {"source": "user"}
    form = await flow.async_step_user({"provider_id": "busan"})
    credentials = form["data_schema"]({"username": "sample", "password": "synthetic-value"})
    assert credentials["remember_password"] is False
    credentials["remember_password"] = remember
    await flow.async_step_credentials(credentials)
    await flow.login_task
    assert (await flow.async_step_login_result())["step_id"] == "busan_sms"
    assert ("password" in flow.credentials) is remember
    await flow.async_step_busan_sms({"otp": "012345"})
    flow.selected = flow.contracts
    result = await flow.async_step_summary({})
    assert result["data"].get("remember_password", False) is remember
    # The previous release expects a password key even without a saved value.
    assert result["data"]["password"] == ("synthetic-value" if remember else "")
    if not remember:
        assert "synthetic-value" not in str(result)
    assert "password" not in str(result["options"])
    assert "012345" not in str(result)
    flow.async_remove()
    assert not flow.credentials


async def test_manager_one_click_uses_password_only_after_user_action(hass, portal, caplog):
    item = account(hass, saved=True)
    manager = hass.config_entries.flow
    with (
        patch("homeassistant.config_entries._async_get_flow_handler", return_value=GasConfigFlow),
        patch.object(hass.config_entries, "async_reload", new_callable=AsyncMock) as reload,
    ):
        menu = await manager.async_init(
            DOMAIN, context={"source": "reauth", "entry_id": item.entry_id}, data=item.data
        )
        flow_id = menu["flow_id"]
        assert menu["type"] == "menu"
        assert menu["menu_options"] == ["busan_use_saved", "reauth_confirm"]
        assert item.data["password"] not in str(menu)
        assert not portal.calls
        progress = await manager.async_configure(flow_id, {"next_step_id": "busan_use_saved"})
        assert progress["type"] == "progress"
        await hass.async_block_till_done()
        sms = await manager.async_configure(flow_id)
        assert sms["step_id"] == "busan_sms"
        assert portal.passwords == ["test-pass"]
        assert portal.calls == ["login.do", "loginProcess.do"]
        assert "test-pass" not in str(sms)
        retry = await manager.async_configure(flow_id, {"otp": "111111"})
        assert retry["errors"] == {"base": "invalid_otp"}
        assert not reload.called
        done = await manager.async_configure(flow_id, {"otp": "012345"})
        assert done["reason"] == "reauth_successful"
        await hass.async_block_till_done()
        reload.assert_awaited_once_with(item.entry_id)
    assert portal.calls == [
        "login.do",
        "loginProcess.do",
        "confirmSms.do",
        "confirmSms.do",
        "selfRead.do",
    ]
    assert "test-pass" not in caplog.text and "012345" not in caplog.text
    assert "test-pass" not in str(await async_get_config_entry_diagnostics(hass, item))
    assert "012345" not in str(item.data)
    runtime = AccountCoordinator(hass, item)
    try:
        assert runtime.client.authenticated and not runtime.client.password
        assert runtime.session.cookie_jar is portal.jars[0]
    finally:
        await runtime.session.close()


@pytest.mark.parametrize("legacy", [True, False])
async def test_blank_password_needs_explicit_legacy_consent(hass, portal, legacy):
    item = account(hass, legacy=legacy)
    flow = reauth(hass, item)
    form = await flow.async_step_reauth(item.data)
    assert form["step_id"] == "reauth_confirm"
    assert "test-pass" not in str(form)
    if not legacy:
        with pytest.raises(vol.Invalid):
            form["data_schema"]({"remember_password": True})
        assert (await flow.async_step_reauth_confirm({"remember_password": True}))["errors"]
        assert not portal.calls
        return
    assert form["data_schema"]({}) == {"remember_password": False}
    assert (await flow.async_step_reauth_confirm({}))["errors"]["base"] == "password_required"
    assert not portal.calls
    first = await flow.async_step_reauth_confirm({"remember_password": True})
    second = await flow.async_step_reauth_confirm({"remember_password": True})
    assert first["progress_task"] is second["progress_task"]
    await flow.login_task
    assert (await flow.async_step_login_result())["step_id"] == "busan_sms"
    assert "remember_password" not in item.data
    assert portal.passwords == ["test-pass"]
    with patch.object(hass.config_entries, "async_reload", new_callable=AsyncMock) as reload:
        assert (await flow.async_step_busan_sms({"otp": "012345"}))["reason"] == "reauth_successful"
        await hass.async_block_till_done()
        reload.assert_awaited_once_with(item.entry_id)
    assert item.data["remember_password"] and item.data["password"] == "test-pass"


@pytest.mark.parametrize("remember", [False, True])
async def test_bad_saved_password_requires_manual_login_and_matching_contract(
    hass, portal, remember
):
    item = account(hass, saved=True)
    original = dict(item.data)
    flow = reauth(hass, item)
    await flow.async_step_reauth(item.data)
    with patch.object(
        PortalClient, "login", side_effect=AuthenticationError("invalid_auth")
    ) as login:
        await flow.async_step_busan_use_saved()
        await flow.login_task
        manual = await flow.async_step_login_result()
        assert manual["step_id"] == "reauth_confirm"
        assert manual["errors"]["base"] == "invalid_auth"
        assert "password" not in flow.credentials
        assert "test-pass" not in str(manual)
        with pytest.raises(vol.Invalid):
            manual["data_schema"]({"remember_password": True})
        login.assert_awaited_once()
    await flow.async_step_reauth_confirm(
        {"password": "new-synthetic", "remember_password": remember}
    )
    await flow.login_task
    assert (await flow.async_step_login_result())["step_id"] == "busan_sms"
    assert portal.passwords == ["new-synthetic"]
    assert item.data == original
    assert (await flow.async_step_busan_sms({"otp": "000000"}))["errors"]["base"] == "invalid_otp"
    assert item.data == original
    with patch.object(hass.config_entries, "async_reload", new_callable=AsyncMock) as reload:
        assert (await flow.async_step_busan_sms({"otp": "012345"}))["reason"] == "reauth_successful"
        await hass.async_block_till_done()
        reload.assert_awaited_once_with(item.entry_id)
    assert item.data["password"] == ("new-synthetic" if remember else "")
    assert ("remember_password" in item.data) is remember
    assert item.data["contracts"] == original["contracts"]


async def test_settings_allow_legacy_consent_and_immediate_removal_without_reload(hass, portal):
    item = account(hass, legacy=True)
    before = item.options
    manager = hass.config_entries.options
    with (
        patch("homeassistant.config_entries._async_get_flow_handler", return_value=GasConfigFlow),
        patch.object(hass.config_entries, "async_reload", new_callable=AsyncMock) as reload,
    ):
        for enable in (True, False):
            menu = await manager.async_init(item.entry_id)
            assert "busan_password" in menu["menu_options"]
            form = await manager.async_configure(
                menu["flow_id"], {"next_step_id": "busan_password"}
            )
            assert "test-pass" not in str(form)
            assert form["data_schema"]({})["remember_password"] is not enable
            done = await manager.async_configure(menu["flow_id"], {"remember_password": enable})
            assert done["type"] == "create_entry"
            assert "test-pass" not in str(done)
            assert item.options == before
            assert item.data["password"] == ("test-pass" if enable else "")
            assert ("remember_password" in item.data) is enable
            await hass.async_block_till_done()
            reload.assert_not_awaited()
        assert not portal.calls
        assert "busan_password" not in (await options(hass, item).async_step_menu())["menu_options"]
        hass.config_entries.async_update_entry(item, options={"contracts": {}})
        await hass.async_block_till_done()
        reload.assert_awaited_once_with(item.entry_id)


async def test_empty_compatibility_value_never_allows_password_reuse(hass, portal):
    item = account(hass, saved=True)
    await options(hass, item).async_step_busan_password({"remember_password": False})
    assert item.data["password"] == ""
    assert "test-pass" not in str(item.data)
    flow = reauth(hass, item)
    form = await flow.async_step_reauth(item.data)
    assert form["step_id"] == "reauth_confirm"
    with pytest.raises(vol.Invalid):
        form["data_schema"]({"remember_password": True})
    result = await flow.async_step_reauth_confirm({"remember_password": True})
    assert result["errors"]["base"] == "password_required"
    assert not portal.calls


@pytest.mark.parametrize("during_sms", [False, True])
async def test_removal_wins_over_stale_sign_in(hass, portal, during_sms):
    item = account(hass, saved=True)
    flow = reauth(hass, item)
    await flow.async_step_reauth(item.data)
    with patch.object(hass.config_entries, "async_reload", new_callable=AsyncMock) as reload:
        if during_sms:
            a = await flow.async_step_busan_use_saved()
            b = await flow.async_step_busan_use_saved()
            assert a["progress_task"] is b["progress_task"]
            await flow.login_task
            assert (await flow.async_step_login_result())["step_id"] == "busan_sms"
        await options(hass, item).async_step_busan_password({"remember_password": False})
        if during_sms:
            done = await flow.async_step_busan_sms({"otp": "012345"})
            assert portal.passwords == ["test-pass"]
        else:
            done = await flow.async_step_busan_use_saved()
            assert not portal.calls
        assert done["step_id"] == "reauth_confirm"
        assert done["errors"]["base"] == "busan_password_changed"
        assert not flow.credentials and flow.busan_jar is None
        assert "confirmSms.do" not in portal.calls
        assert "sendConfirmSms.do" not in portal.calls
        assert item.data["password"] == "" and "remember_password" not in item.data
        assert not hass.data.get(f"{DOMAIN}_busan_sessions")
        await hass.async_block_till_done()
        reload.assert_not_awaited()


@pytest.mark.parametrize("saved", [True, False])
async def test_restart_does_not_log_in_even_if_saved(hass, portal, saved):
    item = account(hass, saved=saved)
    runtime = AccountCoordinator(hass, item)
    try:
        assert not runtime.client.password
        for _ in range(2):
            with pytest.raises(AuthenticationError, match="reauth_required"):
                await runtime.client.contracts()
        assert not portal.calls
    finally:
        await runtime.session.close()


async def test_other_sk_provider_keeps_password_without_busan_controls(hass, portal):
    item = account(hass, legacy=True, provider="koone")
    setup = GasConfigFlow()
    setup.hass, setup.context = hass, {"source": "user"}
    form = await setup.async_step_user({"provider_id": "koone"})
    assert "remember_password" not in form["data_schema"].schema
    form = await reauth(hass, item).async_step_reauth(item.data)
    assert set(form["data_schema"].schema) == {"password"}
    menu = await options(hass, item).async_step_menu()
    assert "busan_password" not in menu["menu_options"]
    assert (await options(hass, item).async_step_busan_password({}))["type"] == "abort"
    runtime = AccountCoordinator(hass, item)
    try:
        assert runtime.client.password == "test-pass"
    finally:
        await runtime.session.close()
    assert not portal.calls


async def test_legacy_approval_in_options_updates_open_flow_without_login(hass, portal):
    item = account(hass, legacy=True)
    flow = reauth(hass, item)
    assert (await flow.async_step_reauth(item.data))["step_id"] == "reauth_confirm"
    portal.flag = "N"
    with patch.object(hass.config_entries, "async_reload", new_callable=AsyncMock) as reload:
        await options(hass, item).async_step_busan_password({"remember_password": True})
        await hass.async_block_till_done()
        result = await flow.async_step_reauth_confirm({"remember_password": False})
        assert result["step_id"] == "busan_reauth"
        assert not portal.calls
        reload.assert_not_awaited()
        await flow.async_step_busan_use_saved()
        await flow.login_task
        done = await flow.async_step_login_result()
        assert done["reason"] == "reauth_successful"
        await hass.async_block_till_done()
        reload.assert_awaited_once_with(item.entry_id)
    assert portal.calls == ["login.do", "loginProcess.do", "selfRead.do"]


@pytest.mark.parametrize("cancel", [True, False])
async def test_cancel_or_contract_mismatch_preserves_existing_password(hass, portal, cancel):
    item = account(hass, saved=True)
    before = dict(item.data)
    flow = reauth(hass, item)
    await flow.async_step_reauth(item.data)
    manual = await flow.async_step_reauth_confirm()
    assert manual["data_schema"]({"password": "changed"})["remember_password"] is True
    assert "test-pass" not in str(manual)
    await flow.async_step_reauth_confirm({"password": "changed", "remember_password": True})
    await flow.login_task
    assert (await flow.async_step_login_result())["step_id"] == "busan_sms"
    if not cancel:
        wrong_contract = contracts_from_html(CONTRACTS)[1]
        with patch.object(PortalClient, "contracts", return_value=[wrong_contract]):
            result = await flow.async_step_busan_sms({"otp": "012345"})
            assert result["reason"] == "wrong_account"
    flow.async_remove()
    assert not flow.credentials
    assert item.data == before
    assert not hass.data.get(f"{DOMAIN}_busan_sessions")
    assert portal.passwords == ["changed"]
