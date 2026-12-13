"""End-to-end simulated portal. All identifiers and responses are synthetic.

Uses real HTTP form serialization, cookie login, reads and exactly one write.
The trace rejects non-loopback requests, even if test URL substitution regresses.
"""

import asyncio
import copy
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web

from custom_components.busan_city_gas import portal, submission_transport
from custom_components.busan_city_gas.model import GasError
from custom_components.busan_city_gas.portal import Contract, PortalClient, opaque
from custom_components.busan_city_gas.provider import PROVIDERS
from custom_components.busan_city_gas.submission import SubmissionManager
from custom_components.busan_city_gas.submission_transport import SubmissionNotSent, build_payload

NOW = datetime(2026, 9, 15, 22, tzinfo=ZoneInfo("Asia/Seoul"))
CONTRACT = Contract(opaque("C000:1111:2222"), "1111", "2222", "Synthetic contract")
FORM = '<script>f({BPNO:"1111"})</script><input id="list_cano_0" value="2222"><input id="list_bpname_0" value="Test Resident">'


class FakePortal:
    mode = "success"
    accepted = None
    reported = None
    form = FORM
    query_fail_after_write = False
    end = "20260918"
    expire_form_once = False
    target = "35"

    def __init__(self):
        self.requests = []
        self.payloads = []
        self.checkpoint = None

    def row(self):
        return {
            "START_DATE": "20260913",
            "END_DATE": self.end,
            "LAST_READINGRESULT": "27",
            "CERAET": "9001",
            "ANLAGE": "3001",
            "ADATSOLL1": "20260917",
            "V_LDO": "01",
            "CANO": "2222",
            "BPNO": "1111",
            "SELF_READ_YN": "Y" if self.accepted is not None else "N",
            "selfReadYn": "Y",
            "CUST_READING_RESULT": self.accepted or self.reported or "0",
        }

    async def handle(self, request):
        self.requests.append(request.path)
        if request.path.endswith("/login.do"):
            return web.Response(text="<html>login</html>")
        if request.path.endswith("/loginProcess.do"):
            data = await request.post()
            assert data["id"] == "test-user" and data["pw"] == "test-password"
            response = web.json_response({"errCd": "S", "confirmYn": "N"})
            response.set_cookie("JSESSIONID", "synthetic-session")
            return response
        if request.path.endswith("/selfRead.do") and self.expire_form_once:
            self.expire_form_once = False
            return web.Response(
                text="<script>parent.location.replace('/busan/login/login.do?returnURL=/busan/read/selfRead.do');</script>"
            )
        assert request.cookies.get("JSESSIONID") == "synthetic-session"
        if request.path.endswith("/selfRead.do"):
            return web.Response(text=self.form)
        if request.path.endswith("/call_EBPP_018.do"):
            if self.query_fail_after_write and self.payloads:
                return web.Response(status=503)
            return web.json_response({"list": [self.row()]})
        assert request.path == submission_transport.SUBMIT_PATH
        assert request.method == "POST"
        assert request.headers["X-Requested-With"] == "XMLHttpRequest"
        assert request.headers["Referer"].endswith(submission_transport.FORM_PATH)
        assert request.content_type == "application/x-www-form-urlencoded"
        if self.checkpoint:
            assert self.checkpoint()["status"] == "pending"
        payload = dict(await request.post())
        self.payloads.append(payload)
        assert payload == {
            "bpno": "1111",
            "name": "Test Resident",
            "cano": "2222",
            "sernr": "9001",
            "addr": "",
            "cust_readingresult": self.target,
            "adatsoll1": "20260917",
            "v_ldo": "01",
            "anlage": "3001",
        }
        if self.mode in {
            "success",
            "drop_after_commit",
            "timeout_after_commit",
            "reject_after_commit",
            "chunked",
        }:
            self.accepted = self.target
        elif self.mode == "lower":
            self.accepted = str(int(self.target) - 1)
        elif self.mode == "higher":
            self.accepted = str(int(self.target) + 1)
        elif self.mode == "reported_unconfirmed":
            self.reported = self.target
        if self.mode.startswith("drop_"):
            request.transport.abort()
            return web.Response()
        if self.mode == "timeout_after_commit":
            await asyncio.sleep(0.15)
        if self.mode in {"reject", "reject_after_commit"}:
            return web.json_response({"result": "N", "message": "PRIVATE SERVER CONTENT"})
        if self.mode == "redirect":
            return web.Response(
                status=302, headers={"Location": "https://must-not-be-followed.invalid/"}
            )
        if self.mode == "http_error":
            return web.Response(status=500, text="PRIVATE SERVER CONTENT")
        if self.mode == "html":
            return web.Response(text='<input type="password" value="PRIVATE SERVER CONTENT">')
        if self.mode == "malformed":
            return web.Response(text="{incomplete")
        if self.mode == "unknown_ack":
            return web.json_response({"result": "UNKNOWN", "message": "PRIVATE SERVER CONTENT"})
        if self.mode == "optimistic_ack":
            return web.json_response({})
        if self.mode == "optimistic_empty_signals":
            return web.json_response({"result": " ", "error": None, "errorCode": "", "errCd": 0})
        if self.mode == "error_signal":
            return web.json_response({"error": "PRIVATE SERVER CONTENT"})
        if self.mode == "alternate_failure_signal":
            return web.json_response({"success": False})
        if self.mode == "alternate_provider_rejection":
            return web.json_response({"responseCode": "FAIL", "inputYn": "N"})
        if self.mode == "not_finite":
            return web.Response(text='{"value":NaN}')
        if self.mode == "duplicate_result":
            return web.Response(text='{"result":"N","result":"Y"}')
        if self.mode == "list_error":
            return web.json_response({"result": "Y", "messages": ["저장이 불가능합니다."]})
        if self.mode == "already_reported":
            return web.json_response({"resultText": "이미 입력된 지침입니다."})
        if self.mode == "localized_message":
            return web.json_response({"안내": "자가검침 기간이 아닙니다."})
        if self.mode == "failure_message":
            return web.json_response({"message": "save failed"})
        if self.mode == "conflicting_success":
            return web.json_response({"result": "Y", "msg": "저장에 실패했습니다."})
        if self.mode == "positive_message":
            return web.json_response({"message": "검침값 등록 완료"})
        if self.mode == "nested_error":
            return web.json_response({"result": "Y", "data": {"errorCode": "E"}})
        if self.mode == "oversize":
            return web.Response(body=b"x" * (submission_transport.MAX_RESPONSE_BYTES + 1))
        if self.mode == "chunked":
            response = web.StreamResponse()
            await response.prepare(request)
            await response.write(b'{"result":')
            await asyncio.sleep(0.01)
            await response.write(b'"Y"}')
            await response.write_eof()
            return response
        return web.json_response({"result": " Y "})


