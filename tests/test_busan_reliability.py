"""No external traffic. Simulate an expired Busan form after a successful receipt read."""

import asyncio
import copy
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.core import Context, Event
from test_ha import CONTRACT, entry, make_runtime
from test_model import bill
from test_submission_http import fake_portal  # noqa: F401

from custom_components.busan_city_gas import coordinator
from custom_components.busan_city_gas.coordinator import AccountCoordinator
from custom_components.busan_city_gas.model import Estimate, GasError, MeterWindow, forecast
from custom_components.busan_city_gas.portal import AuthenticationError
from custom_components.busan_city_gas.sensor import DESCRIPTIONS, GasSensor
from custom_components.busan_city_gas.submission_transport import (
    SubmissionAcknowledgement,
    SubmissionNotSent,
)

KEY = CONTRACT.key
SOURCE = "sensor.example_pulse_counter"
ZONE = ZoneInfo("Asia/Seoul")
END = datetime(2026, 9, 18, 21, 55, 0, tzinfo=ZONE)
OPTIONS = dict(
    source_entity=SOURCE,
    pulse_m3="0.01",
    automatic_submission=True,
    automatic_submission_confirmed=True,
    reminder_enabled=True,
    reminder_time="21:45:00",
    deadline_time="21:55:00",
)


def meter():
    return MeterWindow("2026-09-13", "2026-09-18", "27", "meter", "2026-09-17", True)


async def ready(hass, clock, *, session=True, options=None):
    hass.states.async_set(SOURCE, "10")
    runtime = await make_runtime(hass, {**OPTIONS, **(options or {})})
    runtime.client.authenticated = session
    runtime.client.meter = AsyncMock(return_value=meter())
    runtime.client.contracts = AsyncMock(return_value=[CONTRACT])
    runtime.client.submit = AsyncMock(return_value=SubmissionAcknowledgement("result_y_n"))
    runtime.client.login = AsyncMock(side_effect=AssertionError("No auto login"))
    runtime.client.sms = AsyncMock(side_effect=AssertionError("No auto SMS"))
    runtime.windows[KEY] = meter()
    runtime.saved["contracts"][KEY]["window"] = vars(runtime.windows[KEY]).copy()
    await runtime.calibrate(KEY, "35.95")
    runtime.ready_at = clock.return_value - timedelta(minutes=10)
    runtime.send_message = AsyncMock(return_value={"requested": 2, "failed": 0})
    runtime.clear_notifications = AsyncMock()
    return runtime


@pytest.fixture
def clock():
    with patch.object(coordinator.dt_util, "now", return_value=END) as now:
        yield now


@pytest.mark.parametrize("phase", ["already_logged_out", "session_expired", "form_expired"])
async def test_deadline_no_sms_no_replay_even_after_reauth_and_reload(hass, clock, phase):
    r = await ready(hass, clock, session=phase != "already_logged_out")
    if phase == "form_expired":
        r.client.submit.side_effect = SubmissionNotSent("reauth_required")
    if phase == "session_expired":
        r.client.meter.side_effect = AuthenticationError("reauth_required")
    try:
        await r.tick(END)
        data = copy.deepcopy(r.dump())
        assert r.view(KEY)["manual_only"]
        assert data["contracts"][KEY]["schedule"]["manual_only"] == meter().cycle
        assert "다시 인증" in r.send_message.await_args.args[2]
        assert r.send_message.await_args.kwargs["kind"] == "reauth"
        assert r.client.submit.await_count == int(phase == "form_expired")
        r.client.login.assert_not_awaited()
        r.client.sms.assert_not_awaited()
    finally:
        await r.shutdown()
    clock.return_value += timedelta(seconds=30)
    restart = AccountCoordinator(hass, entry(OPTIONS))
    restart.store.async_load = AsyncMock(return_value=data)
    restart.store.async_save = AsyncMock()
    restart.client.authenticated = True
    restart.client.meter = AsyncMock(return_value=meter())
    restart.client.submit = AsyncMock(return_value=SubmissionAcknowledgement("result_y_n"))
    restart.clear_notifications = AsyncMock()
    restart.send_message = AsyncMock()
    await restart.initialize()
    try:
        clock.return_value = END + timedelta(minutes=2)
        await restart.tick(clock.return_value)
        restart.client.submit.assert_not_awaited()
        assert restart.view(KEY)["manual_only"]
        # Only a new explicit approval can write after reauthentication.
        await restart.check_submission(KEY)
        assert not restart.view(KEY)["submission_error"]
        await restart.submit(KEY, restart.propose(KEY)["id"])
        restart.client.submit.assert_awaited_once()
    finally:
        await restart.shutdown()


