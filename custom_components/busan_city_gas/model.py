"""Pure calculation layer; no network, Home Assistant or credential dependencies."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any


class GasError(Exception):
    """A safe, machine-readable error code (never a raw server response)."""


def decimal(value: Any) -> Decimal:
    try:
        result = Decimal(str(value).replace(",", ""))
    except (ValueError, InvalidOperation):
        raise GasError("invalid_number") from None
    if not result.is_finite() or result < 0:
        raise GasError("invalid_number")
    return result


def trunc(value: Decimal, places: int = 0) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_DOWN)


def pulse_volume(value: Decimal, step: Decimal) -> Decimal:
    """Remove small float drift only near whole counts of a configured pulse."""
    if step <= 0 or value <= 0:
        return value
    nearest = (value / step).to_integral_value() * step
    tolerance = min(step / 20, Decimal("0.0005"))
    if nearest > 0 and abs(value - nearest) <= tolerance:
        return nearest
    return value


@dataclass
class Segment:
    start: str
    end: str
    previous: str
    current: str
    coefficient: str
    heat_factor: str
    meter: str = ""

    @property
    def usage(self) -> Decimal:
        result = decimal(self.current) - decimal(self.previous)
        if result < 0:
            raise GasError("invalid_bill_segment")
        return result

    @property
    def heat(self) -> Decimal:
        return trunc(self.usage * decimal(self.coefficient) * decimal(self.heat_factor), 4)


@dataclass
class Bill:
    month: str
    amount: str | None
    segments: list[Segment]
    base_charge: str | None = "900"
    price_lines: list[tuple[str, str]] = field(default_factory=list)
    due_date: str | None = None
    unsupported_adjustments: bool = False
    reported_usage: str | None = None
    period_start: str | None = None
    period_end: str | None = None
    closing_reading: str | None = None
    meter_id: str | None = None

    @property
    def usage(self) -> Decimal:
        if not self.segments:
            return decimal(self.reported_usage) if self.reported_usage is not None else None
        return sum((s.usage for s in self.segments), Decimal(0))

    @property
    def heat(self) -> Decimal:
        if not self.segments:
            return None
        return sum((s.heat for s in self.segments), Decimal(0))

    @property
    def start(self) -> date:
        if not self.segments:
            return date.fromisoformat(self.period_start) if self.period_start else None
        return date.fromisoformat(self.segments[0].start)

    @property
    def end(self) -> date:
        if not self.segments:
            return date.fromisoformat(self.period_end) if self.period_end else None
        return date.fromisoformat(self.segments[-1].end)

    @property
    def last_reading(self):
        return self.segments[-1].current if self.segments else self.closing_reading

    @property
    def meter(self):
        return self.segments[-1].meter if self.segments else self.meter_id

    def reconstructed(self) -> Decimal:
        subtotal = decimal(self.base_charge) + sum(
            (trunc(decimal(heat) * decimal(price)) for heat, price in self.price_lines),
            Decimal(0),
        )
        return trunc((subtotal + trunc(subtotal / 10)) / 10) * 10

    def dump(self) -> dict:
        return asdict(self)

    @classmethod
    def load(cls, data: dict) -> Bill:
        return cls(**{**data, "segments": [Segment(**s) for s in data["segments"]]})


@dataclass
class Tariff:
    effective: str
    bands: list[dict]
    base_charge: str
    profile: str = "residential"

    @classmethod
    def load(cls, data: dict) -> Tariff:
        if "bands" in data:
            return cls(**data)
        return cls(
            data["effective"],
            [
                {"up_to_mj": data.get("threshold_mj", "516"), "rate": data["first_rate"]},
                {"up_to_mj": None, "rate": data["second_rate"]},
            ],
            data.get("base_charge", "0"),
        )

    def estimate(
        self, usage: Decimal, coefficient: str, heat_factor: str, base: str | None = None
    ) -> Decimal:
        heat = trunc(usage * decimal(coefficient) * decimal(heat_factor), 4)
        remaining, prior = heat, Decimal(0)
        energy = Decimal(0)
        for band in self.bands:
            limit = decimal(band["up_to_mj"]) if band.get("up_to_mj") is not None else None
            quantity = remaining if limit is None else min(remaining, limit - prior)
            if quantity > 0:
                energy += trunc(quantity * decimal(band["rate"]))
                remaining -= quantity
            if limit is not None:
                prior = limit
            if remaining <= 0:
                break
        if remaining > 0:
            raise GasError("tariff_schema_changed")
        subtotal = decimal(base if base is not None else self.base_charge) + energy
        return trunc((subtotal + trunc(subtotal / 10)) / 10) * 10


@dataclass
class MeterWindow:
    start: str
    end: str
    previous: str
    meter: str
    planned: str | None = None
    eligible: bool = False
    submitted: str | None = None
    # Raw identification is private to the transport, never exposed by snapshot.
    private: dict = field(default_factory=dict, repr=False)

    @property
    def cycle(self) -> str:
        return self.private.get("cycle_id") or f"{self.meter}:{self.start}:{self.end}"

    def is_open(self, today: date) -> bool:
        return self.eligible and date.fromisoformat(self.start) <= today <= date.fromisoformat(
            self.end
        )


@dataclass
class Estimate:
    """Atomic checkpoint: estimate, source cursor, last physical anchor and day bins."""

    value: str | None = None
    source_last: str | None = None
    source_at: str | None = None
    actual: str | None = None
    actual_at: str | None = None
    gap: bool = True
    days: dict[str, dict] = field(default_factory=dict)
    history: list[dict] = field(default_factory=list)

    def record(self, kind: str, now: datetime, **values: Any) -> None:
        self.history.append({"kind": kind, "at": now.isoformat(), **values})
        self.history = self.history[-200:]

    def invalidate(self, now: datetime) -> None:
        self.gap = True
        day = self.days.setdefault(now.date().isoformat(), {"volume": "0", "complete": False})
        day.update(complete=False, invalid=True)

    @property
    def adjustment_pending(self) -> bool:
        for event in reversed(self.history):
            if event.get("kind") in ("physical", "adjustment"):
                return event["kind"] == "adjustment"
        return False

    def observe(
        self,
        raw: Any,
        now: datetime,
        *,
        pulse_m3: Decimal | None = None,
        changed_at: datetime | None = None,
    ) -> None:
        try:
            current = decimal(raw)
        except GasError:
            self.invalidate(now)
            return
        today = now.date().isoformat()
        self.days.setdefault(today, {"volume": "0", "complete": False})
        if self.source_last is not None and self.source_at is not None:
            previous = decimal(self.source_last)
            prior_at = datetime.fromisoformat(self.source_at)
            delta = current - previous
            if delta < 0:
                # A reset can hide pre-reset pulses. Preserve visible post-reset
                # usage, but require physical calibration before unattended writes.
                delta = current
                self.invalidate(now)
                self.record("source_reset", now)
            if pulse_m3:
                delta = pulse_volume(delta, pulse_m3)
            if prior_at.date() != now.date():
                # A timestamped first pulse after midnight belongs to the new day.
                # A missing checkpoint, restart gap or unlocated delta is ambiguous.
                continuous = (
                    not self.gap
                    and prior_at.date() + timedelta(days=1) == now.date()
                    and 0 < (now - prior_at).total_seconds() <= 120
                    and (
                        delta == 0
                        or (
                            pulse_m3 is not None
                            and pulse_m3 > 0
                            and delta % pulse_m3 == 0
                            and changed_at is not None
                            and prior_at < changed_at <= now
                            and changed_at.astimezone(now.tzinfo).date() == now.date()
                        )
                    )
                )
                previous_day = self.days.setdefault(prior_at.date().isoformat(), {"volume": "0"})
                previous_day["complete"] = (
                    previous_day.get("started", False)
                    and not previous_day.get("invalid", False)
                    and continuous
                )
                if continuous and self.value is not None and not self.adjustment_pending:
                    previous_day["closing"] = self.value
                self.days[today]["complete"] = False
                self.days[today]["started"] = continuous
                if not continuous:
                    previous_day["invalid"] = self.days[today]["invalid"] = True
            if self.value is not None:
                self.value = str(decimal(self.value) + delta)
            self.days[today]["volume"] = str(decimal(self.days[today]["volume"]) + delta)
        self.source_last = str(current)
        self.source_at = now.isoformat()
        cutoff = (now.date() - timedelta(days=15)).isoformat()
        self.days = {key: item for key, item in self.days.items() if key >= cutoff}

    def calibrate(
        self,
        reading: Any,
        raw: Any,
        now: datetime,
        *,
        physical: bool,
        accept_large: bool = False,
        replace_meter: bool = False,
    ) -> None:
        value = decimal(reading)
        if value > 99999:
            raise GasError("reading_out_of_range")
        if self.actual is not None and value < decimal(self.actual) and not replace_meter:
            raise GasError("below_last_physical")
        if self.value is not None and abs(value - decimal(self.value)) > 5 and not accept_large:
            raise GasError("confirm_large_correction")
        if raw is not None:
            decimal(raw)  # Validate before mutating the checkpoint.
            self.observe(raw, now)
        old = self.value
        self.value = str(value)
        if physical:
            self.actual, self.actual_at = str(value), now.isoformat()
            self.gap = raw is None
        if replace_meter:
            self.days.clear()
        self.record(
            "physical" if physical else "adjustment",
            now,
            value=str(value),
            previous=old,
            meter_replaced=replace_meter,
        )

    def average(self, today: date) -> tuple[Decimal | None, int]:
        # Completed LOCAL calendar days only; never an average of active hours.
        selected = [
            decimal(day["volume"])
            for key, day in self.days.items()
            if today - timedelta(days=14) <= date.fromisoformat(key) < today
            and day.get("complete")
            and decimal(day["volume"]) > 0
        ]
        return (sum(selected, Decimal(0)) / len(selected), len(selected)) if selected else (None, 0)

    def dump(self) -> dict:
        return asdict(self)


def forecast(
    estimate: Estimate,
    bills: list[Bill],
    window: MeterWindow | None,
    source_configured: bool,
    now: datetime,
    tariff: Tariff | None,
    caloric: dict | None = None,
    sensorless=None,
) -> dict:
    """Separate register estimate, consumption, full-period forecast and amounts."""
    result: dict = {
        "reading": estimate.value,
        "origin": "sensor" if source_configured else "manual",
        "average": None,
        "average_days": 0,
        "usage": None,
        "projected_usage": None,
        "accrued_amount": None,
        "projected_amount": None,
        "period_start": None,
        "period_end": None,
        "period_end_estimated": True,
        "quality": "insufficient_data",
    }
    if not source_configured:
        if sensorless is None:
            # Standalone callers use the same engine without persistent checkpoints.
            from .sensorless import SensorlessModel

            sensorless = SensorlessModel()
            sensorless.sync(bills, window, estimate, now)
        result.update(sensorless.snapshot(now))
    if source_configured:
        avg, count = estimate.average(now.date())
        result.update(average=str(avg) if avg is not None else None, average_days=count)
    if not bills or window is None or window.planned is None:
        return result
    latest = max(bills, key=lambda b: b.month)
    if latest.end is None or latest.last_reading is None or not latest.meter:
        return result
    start = latest.end + timedelta(days=1)
    end = date.fromisoformat(window.planned)
    closing = None
    if source_configured and start <= end < now.date() and now.date().isoformat() <= window.end:
        closing = estimate.days.get(end.isoformat(), {}).get("closing")
    if closing is None and not start <= now.date() <= end:
        return result
    if closing is not None:
        result["period_closed"] = True
    result.update(period_start=start.isoformat(), period_end=end.isoformat())
    duration = (end - start).days + 1
    elapsed = (
        Decimal(
            str((now - datetime.combine(start, datetime.min.time(), now.tzinfo)).total_seconds())
        )
        / 86400
    )
    remaining = max(Decimal(0), Decimal(duration) - elapsed)
    usage = projected = None
    if source_configured:
        if estimate.value is not None and not estimate.gap:
            # Physical meter identity must agree with the latest bill.
            if latest.meter == window.meter:
                usage = decimal(closing if closing is not None else estimate.value) - decimal(
                    latest.last_reading
                )
                if usage < 0:
                    usage = None
            if usage is not None:
                if closing is not None:
                    projected = usage
                elif avg is not None:
                    projected = usage + avg * remaining
    elif result["reading"] is not None and latest.meter == window.meter:
        usage = decimal(result["reading"]) - decimal(latest.last_reading)
        if usage < 0:
            usage = None
        if usage is not None:
            extra = sensorless.future_usage(
                now, datetime.combine(end + timedelta(days=1), datetime.min.time(), now.tzinfo)
            )
            if extra is not None:
                projected = usage + extra
    if usage is not None:
        result["usage"] = str(usage)
    if projected is not None:
        result.update(projected_usage=str(projected), quality="estimated")
    if (
        tariff
        and latest.segments
        and not latest.unsupported_adjustments
        and tariff.effective <= now.date().isoformat()
    ):
        segment = latest.segments[-1]
        heat_factor = segment.heat_factor
        if (
            caloric
            and caloric["start"] == start.isoformat()
            and caloric["end"] <= now.date().isoformat()
        ):
            heat_factor = caloric["factor"]
            result["heat_coverage_end"] = caloric["end"]
            result["heat_partial"] = caloric["partial"]
        for name, volume in [("accrued_amount", usage), ("projected_amount", projected)]:
            if volume is not None:
                result[name] = str(
                    tariff.estimate(volume, segment.coefficient, heat_factor, latest.base_charge)
                )
        result["heat_factor"] = heat_factor
        result["factors_source"] = (
            "current_heat_previous_volume_provisional"
            if result.get("heat_coverage_end")
            else "latest_bill_provisional"
        )
        result["tariff_effective"] = tariff.effective
    return result