@pytest_asyncio.fixture
async def fake_portal(monkeypatch):
    fake = FakePortal()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", fake.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    monkeypatch.setattr(portal, "BASE_URL", f"http://127.0.0.1:{port}")
    trace = aiohttp.TraceConfig()

    async def loopback_only(session, context, params):
        assert params.url.host == "127.0.0.1", "Non-loopback network access prohibited"

    trace.on_request_start.append(loopback_only)
    async with aiohttp.ClientSession(
        cookie_jar=aiohttp.CookieJar(unsafe=True), trace_configs=[trace]
    ) as session:
        client = PortalClient(session, "test-user", "test-password")
        yield fake, client
    await runner.cleanup()


async def manager_for(fake, client):
    state, saved = {}, []

    async def persist():
        saved.append(copy.deepcopy(state))

    async def query():
        return await client.meter(CONTRACT)

    async def write(window, value):
        return await client.submit(CONTRACT, window, value, now=NOW)

    manager = SubmissionManager(state, persist, query, write, enabled=True)
    await client.login()
    initial = await query()
    fake.checkpoint = lambda: saved[-1][initial.cycle]
    proposal = manager.proposal("35.9", "sensor", NOW, initial)
    return manager, proposal, initial, saved


async def test_real_http_login_form_write_and_exact_readback(fake_portal):
    fake, client = fake_portal
    manager, proposal, window, saved = await manager_for(fake, client)
    result = await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert result["status"] == "confirmed" and result["accepted"] == "35"
    assert len(fake.payloads) == 1
    assert fake.requests.count("/busan/login/loginProcess.do") == 1
    assert saved[-1][window.cycle]["status"] == "confirmed"
    assert "Test Resident" not in json.dumps(saved)
    assert "test-password" not in json.dumps(saved)