@pytest.mark.parametrize(
    "mode,posts,read_attempts",
    [
        ("ok", 1, 3),
        ("read_once", 1, 4),
        ("read_forever", 0, 3),
        ("lost_after_send", 1, 3),
        ("preflight_failure", 0, 6),
    ],
)
async def test_deadline_retry_only_proven_preflight_errors(hass, clock, mode, posts, read_attempts):
    r = await ready(hass, clock)
    if mode == "read_once":
        r.client.meter.side_effect = [GasError("cannot_connect"), meter(), meter(), meter()]
    if mode == "read_forever":
        r.client.meter.side_effect = GasError("cannot_connect")
    if mode == "lost_after_send":
        r.client.submit.side_effect = TimeoutError()
    if mode == "preflight_failure":
        r.client.submit.side_effect = SubmissionNotSent("cannot_connect")
    try:
        for offset in (0, 1, 2, 3, 4, 5, 30, 120, 125):
            clock.return_value = END + timedelta(minutes=offset)
            await r.tick(clock.return_value)
        assert r.client.meter.await_count == read_attempts
        if mode == "preflight_failure":
            assert (
                r.client.submit.await_count == 3 and r.view(KEY)["submission_status"] == "not_sent"
            )
        else:
            assert r.client.submit.await_count == posts
        if mode == "lost_after_send":
            assert r.view(KEY)["submission_status"] == "uncertain"
        if mode in ("ok", "read_once"):
            assert r.view(KEY)["submission_status"] == "confirmed"
            assert r.client.submit.await_args.args[2] == 35
        r.client.login.assert_not_awaited()
        r.client.sms.assert_not_awaited()
    finally:
        await r.shutdown()


@pytest.mark.parametrize("day", [13, 14, 15, 16, 17, 18])
async def test_daily_prompt_including_final_day(hass, clock, day):
    clock.return_value = END.replace(day=day, minute=45)
    r = await ready(hass, clock)
    try:
        await r.tick(clock.return_value)
        await r.tick(clock.return_value + timedelta(minutes=1))
        r.client.submit.assert_not_awaited()
        r.send_message.assert_awaited_once()
        assert r.send_message.await_args.kwargs["kind"] == "submission"
        assert "35 m³" in r.send_message.await_args.args[2]
        assert ("21:55" in r.send_message.await_args.args[2]) == (day == 18)
        r.client.contracts.assert_awaited_once()
    finally:
        await r.shutdown()


@pytest.mark.parametrize(
    "problem", ["adjustment", "gap", "blocked", "uncertain", "form_expired", "confirmed"]
)
async def test_unsafe_or_unneeded_prompt_has_no_submit_button(hass, clock, problem):
    clock.return_value = END.replace(day=16, minute=45)
    r = await ready(hass, clock)
    try:
        if problem == "adjustment":
            await r.calibrate(KEY, "36.05", physical=False)
        if problem == "gap":
            r.estimates[KEY].gap = True
        if problem == "blocked":
            r.client.meter.return_value.private["submission_blocked"] = True
        if problem == "uncertain":
            r.submissions[KEY].state[meter().cycle] = {"status": "uncertain"}
        if problem == "form_expired":
            r.client.contracts.side_effect = AuthenticationError("reauth_required")
        if problem == "confirmed":
            r.client.meter.return_value.submitted = "35"
        await r.tick(clock.return_value)
        assert not r.prompts
        assert r.send_message.await_count == int(problem != "confirmed")
        r.client.submit.assert_not_awaited()
    finally:
        await r.shutdown()


