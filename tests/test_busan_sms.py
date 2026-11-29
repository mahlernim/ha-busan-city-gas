"""Busan member login with synthetic responses only."""

import json
from unittest.mock import AsyncMock, Mock, patch

import pytest
from test_ha import entry

from custom_components.busan_city_gas.config_flow import GasConfigFlow
from custom_components.busan_city_gas.coordinator import AccountCoordinator
from custom_components.busan_city_gas.portal import AuthenticationError, PortalClient

CONTRACTS = '<script>f({BPNO:"12"})</script><input id="list_cano_0" value="34"><input id="list_cano_1" value="56">'


class FakePortal:
    def __init__(self, flag):
        self.flag = flag
        self.calls = []
        self.jars = []
        self.expired = False

    async def request(self, client, path, data=None):
        self.calls.append(path.rsplit("/", 1)[1])
        self.jars.append(client.session.cookie_jar)
        if path.endswith("/login.do"):
            return ""
        if path.endswith("/loginProcess.do"):
            return json.dumps({"errCd": "S", "confirmYn": self.flag})
        if path.endswith("/confirmSms.do"):
            return json.dumps(
                {"code": 999 if self.expired else 200 if data == {"confirm_sms": "012345"} else 400}
            )
        if path.endswith("/sendConfirmSms.do"):
            assert data == {}
            return '{"code":200}'
        assert path.endswith("/selfRead.do") and client.authenticated
        return CONTRACTS


async def begin(flow):
    await flow.async_step_credentials({"username": "test", "password": "fake"})
    await flow.login_task
    return await flow.async_step_login_result()


@pytest.mark.parametrize("flag", ["N", "Y", "", None])
async def test_config_sms_and_authenticated_handoff(hass, monkeypatch, flag):
    fake = FakePortal(flag)

    async def request(client, path, data=None):
        return await fake.request(client, path, data)

    monkeypatch.setattr(PortalClient, "_request", request)
    flow = GasConfigFlow()
    flow.hass, flow.context = hass, {"source": "user"}
    result = await begin(flow)
    if flag != "N":
        assert result["step_id"] == "busan_sms"
        assert fake.calls == ["login.do", "loginProcess.do"]
        assert (await flow.async_step_busan_sms({"otp": "12"}))["errors"]["base"] == "invalid_otp"
        assert "confirmSms.do" not in fake.calls
        assert (await flow.async_step_busan_sms({"otp": "111111"}))["errors"][
            "base"
        ] == "invalid_otp"
        flow.sms_deadline = 0
        assert (await flow.async_step_busan_sms({"otp": "012345"}))["errors"][
            "base"
        ] == "sms_code_expired"
        assert (await flow.async_step_busan_sms({"resend": True}))["step_id"] == "busan_sms"
        assert fake.calls == ["login.do", "loginProcess.do", "confirmSms.do", "sendConfirmSms.do"]
        result = await flow.async_step_busan_sms({"otp": "012345"})
    assert result["step_id"] == "contracts"
    assert fake.calls.count("selfRead.do") == fake.calls.count("loginProcess.do") == 1
    assert all(jar is fake.jars[0] for jar in fake.jars)
    item = entry()
    flow.context["unique_id"] = item.unique_id
    flow.selected = flow.contracts
    result = await flow.async_step_summary({})
    assert "otp" not in result["data"]
    runtime = AccountCoordinator(hass, item)
    try:
        assert runtime.session.cookie_jar is fake.jars[0]
        await runtime.client.contracts()
        assert fake.calls.count("loginProcess.do") == 1
    finally:
        await runtime.session.close()