async def test_real_http_busan_revision_posts_once_and_reads_back_new_value(fake_portal):
    fake, client = fake_portal
    fake.accepted = "42"
    fake.target = "44"
    state, saved = {}, []

    async def persist():
        saved.append(copy.deepcopy(state))

    async def query():
        return await client.meter(CONTRACT)

    async def write(window, value, *, revision, revision_from):
        return await client.submit(
            CONTRACT,
            window,
            value,
            now=NOW,
            revision=revision,
            revision_from=revision_from,
        )

    await client.login()
    initial = await query()
    state[initial.cycle] = {
        "status": "confirmed",
        "accepted": "42",
        "proposed": 42,
        "confirmation_source": "readback",
    }
    manager = SubmissionManager(state, persist, query, write, enabled=True, supports_revision=True)
    fake.checkpoint = lambda: saved[-1][initial.cycle]
    proposal = manager.proposal("44", "manual", NOW, initial, revision=True, revision_from="42")

    result = await manager.submit(proposal["id"], NOW, lambda *_: None)

    assert result["status"] == "confirmed"
    assert result["accepted"] == "44"
    assert len(fake.payloads) == 1
    assert fake.payloads[0]["cust_readingresult"] == "44"


async def test_expired_form_session_blocks_submission(fake_portal):
    fake, client = fake_portal
    manager, proposal, window, saved = await manager_for(fake, client)
    fake.expire_form_once = True
    with pytest.raises(GasError, match="reauth_required"):
        await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert fake.requests.count("/busan/read/selfRead.do") == 1
    assert fake.requests.count("/busan/login/loginProcess.do") == 1
    assert not fake.payloads
    assert saved[-1][window.cycle]["status"] == "not_sent"


async def test_repeated_login_redirect_stops_before_write(fake_portal):
    fake, client = fake_portal
    manager, proposal, window, _ = await manager_for(fake, client)
    fake.form = "<script>parent.location.replace('/busan/login/login.do');</script>"
    with pytest.raises(GasError, match="reauth_required"):
        await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert fake.requests.count("/busan/login/loginProcess.do") == 1
    assert not fake.payloads
    assert manager.state[window.cycle]["status"] == "not_sent"


@pytest.mark.parametrize("mode", ["drop_after_commit", "timeout_after_commit"])
async def test_lost_acknowledgement_is_reconciled_without_reposting(fake_portal, monkeypatch, mode):
    fake, client = fake_portal
    fake.mode = mode
    original = submission_transport.send_once

    async def fast_timeout(session, base, payload, **kwargs):
        return await original(session, base, payload, timeout=0.03, **kwargs)

    monkeypatch.setattr(submission_transport, "send_once", fast_timeout)
    manager, proposal, _, _ = await manager_for(fake, client)
    result = await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert result["accepted"] == "35" and len(fake.payloads) == 1