async def test_two_phones_single_history_and_notification(hass, clock, monkeypatch):
    clock.return_value = END.replace(day=14, minute=45)
    r = await ready(hass, clock, options={"recipients": ["a", "b"]})
    monkeypatch.setattr(
        coordinator, "phones", lambda _: {i: {"user_id": i, "device_id": i} for i in ("a", "b")}
    )
    hass.auth = SimpleNamespace(
        async_get_user=AsyncMock(return_value=SimpleNamespace(is_admin=False, is_active=True))
    )
    try:
        await r.tick(clock.return_value)
        action = r.send_message.await_args.kwargs["actions"][0]["action"]

        def event(who):
            return Event(
                "mobile_app_notification_action",
                {"action": action, "device_id": who},
                context=Context(user_id=who),
            )

        await asyncio.gather(*(r.notification_action(event(w)) for w in ("a", "b")))
        clock.return_value += timedelta(minutes=35)
        await r.notification_action(event("b"))
        assert not r.prompts
        r.client.submit.assert_awaited_once()
        assert [e["kind"] for e in r.estimates[KEY].history].count("submitted") == 1
        r.clear_notifications.assert_awaited_once()
        assert r.send_message.await_count == 2
    finally:
        await r.shutdown()


async def test_busan_actual_form_challenge_after_json_does_not_post(
    hass,
    clock,
    fake_portal,  # noqa: F811
    monkeypatch,
):
    import test_ha
    import test_submission_http as http

    fake, client = fake_portal
    await client.login()
    fake.requests.clear()
    fake.expire_form_once = True
    signal = Mock()
    client.on_session_expired = signal
    monkeypatch.setattr(test_ha, "CONTRACT", http.CONTRACT)
    key = http.CONTRACT.key
    hass.states.async_set(SOURCE, "10")
    r = await make_runtime(hass, OPTIONS)
    r.client = client
    r.ready_at = END - timedelta(hours=1)
    r.send_message = AsyncMock()
    try:
        await r.calibrate(key, "35.95")
        await r.check_submission(key)
        assert r.view(key)["window_open"] and client.authenticated
        await r.tick(END)
        signal.assert_called_once_with()
        assert not client.authenticated
        assert r.view(key)["manual_only"] and r.view(key)["reauth_required"]
        assert r.view(key)["submission_status"] == "not_sent"
        assert r.view(key)["submission_error"] == "reauth_required"
        assert not fake.payloads
        assert fake.requests[-1].endswith("selfRead.do")
        assert not any("/login/" in path for path in fake.requests)
        client.authenticated = True
        await r.tick(END + timedelta(minutes=1))
        assert not fake.payloads
    finally:
        await r.shutdown()


async def test_no_unconfirmed_adjustment_at_deadline(hass, clock):
    r = await ready(hass, clock)
    try:
        await r.calibrate(KEY, "36.05", physical=False)
        assert r.view(KEY)["adjustment_pending"]
        with pytest.raises(GasError, match="physical_calibration_required"):
            r.propose(KEY)
        await r.tick(END)
        r.client.submit.assert_not_awaited()
        await r.calibrate(KEY, "36.1", physical=True)
        assert not r.view(KEY)["adjustment_pending"]
        await r.tick(END + timedelta(minutes=1))
        r.client.submit.assert_not_awaited()
        assert r.propose(KEY)["value"] == 36
    finally:
        await r.shutdown()