async def test_cancel_or_expired_challenge(hass, monkeypatch):
    for cancel in (True, False):
        fake = FakePortal("Y")

        async def request(client, path, data=None):
            return await fake.request(client, path, data)

        monkeypatch.setattr(PortalClient, "_request", request)
        flow = GasConfigFlow()
        flow.hass, flow.context = hass, {"source": "user"}
        assert (await begin(flow))["step_id"] == "busan_sms"
        if not cancel:
            fake.expired = True
            assert (await flow.async_step_busan_sms({"otp": "012345"}))[
                "reason"
            ] == "sms_session_expired"
        flow.async_remove()
        assert flow.busan_jar is None
        assert "selfRead.do" not in fake.calls and "sendConfirmSms.do" not in fake.calls


@pytest.mark.parametrize("same_account", [True, False])
async def test_expiry_then_user_initiated_reauth(hass, monkeypatch, same_account):
    item = entry()
    runtime = AccountCoordinator(hass, item)
    try:
        runtime.client.authenticated = True
        runtime.client._request = AsyncMock(side_effect=AuthenticationError("reauth_required"))
        notify = Mock()
        runtime.client.on_session_expired = notify
        for _ in range(3):
            with pytest.raises(AuthenticationError):
                await runtime.client.contracts()
        notify.assert_called_once_with()
        assert runtime.client._request.await_count == 1
    finally:
        await runtime.session.close()
    flow = GasConfigFlow()
    flow.hass, flow.context = hass, {"source": "reauth", "entry_id": item.entry_id}
    fake = FakePortal("Y")

    async def request(client, path, data=None):
        return await fake.request(client, path, data)

    monkeypatch.setattr(PortalClient, "_request", request)
    with patch.object(flow, "_get_reauth_entry", return_value=item):
        assert (await flow.async_step_reauth(item.data))["step_id"] == "reauth_confirm"
        assert not fake.calls
        await flow.async_step_reauth_confirm({"password": "fake"})
        await flow.login_task
        assert (await flow.async_step_login_result())["step_id"] == "busan_sms"
        if same_account:
            from dataclasses import asdict

            from custom_components.busan_city_gas.portal import contracts_from_html

            selected = asdict(contracts_from_html(CONTRACTS)[1])
            from custom_components.busan_city_gas import update_listener

            hass.config_entries._entries[item.entry_id] = item
            hass.config_entries.async_update_entry(
                item, data={**item.data, "contracts": [selected]}
            )
            item.add_update_listener(update_listener)
            with patch.object(
                hass.config_entries, "async_reload", new_callable=AsyncMock
            ) as reload:
                result = await flow.async_step_busan_sms({"otp": "012345"})
                await hass.async_block_till_done()
                assert result["reason"] == "reauth_successful"
                assert item.data["contracts"] == [selected]
                reload.assert_awaited_once_with(item.entry_id)
                reload.reset_mock()
                # The same password and contracts must still hand off a fresh session once.
                await flow.async_step_login_result()
                await hass.async_block_till_done()
                reload.assert_awaited_once_with(item.entry_id)
            runtime = AccountCoordinator(hass, item)
            try:
                assert runtime.client.authenticated
                assert runtime.session.cookie_jar is fake.jars[0]
            finally:
                await runtime.session.close()
        else:
            assert (await flow.async_step_busan_sms({"otp": "012345"}))["reason"] == "wrong_account"
        assert fake.calls.count("loginProcess.do") == 1


async def test_repeated_coordinator_updates_do_not_login(hass):
    from homeassistant.exceptions import ConfigEntryAuthFailed
    from test_ha import make_runtime

    runtime = await make_runtime(hass)
    runtime._fetch_tariff = AsyncMock()  # Public tariff is unrelated to account auth.
    runtime.client.authenticated = True
    runtime.client._request = AsyncMock(side_effect=AuthenticationError("reauth_required"))
    notify = Mock()
    runtime.client.on_session_expired = notify
    try:
        for _ in range(3):
            with pytest.raises(ConfigEntryAuthFailed):
                await runtime._async_update_data()
        notify.assert_called_once_with()
        assert runtime.client._request.await_count == 1
        assert "/read/" in runtime.client._request.await_args.args[0]
    finally:
        await runtime.shutdown()