@pytest.mark.parametrize(
    "mode",
    [
        "drop_no_commit",
        "redirect",
        "http_error",
        "html",
        "malformed",
        "unknown_ack",
        "error_signal",
        "alternate_failure_signal",
        "alternate_provider_rejection",
        "oversize",
    ],
)
async def test_ambiguous_http_outcome_remains_locked_after_restart(fake_portal, mode):
    fake, client = fake_portal
    fake.mode = mode
    manager, proposal, window, _ = await manager_for(fake, client)
    with pytest.raises(GasError, match="submission_uncertain") as error:
        await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert "PRIVATE" not in str(error.value)
    restored = SubmissionManager(
        copy.deepcopy(manager.state), AsyncMock(), manager.query, manager.write, enabled=True
    )
    again = restored.proposal("35", "sensor", NOW, window)
    with pytest.raises(GasError, match="submission_uncertain"):
        await restored.submit(again["id"], NOW, lambda p, w: None)
    assert len(fake.payloads) == 1


@pytest.mark.parametrize("readback_failure", [False, True])
async def test_explicit_Y_completes_even_when_readback_is_empty_or_fails(
    fake_portal, readback_failure
):
    fake, client = fake_portal
    fake.mode = "ack_without_commit"
    fake.query_fail_after_write = readback_failure
    manager, proposal, window, _ = await manager_for(fake, client)
    result = await manager.submit(proposal["id"], NOW, lambda *_: None)
    assert result["status"] == "confirmed"
    assert result["accepted"] == "35"
    assert result["confirmation_source"] == "provider_response"
    assert result["acknowledgement_matcher"] == "result_y_n"
    assert result["receipt_in_latest_read"] is False
    assert manager.state[window.cycle]["status"] == "confirmed"
    assert len(fake.payloads) == 1

    if not readback_failure:
        restored = SubmissionManager(
            copy.deepcopy(manager.state), AsyncMock(), manager.query, manager.write, enabled=True
        )
        again = restored.proposal("35", "sensor", NOW, window)
        assert (await restored.submit(again["id"], NOW, lambda *_: None))["status"] == "confirmed"
        assert len(fake.payloads) == 1


@pytest.mark.parametrize("mode", ["optimistic_ack", "optimistic_empty_signals", "positive_message"])
async def test_busan_error_free_valid_200_is_optimistically_confirmed(fake_portal, mode):
    fake, client = fake_portal
    fake.mode = mode
    manager, proposal, window, _ = await manager_for(fake, client)

    result = await manager.submit(proposal["id"], NOW, lambda *_: None)

    assert result["status"] == "confirmed"
    assert result["accepted"] == "35"
    assert result["confirmation_source"] == "provider_response"
    assert result["acknowledgement_matcher"] == "busan_http_200_optimistic"
    assert result["receipt_in_latest_read"] is False
    assert manager.state[window.cycle]["status"] == "confirmed"
    assert len(fake.payloads) == 1


@pytest.mark.parametrize(
    "mode",
    [
        "failure_message",
        "conflicting_success",
        "nested_error",
        "not_finite",
        "duplicate_result",
        "list_error",
        "already_reported",
        "localized_message",
    ],
)
async def test_busan_negative_message_never_claims_success_or_reposts(fake_portal, mode):
    fake, client = fake_portal
    fake.mode = mode
    manager, proposal, window, _ = await manager_for(fake, client)
    for _ in range(2):
        with pytest.raises(GasError, match="submission_uncertain"):
            await manager.submit(proposal["id"], NOW, lambda *_: None)
    assert manager.state[window.cycle]["status"] == "uncertain"
    assert "failed" not in str(manager.state)
    assert len(fake.payloads) == 1


async def test_explicit_rejection_is_explained_and_daily_repeat_blocked(fake_portal):
    fake, client = fake_portal
    fake.mode = "reject"
    manager, proposal, window, _ = await manager_for(fake, client)
    with pytest.raises(GasError, match="submission_rejected"):
        await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert manager.state[window.cycle]["status"] == "rejected"
    with pytest.raises(GasError, match="submission_attempted_today"):
        await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert len(fake.payloads) == 1