async def test_known_pulse_drift_and_restart(hass, clock):
    r = await ready(hass, clock)
    try:
        await r.calibrate(KEY, "35.3", physical=True, replace_meter=True)
        for count in range(1, 177):
            value = Decimal(10) + count * Decimal("0.0099983215332")
            hass.states.async_set(SOURCE, str(value))
            await hass.async_block_till_done()
            expected = Decimal("35.3") + Decimal(count) / 100
            assert Decimal(r.estimates[KEY].value) == expected
            assert r.view(KEY)["submission_value"] == r.propose(KEY)["value"] == int(expected)
        save = copy.deepcopy(r.dump())
        save["contracts"][KEY]["estimate"]["value"] = "36.9997146606445"
    finally:
        await r.shutdown()
    r = AccountCoordinator(hass, entry(OPTIONS))
    r.store.async_load = AsyncMock(return_value=save)
    r.store.async_save = AsyncMock()
    await r.initialize()
    try:
        assert Decimal(r.estimates[KEY].value) == 37
        assert r.propose(KEY)["value"] == 37
    finally:
        await r.shutdown()


def test_other_precision_is_not_rounded():
    e = Estimate()
    e.calibrate("35.1", "10", END, physical=True)
    e.observe("10.009998", END + timedelta(seconds=5))
    assert e.value == "35.109998"


@pytest.mark.parametrize(
    "pulse,event,gap,expected",
    [
        (True, True, False, True),
        (False, True, False, False),
        (True, False, False, False),
        (True, True, True, False),
    ],
)
def test_midnight_pulse_requires_continuous_readings(pulse, event, gap, expected):
    end = END.replace(day=17, hour=23, minute=59, second=58)
    last = end.date().isoformat()
    today = END.date().isoformat()
    e = Estimate(
        value="35.5",
        actual="34.5",
        source_last="10",
        source_at=end.isoformat(),
        gap=gap,
        days={last: {"volume": "1", "started": True}},
    )
    first = end + timedelta(seconds=14)
    e.observe(
        "10.01",
        first,
        pulse_m3=Decimal("0.01") if pulse else None,
        changed_at=first if event else None,
    )
    assert e.days[last]["complete"] is expected
    assert e.days[today]["started"] is expected
    assert e.days[today]["volume"] == "0.01"
    assert e.value == "35.51"
    f = forecast(e, [bill()], meter(), True, first, None)
    if expected:
        assert f["period_closed"] and f["reading"] == "35.51"
        assert f["usage"] == "8.5" and f["projected_usage"] == "8.5"
    else:
        assert f["usage"] is None


async def test_idle_ha_getters_reuse_snapshot_and_preserve_action_checks(hass, clock):
    r = await ready(hass, clock, options={"automatic_submission": False, "reminder_enabled": False})
    try:
        sensors = [GasSensor(r, KEY, d) for d in DESCRIPTIONS]
        r.view = Mock(wraps=r.view)
        for sensor in sensors:
            assert not sensor.should_poll
            if sensor.available:
                sensor.native_value
                sensor.extra_state_attributes
        assert r.view.call_count == 1
        r.propose(KEY)
        assert r.view.call_count == 2
        r.store.async_save.reset_mock()
        r.changed = Mock(wraps=r.changed)
        for offset in range(1, 61):
            clock.return_value = END + timedelta(minutes=offset)
            await r.tick(clock.return_value)
        assert r.store.async_save.await_count <= 6
        assert r.changed.call_count <= 12
        hass.states.async_set(SOURCE, "10.01")
        await hass.async_block_till_done()
        assert sensors[0].native_value == Decimal("35.96")
    finally:
        await r.shutdown()


