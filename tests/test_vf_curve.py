"""Тесты валидации кривой V/F (tuner.validate_vf_curve) — без железа.

Проверяют, что до вызова IGCL кривая проходит форму/границы:
границы (не перегруз/не провал), монотонность, минимум точек.
"""

from __future__ import annotations

import pytest

from arctuner.tuner import (
    VF_MAX_FREQ_MHZ,
    VF_MAX_VOLTAGE_MV,
    SafetyLimitError,
    VfPoint,
    validate_vf_curve,
)


def _curve(*pairs: tuple[float, float]) -> list[VfPoint]:
    return [VfPoint(v, f) for v, f in pairs]


def test_accepts_valid_curve() -> None:
    validate_vf_curve(_curve((745, 770), (945, 2610), (1195, 3170)))


def test_rejects_single_point() -> None:
    with pytest.raises(SafetyLimitError):
        validate_vf_curve(_curve((800, 2000)))


def test_rejects_empty() -> None:
    with pytest.raises(SafetyLimitError):
        validate_vf_curve([])


def test_rejects_overvoltage() -> None:
    with pytest.raises(SafetyLimitError):
        validate_vf_curve(_curve((VF_MAX_VOLTAGE_MV + 1, 1000), (1300, 2000)))


def test_rejects_underfrequency_floor() -> None:
    with pytest.raises(SafetyLimitError):
        validate_vf_curve(_curve((800, 100), (900, 2000)))


def test_rejects_overfrequency() -> None:
    with pytest.raises(SafetyLimitError):
        validate_vf_curve(_curve((800, VF_MAX_FREQ_MHZ + 1), (900, VF_MAX_FREQ_MHZ + 2)))


def test_rejects_decreasing_frequency() -> None:
    with pytest.raises(SafetyLimitError):
        validate_vf_curve(_curve((800, 2000), (900, 1500)))


def test_rejects_decreasing_voltage() -> None:
    with pytest.raises(SafetyLimitError):
        validate_vf_curve(_curve((900, 1500), (800, 2000)))


def test_allows_equal_voltage_plateau() -> None:
    """Плоский участок (одно напряжение) допустим — убывания нет."""
    validate_vf_curve(_curve((800, 2000), (800, 2400), (900, 2600)))


def test_allows_equal_frequency_tail() -> None:
    """Хвост с одинаковой частотой (как стоковая 3170/3170) допустим."""
    validate_vf_curve(_curve((1095, 3050), (1145, 3170), (1195, 3170)))


class _FakeVfApi:
    """Дублёр IgclApi для apply_vf_curve: стоковая кривая + запись в DLL."""

    def __init__(self, stock_points: int = 3) -> None:
        from types import SimpleNamespace

        self.written: list[tuple[int, int]] = []
        self.waiver_calls = 0
        self._stock = [
            SimpleNamespace(voltage=800 + 100 * i, frequency=1000 + 500 * i)
            for i in range(stock_points)
        ]
        self.loader = SimpleNamespace(
            dll=SimpleNamespace(ctlOverclockWriteCustomVFCurve=self._write)
        )

    def read_vf_curve(self, _handle):
        return self._stock

    def set_overclock_waiver(self, _handle) -> None:
        self.waiver_calls += 1

    def _write(self, _handle, count, arr) -> int:
        self.written = [(arr[i].voltage, arr[i].frequency) for i in range(count)]
        return 0


def test_apply_vf_curve_rejects_points_collapsed_by_rounding() -> None:
    """Дробные точки, слипшиеся после округления в одну координату, — отказ."""
    from arctuner.tuner import apply_vf_curve

    api = _FakeVfApi()
    points = _curve((1000.2, 2000.2), (1000.4, 2000.4), (1100.0, 2500.0))

    with pytest.raises(SafetyLimitError, match="после округления"):
        apply_vf_curve(api, object(), points)
    assert api.written == []  # до драйвера кривая не дошла


def test_apply_vf_curve_writes_rounded_values() -> None:
    """Округлённые значения уходят в драйвер как целые мВ/МГц."""
    from arctuner.tuner import apply_vf_curve

    api = _FakeVfApi()
    points = _curve((1000.4, 2000.4), (1100.4, 2500.4), (1200.4, 3000.4))

    report = apply_vf_curve(api, object(), points)

    assert api.written == [(1000, 2000), (1100, 2500), (1200, 3000)]
    assert api.waiver_calls == 1
    assert report.field == "vfCurve"