@pytest.mark.parametrize("mode", ["lower", "higher"])
async def test_different_registered_value_never_claims_requested_value_succeeded(fake_portal, mode):
    fake, client = fake_portal
    fake.mode = mode
    manager, proposal, window, _ = await manager_for(fake, client)
    with pytest.raises(GasError, match="submission_value_mismatch"):
        await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert not await manager.reconcile(await manager.query(), NOW)
    assert manager.state[window.cycle]["status"] == "uncertain"
    assert len(fake.payloads) == 1


async def test_recorded_value_with_N_flag_is_not_overwritten(fake_portal):
    fake, client = fake_portal
    fake.reported = "35"
    manager, proposal, _, _ = await manager_for(fake, client)
    with pytest.raises(GasError, match="portal_reading_present"):
        await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert not fake.payloads


async def test_explicit_Y_is_success_even_when_generic_readback_only_reports_a_value(fake_portal):
    fake, client = fake_portal
    fake.mode = "reported_unconfirmed"
    manager, proposal, _, _ = await manager_for(fake, client)
    result = await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert result["status"] == "confirmed"
    assert result["confirmation_source"] == "provider_response"
    assert len(fake.payloads) == 1


async def test_two_phones_get_same_receipt_and_one_post(fake_portal):
    fake, client = fake_portal
    manager, first, window, _ = await manager_for(fake, client)
    second = manager.proposal("35.2", "sensor", NOW, window)
    results = await asyncio.gather(
        *(manager.submit(p["id"], NOW, lambda p, w: None) for p in [first, second])
    )
    assert all(r["status"] == "confirmed" for r in results)
    assert len(fake.payloads) == 1


async def test_changed_contract_form_never_sends_a_write(fake_portal):
    fake, client = fake_portal
    fake.form = FORM.replace('value="2222"', 'value="3333"')
    manager, proposal, window, _ = await manager_for(fake, client)
    with pytest.raises(GasError, match="submission_contract_changed"):
        await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert not fake.payloads
    assert manager.state[window.cycle]["status"] == "not_sent"


async def test_production_gate_blocks_even_with_valid_mock_metadata(fake_portal, monkeypatch):
    fake, client = fake_portal
    monkeypatch.setattr(portal, "SUBMISSION_ENABLED", False)
    window = portal.meter_from_json({"list": [fake.row()]})
    with pytest.raises(GasError, match="submission_disabled"):
        await client.submit(CONTRACT, window, 35, now=NOW)
    assert not fake.requests


@pytest.mark.parametrize("value", [True, 35.1, -1, 100000, "35"])
async def test_transport_requires_integer_value(fake_portal, value):
    fake, _ = fake_portal
    window = portal.meter_from_json({"list": [fake.row()]})
    with pytest.raises(GasError, match="invalid_submission_value"):
        build_payload(CONTRACT, window, value, FORM, NOW)
    assert not fake.requests


def test_revision_transport_requires_busan_capability_and_exact_prior_receipt():
    window = portal.meter_from_json(
        {
            "list": [
                {
                    **FakePortal().row(),
                    "SELF_READ_YN": "Y",
                    "CUST_READING_RESULT": "42",
                }
            ]
        }
    )
    payload = build_payload(
        CONTRACT,
        window,
        44,
        FORM,
        NOW,
        PROVIDERS["busan"],
        revision=True,
        revision_from="42",
    )
    assert payload["cust_readingresult"] == "44"

    acknowledgement_only = copy.deepcopy(window)
    acknowledgement_only.submitted = None
    payload = build_payload(
        CONTRACT,
        acknowledgement_only,
        44,
        FORM,
        NOW,
        PROVIDERS["busan"],
        revision=True,
        revision_from="42",
    )
    assert payload["cust_readingresult"] == "44"

    with pytest.raises(SubmissionNotSent, match="revision_state_changed"):
        build_payload(
            CONTRACT,
            window,
            44,
            FORM,
            NOW,
            PROVIDERS["busan"],
            revision=True,
            revision_from="41",
        )
    with pytest.raises(SubmissionNotSent, match="revision_submission_unsupported"):
        build_payload(
            CONTRACT,
            window,
            44,
            FORM,
            NOW,
            PROVIDERS["koone"],
            revision=True,
            revision_from="42",
        )