async def test_legacy_recovery_only_verified_complete_hourly_sums(hass, clock):
    from homeassistant.components import recorder

    r = await ready(hass, clock)
    try:
        hass.config.components.add("recorder")
        days = r.estimates[KEY].days
        stats = []
        for i in range(1, 6):
            t = END.replace(hour=0, minute=0, second=0) - timedelta(days=i)
            row = days[t.date().isoformat()] = {
                "started": False,
                "complete": False,
                "volume": "2.4",
            }
            if i == 2:
                row["invalid"] = True
            if i == 3:
                row.pop("started")
            if i == 4:
                row["volume"] = "2.399"
            for j in range(24 - int(i == 5)):
                stamp = t.timestamp() + j * 3600
                stats.append({"start": stamp, "end": stamp + 3600, "change": 0.1})
        job = AsyncMock(return_value={SOURCE: stats})
        with patch.object(
            recorder, "get_instance", return_value=SimpleNamespace(async_add_executor_job=job)
        ):
            await r._recover_pulse_days(KEY)
            await r._recover_pulse_days(KEY)
        job.assert_awaited_once()
        assert r.estimates[KEY].average(END.date()) == (Decimal("2.4"), 1)
    finally:
        await r.shutdown()


async def test_bill_comparison_requires_same_meter_and_matching_period(hass, clock):
    r = await ready(hass, clock)
    try:
        r.saved["contracts"][KEY]["bills"] = {"202608": bill().dump()}
        ledger = r.submissions[KEY].state
        ledger["other:2026-08-13:2026-08-18"] = {"status": "confirmed", "accepted": "29"}
        ledger["meter:2026-08-01:2026-08-10"] = {"status": "confirmed", "accepted": "29"}
        assert not r.view(KEY)["bills"][0]["reading_difference"]
        ledger["meter:2026-08-13:2026-08-18"] = {"status": "confirmed", "accepted": "29"}
        assert r.view(KEY)["bills"][0]["reading_difference"] == {"submitted": "29", "billed": "27"}
        assert len(ledger) == 3 and ledger["meter:2026-08-13:2026-08-18"]["accepted"] == "29"
        statement = bill()
        statement.segments[-1].end = "2026-08-31"
        ledger["meter:2026-08-29:2026-09-02"] = {"status": "confirmed", "accepted": "31"}
        assert r._bill_differences(KEY, [statement])["202608"]["submitted"] == "31"
    finally:
        await r.shutdown()


@pytest.mark.parametrize(
    "label,value,due",
    [
        ("납 기 일", "2026.9.1", "2026-09-01"),
        ("납부마감일", "2026년 09월 02일", "2026-09-02"),
        ("납부기한", "2026-02-31", None),
        ("발행일", "2026-09-01", None),
    ],
)
def test_optional_due_date(label, value, due):
    from test_portal import synthetic_bill

    from custom_components.busan_city_gas.portal import bill_from_html

    html = (
        synthetic_bill()
        + f"<table><tr><th>구분</th><td>예시</td><th>{label}</th><td>{value}</td></tr></table>"
    )
    assert bill_from_html(html).due_date == due


@pytest.mark.parametrize("status", ["pending", "uncertain"])
@pytest.mark.parametrize("session", [False, True])
async def test_previous_ambiguous_write_takes_priority_over_expired_session(
    hass, clock, status, session
):
    r = await ready(hass, clock, session=session)
    try:
        r.submissions[KEY].state[meter().cycle] = {
            "status": status,
            "last_attempt_day": "2026-09-18",
        }
        r.client.meter.side_effect = AuthenticationError("reauth_required")
        await r.tick(END)
        assert "중복 제출" in r.send_message.await_args.args[2]
        assert r.send_message.await_args.kwargs["kind"] == "error"
        assert r.view(KEY)["submission_blocked"] and not r.view(KEY)["manual_only"]
        r.client.submit.assert_not_awaited()
        r.client.login.assert_not_awaited()
        r.client.sms.assert_not_awaited()
    finally:
        await r.shutdown()


