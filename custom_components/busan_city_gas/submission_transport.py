"""Observed submission wire contracts and provider acknowledgement matchers.

No payload, member name or address is persisted or included in exceptions.
Only provider-scoped business acknowledgements count as registration. Busan is
the narrow exception: its current-month receipt cannot be queried, so a valid
HTTP 200 JSON object without failure signals is an optimistic acknowledgement.
A later matching readback remains stronger evidence where one is available.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime

import aiohttp

from .model import GasError, MeterWindow, decimal

SUBMIT_PATH = "/busan/read/insertSelfRead.do"
FORM_PATH = "/busan/read/selfRead.do"
MAX_RESPONSE_BYTES = 64 * 1024


class SubmissionNotSent(GasError):
    """Local/preflight failure: the write endpoint was not called."""


class SubmissionRejected(GasError):
    """The server explicitly returned N; still reconcile the readback."""


class SubmissionUncertain(GasError):
    """A write may have happened. Never retry the POST automatically."""


@dataclass(frozen=True)
class SubmissionAcknowledgement:
    """A provider explicitly accepted a submission through a known matcher."""

    matcher: str


@dataclass(frozen=True)
class SubmissionAckMatcher:
    """Known response field and its provider-specific business outcomes."""

    name: str
    field: str
    accepted: frozenset[str]
    rejected: frozenset[str]


RESULT_Y_N = SubmissionAckMatcher("result_y_n", "result", frozenset({"Y"}), frozenset({"N"}))
INPUT_Y_N = SubmissionAckMatcher("input_yn", "inputYn", frozenset({"Y"}), frozenset({"N"}))
RESPONSE_CODE_OK_FAIL = SubmissionAckMatcher(
    "response_code_ok_fail", "responseCode", frozenset({"OK"}), frozenset({"FAIL"})
)
RETCD_S_E = SubmissionAckMatcher("retcd_s_e", "E_RETCD", frozenset({"S"}), frozenset({"E"}))


def match_submission_acknowledgement(
    payload: object, matchers: tuple[SubmissionAckMatcher, ...]
) -> SubmissionAcknowledgement | None:
    """Use a known matching signal; ignore absent, unknown, or conflicting signals."""
    if not isinstance(payload, dict):
        return None
    matches: list[tuple[bool, SubmissionAckMatcher]] = []
    for matcher in matchers:
        value = payload.get(matcher.field)
        if not isinstance(value, str):
            continue
        normalized = value.strip().upper()
        if normalized in matcher.accepted:
            matches.append((True, matcher))
        elif normalized in matcher.rejected:
            matches.append((False, matcher))
    if not matches or len({accepted for accepted, _ in matches}) != 1:
        return None
    accepted, matcher = matches[0]
    if not accepted:
        raise SubmissionRejected("submission_rejected")
    return SubmissionAcknowledgement(matcher.name)


_FAILURE_MESSAGE = re.compile(
    r"실패|오류|에러|불가|거절|거부|잘못|불일치|미처리|초과|만료|로그인|재인증|인증\s*(?:필요|후)|"
    r"이미.{0,15}(?:제출|입력|등록|처리|접수)|기간.{0,8}(?:아닙|종료|지났)|중복|"
    r"(?:등록|저장|처리|접수|제출|입력|확인).{0,12}(?:않|못|없|안\s*됩)|다시\s*시도|"
    r"\b(?:fail(?:ure|ed|s)?|errors?|invalid|denied|reject(?:ed)?|expired|unauthorized|"
    r"forbidden|exception|timeout|login|required|unsuccessful|not\s+(?:saved|accepted|submitted))\b",
    re.IGNORECASE,
)


def _busan_response_has_ambiguous_signal(payload: dict) -> bool:
    """Check both business codes and text, even when a concurrent field says Y."""
    outcomes = {
        "result": {"Y", "SUCCESS", "OK"},
        "success": {"TRUE", "Y", "1"},
        "ok": {"TRUE", "Y", "1"},
        "status": {"SUCCESS", "OK", "200"},
        "code": {"200", "OK", "SUCCESS"},
        "inputyn": {"Y"},
        "responsecode": {"OK", "200"},
        "eretcd": {"S"},
    }
    for field, value in payload.items():
        if value is None or value == [] or value == {}:
            continue
        name = field.replace("_", "").lower()
        text = str(value).strip()
        if not text:
            continue
        if name in outcomes and text.upper() not in outcomes[name]:
            return True
        if name.startswith(("error", "err", "fail")) and text.upper() not in {"0", "FALSE"}:
            return True
        if isinstance(value, str) and _FAILURE_MESSAGE.search(text):
            return True
        if isinstance(value, list) and any(
            isinstance(item, str) and _FAILURE_MESSAGE.search(item) for item in value
        ):
            return True
        if isinstance(value, dict) and _busan_response_has_ambiguous_signal(value):
            return True
        if isinstance(value, list) and any(
            _busan_response_has_ambiguous_signal(item) for item in value if isinstance(item, dict)
        ):
            return True
    return False


def build_payload(
    contract,
    window: MeterWindow,
    value: int,
    html: str,
    now: datetime,
    provider=None,
    *,
    revision: bool = False,
    revision_from: str | None = None,
) -> dict:
    # Local import avoids coupling read-only parsing to the transport at startup.
    from .portal import contracts_from_html, document, opaque, portal_date

    if now.tzinfo is None:
        raise SubmissionNotSent("invalid_submission_time")
    if type(value) is not int or not 0 <= value <= 99999:
        raise SubmissionNotSent("invalid_submission_value")
    if not window.is_open(now.date()):
        raise SubmissionNotSent("window_closed")
    if revision:
        if provider is None or not provider.supports_revision_submission:
            raise SubmissionNotSent("revision_submission_unsupported")
        if revision_from is None:
            raise SubmissionNotSent("revision_submission_unavailable")
        if window.submitted is not None and decimal(window.submitted) != decimal(revision_from):
            raise SubmissionNotSent("revision_state_changed")
        if int(decimal(revision_from)) == value:
            raise SubmissionNotSent("submission_value_unchanged")
    if (window.submitted is not None and not revision) or window.private.get("submission_blocked"):
        raise SubmissionNotSent("portal_reading_present")
    if value < decimal(window.previous):
        raise SubmissionNotSent("below_official_reading")
    if not any(
        c.key == contract.key and c.bpno == contract.bpno and c.cano == contract.cano
        for c in contracts_from_html(html, provider)
    ):
        raise SubmissionNotSent("submission_contract_changed")
    soup = document(html)
    matches = [n for n in soup.select('input[id^="list_cano_"]') if n.get("value") == contract.cano]
    if len(matches) != 1:
        raise SubmissionNotSent("submission_contract_changed")
    index = matches[0]["id"].removeprefix("list_cano_")
    owner = soup.find("input", id=f"list_bpname_{index}")
    if owner is None or not owner.get("value", "").strip():
        raise SubmissionNotSent("submission_metadata_missing")
    private = window.private
    meter = str(private.get("CERAET") or private.get("GERAET") or "")
    if not meter or ";" in meter or opaque(meter) != window.meter:
        raise SubmissionNotSent("submission_contract_changed")
    if (
        private.get("CANO", contract.cano) != contract.cano
        or private.get("BPNO", contract.bpno) != contract.bpno
    ):
        raise SubmissionNotSent("submission_contract_changed")
    if any(private.get(k) in (None, "") for k in ("ANLAGE", "V_LDO", "ADATSOLL1")):
        raise SubmissionNotSent("submission_metadata_missing")
    if window.planned != portal_date(private["ADATSOLL1"]):
        raise SubmissionNotSent("submission_contract_changed")
    # The inspected page references geraet_addr_0 but does not render it. jQuery
    # encodes its undefined value as an empty form field. Do not substitute a
    # different private address field without open-window validation.
    address = soup.find("input", id="geraet_addr_0")
    return {
        "bpno": contract.bpno,
        "name": owner["value"],
        "cano": contract.cano,
        "sernr": meter,
        "addr": address.get("value", "") if address else "",
        "cust_readingresult": str(value),
        "adatsoll1": str(private["ADATSOLL1"]),
        "v_ldo": str(private["V_LDO"]),
        "anlage": str(private["ANLAGE"]),
    }


def _reject_nonfinite(token):
    raise ValueError("Invalid JSON number")


def _unambiguous_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate response field")
        result[key] = value
    return result


async def send_once(
    session,
    base_url: str,
    payload: dict,
    *,
    timeout: float = 25,
    form_path: str = FORM_PATH,
    submit_path: str = SUBMIT_PATH,
    optimistic_busan: bool = False,
) -> SubmissionAcknowledgement | None:
    """One form POST, no redirects, login replay or retry of any kind."""
    try:
        async with session.post(
            base_url + submit_path,
            data=payload,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=timeout),
            headers={
                "Referer": base_url + form_path,
                "Origin": base_url,
                "X-Requested-With": "XMLHttpRequest",
            },
        ) as response:
            if response.status != 200:
                raise SubmissionUncertain("submission_uncertain")
            raw = bytearray()
            async for chunk in response.content.iter_chunked(4096):
                raw.extend(chunk)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise SubmissionUncertain("submission_uncertain")
            try:
                result = json.loads(
                    raw, parse_constant=_reject_nonfinite, object_pairs_hook=_unambiguous_object
                )
            except (ValueError, UnicodeError, RecursionError):
                raise SubmissionUncertain("submission_uncertain") from None
            if not isinstance(result, dict):
                raise SubmissionUncertain("submission_uncertain")
            acknowledgement = match_submission_acknowledgement(result, (RESULT_Y_N,))
            if optimistic_busan and _busan_response_has_ambiguous_signal(result):
                return None
            if acknowledgement is not None:
                return acknowledgement
            if optimistic_busan:
                return SubmissionAcknowledgement("busan_http_200_optimistic")
            return None
    except (aiohttp.ClientError, TimeoutError):
        raise SubmissionUncertain("submission_uncertain") from None