async def test_window_closed_and_stale_proposal_never_post(fake_portal):
    fake, client = fake_portal
    manager, proposal, _, _ = await manager_for(fake, client)
    with pytest.raises(GasError, match="stale_proposal"):
        await manager.submit(proposal["id"], NOW + timedelta(minutes=31), lambda p, w: None)
    fake.end = "20260914"
    with pytest.raises(GasError, match="window_closed"):
        await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert not fake.payloads


@pytest.mark.parametrize("mode", ["chunked", "reject_after_commit"])
async def test_receipt_wins_over_fragmented_or_negative_ack(fake_portal, mode):
    fake, client = fake_portal
    fake.mode = mode
    manager, proposal, _, _ = await manager_for(fake, client)
    result = await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert result["status"] == "confirmed" and len(fake.payloads) == 1


async def test_readback_failure_keeps_provider_acknowledgement_and_never_reposts(fake_portal):
    fake, client = fake_portal
    fake.query_fail_after_write = True
    manager, proposal, window, saved = await manager_for(fake, client)
    result = await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert result["status"] == "confirmed"
    assert result["confirmation_source"] == "provider_response"
    assert saved[-1][window.cycle]["status"] == "confirmed"
    fake.query_fail_after_write = False
    assert await manager.reconcile(await manager.query(), NOW)
    assert manager.state[window.cycle]["confirmation_source"] == "readback"
    assert len(fake.payloads) == 1


async def test_failed_write_ahead_persistence_never_posts(fake_portal):
    fake, client = fake_portal
    manager, proposal, _, _ = await manager_for(fake, client)
    manager.persist = AsyncMock(side_effect=OSError("synthetic disk failure"))
    with pytest.raises(OSError):
        await manager.submit(proposal["id"], NOW, lambda p, w: None)
    assert not fake.payloads


@pytest.mark.parametrize(
    "mode", ["success", "ack_without_commit", "unauthorized", "notification_failure"]
)
async def test_ha_panel_handler_through_runtime_to_http(fake_portal, hass, monkeypatch, mode):
    """Real HA handler/auth/runtime/ledger plus fake HTTP; no browser or WS socket."""
    import inspect
    from types import SimpleNamespace
    from unittest.mock import Mock

    from custom_components.busan_city_gas import coordinator, websocket
    from custom_components.busan_city_gas.const import DOMAIN
    from tests import test_ha

    fake, client = fake_portal
    fake.mode = "success" if mode in {"unauthorized", "notification_failure"} else mode
    monkeypatch.setattr(test_ha, "CONTRACT", CONTRACT)
    monkeypatch.setattr(coordinator.dt_util, "now", lambda: NOW)
    runtime = await test_ha.make_runtime(hass)
    await client.login()
    runtime.client = client
    hass.data[DOMAIN] = {runtime.entry.entry_id: runtime}
    hass.auth = SimpleNamespace(
        async_get_user=AsyncMock(
            return_value=SimpleNamespace(is_admin=mode != "unauthorized", is_active=True)
        )
    )
    connection = SimpleNamespace(
        user=SimpleNamespace(id="synthetic-user"), send_result=Mock(), send_error=Mock()
    )
    try:
        window = await runtime.submissions[CONTRACT.key].query()
        await runtime.calibrate(CONTRACT.key, "35.1", physical=True)
        proposal = runtime.propose(CONTRACT.key)
        fake.checkpoint = lambda: runtime.saved["contracts"][CONTRACT.key]["submissions"][
            window.cycle
        ]
        if mode == "notification_failure":
            runtime.send_message = AsyncMock(side_effect=OSError("synthetic failure"))
        await inspect.unwrap(websocket.ws_submit)(
            hass,
            connection,
            {
                "id": 1,
                "entry_id": runtime.entry.entry_id,
                "key": CONTRACT.key,
                "proposal_id": proposal["id"],
            },
        )
        if mode == "unauthorized":
            assert not fake.payloads
            assert connection.send_error.call_args.args[1] == "not_authorized"
        else:
            assert len(fake.payloads) == 1
            receipt = connection.send_result.call_args.args[1]
            assert receipt["status"] == "confirmed" and receipt["accepted"] == "35"
            if mode == "ack_without_commit":
                assert receipt["confirmation_source"] == "provider_response"
                assert runtime.view(CONTRACT.key)["submission_blocked"]
            if mode == "notification_failure":
                assert receipt["notification_warning"] == "notification_failed"
    finally:
        await runtime.shutdown()