@pytest.mark.parametrize("still_authenticated", [False, True])
async def test_early_response_confirmation_suppresses_all_later_prompts_and_writes(
    hass, clock, still_authenticated
):
    """An empty receipt read must not rearm reminders or the final write."""
    clock.return_value = END.replace(day=13, hour=12, minute=31)
    r = await ready(hass, clock, options={"weekly_enabled": False})
    try:
        await r.submit(KEY, r.propose(KEY)["id"])
        clock.return_value += timedelta(minutes=1)
        checked = await r.check_submission(KEY)
        assert checked["submission_status"] == "confirmed"
        assert checked["confirmation_source"] == "provider_response"
        assert not checked["receipt_in_latest_read"]
        assert checked["submission_blocked"]
        r.client.authenticated = still_authenticated
        r.client.meter.reset_mock()
        for day in range(13, 19):
            for hour, minute in [(21, 45), (21, 55), (23, 59)]:
                clock.return_value = END.replace(day=day, hour=hour, minute=minute)
                await r._run_schedule(KEY, clock.return_value)
        r.client.meter.assert_not_awaited()
        r.client.contracts.assert_not_awaited()
        r.client.login.assert_not_awaited()
        r.client.sms.assert_not_awaited()
        r.client.submit.assert_awaited_once()
        r.send_message.assert_awaited_once()
        assert r.send_message.await_args.args[1] == "가스 검침 제출 완료"
        assert sum(row["kind"] == "submitted" for row in r.estimates[KEY].history) == 1
    finally:
        await r.shutdown()


async def test_fast_phone_acknowledgements_survive_the_send_loop(hass, monkeypatch):
    r = await make_runtime(hass, {"recipients": ["first", "second"]})
    phones = {
        p: {"service": "phone_" + p, "user_id": p, "device_id": p} for p in ("first", "second")
    }
    monkeypatch.setattr(coordinator, "phones", lambda _: phones)
    hass.auth = SimpleNamespace(
        async_get_user=AsyncMock(return_value=SimpleNamespace(is_admin=False, is_active=True))
    )

    async def acknowledge(call):
        event = Event(
            "mobile_app_notification_received",
            {"tag": call.data["data"]["tag"]},
            context=Context(user_id=call.service.removeprefix("phone_")),
        )
        await r.notification_received(event)
        await r.notification_received(event)

    for phone in phones.values():
        hass.services.async_register("notify", phone["service"], acknowledge)
    try:
        for kind in ("completed", "reauth", "error"):
            result = await r.send_message(KEY, "test", "test", kind=kind)
            assert result == {"requested": 2, "failed": 0}
            assert r.view(KEY)["notification"]["received_count"] == 2
            assert "received_by" not in r.view(KEY)["notification"]
        status = r.saved["contracts"][KEY]["notification"]
        status["received_by"].clear()
        await r.notification_received(
            Event(
                "mobile_app_notification_received",
                {"tag": r.tag(KEY, "completed")},
                context=Context(user_id="first"),
            )
        )
        assert not status["received_by"]
    finally:
        await r.shutdown()


async def test_pulse_confirmation_does_not_round_up_to_another_integer(hass, clock, monkeypatch):
    r = await ready(hass, clock, options={"pulse_m3": "0.001", "recipients": ["a"]})
    monkeypatch.setattr(coordinator, "phones", lambda _: {"a": {"user_id": "a", "device_id": "a"}})
    hass.auth = SimpleNamespace(
        async_get_user=AsyncMock(return_value=SimpleNamespace(is_admin=False, is_active=True))
    )
    try:
        await r.calibrate(KEY, "35.999")
        await r.prompt(KEY)
        assert "35.999 m³" in r.send_message.await_args.args[2]
        action = r.send_message.await_args.kwargs["actions"][0]["action"]
        await r.notification_action(
            Event(
                "mobile_app_notification_action",
                {"action": action, "device_id": "a"},
                context=Context(user_id="a"),
            )
        )
        assert r.estimates[KEY].actual == "35.999"
        assert r.propose(KEY)["value"] == 35
        r.clear_notifications.assert_awaited_once_with(KEY, calibrated=True)
    finally:
        await r.shutdown()