async def test_ha_websocket_revision_surface_seals_and_submits_prior_value(
    fake_portal, hass, monkeypatch
):
    import inspect
    from types import SimpleNamespace
    from unittest.mock import Mock

    from custom_components.busan_city_gas import coordinator, websocket
    from custom_components.busan_city_gas.const import DOMAIN
    from tests import test_ha

    fake, client = fake_portal
    fake.accepted = "42"
    fake.target = "44"
    monkeypatch.setattr(test_ha, "CONTRACT", CONTRACT)
    monkeypatch.setattr(coordinator.dt_util, "now", lambda: NOW)
    runtime = await test_ha.make_runtime(hass)
    await client.login()
    runtime.client = client
    hass.data[DOMAIN] = {runtime.entry.entry_id: runtime}
    hass.auth = SimpleNamespace(
        async_get_user=AsyncMock(return_value=SimpleNamespace(is_admin=True, is_active=True))
    )
    connection = SimpleNamespace(
        user=SimpleNamespace(id="synthetic-user"), send_result=Mock(), send_error=Mock()
    )
    try:
        await runtime.check_submission(CONTRACT.key)
        await runtime.calibrate(CONTRACT.key, "44.1", physical=True)
        view = runtime.view(CONTRACT.key)
        assert view["supports_revision_submission"] is True
        assert view["revision_submission_available"] is True
        cycle = runtime.saved["contracts"][CONTRACT.key]["submissions"][
            runtime.windows[CONTRACT.key].cycle
        ]
        cycle["revision_rejected_day"] = NOW.date().isoformat()
        assert runtime.view(CONTRACT.key)["revision_submission_available"] is False
        cycle.pop("revision_rejected_day")

        await inspect.unwrap(websocket.ws_proposal)(
            hass,
            connection,
            {
                "id": 1,
                "entry_id": runtime.entry.entry_id,
                "key": CONTRACT.key,
                "revision": True,
            },
        )
        proposal = connection.send_result.call_args.args[1]
        assert proposal["revision"] is True
        assert proposal["revision_from"] == "42"
        assert proposal["revision_from_at_kind"] == "confirmed"

        fake.checkpoint = lambda: runtime.saved["contracts"][CONTRACT.key]["submissions"][
            runtime.windows[CONTRACT.key].cycle
        ]
        connection.send_result.reset_mock()
        await inspect.unwrap(websocket.ws_submit)(
            hass,
            connection,
            {
                "id": 2,
                "entry_id": runtime.entry.entry_id,
                "key": CONTRACT.key,
                "proposal_id": proposal["id"],
            },
        )

        receipt = connection.send_result.call_args.args[1]
        assert receipt["status"] == "confirmed"
        assert receipt["accepted"] == "44"
        assert len(fake.payloads) == 1
    finally:
        await runtime.shutdown()
