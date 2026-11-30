"""Жизненный цикл IGCL: закрытие handle и ошибки открытия.

Проверяют, что сбой ctlClose не оставляет объект с «живым» handle и
незакрытым собственным loader, а ошибка закрытия при неудачном open()
не подменяет исходную причину.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from arctuner import context as context_module
from arctuner.context import GpuContext
from arctuner.igcl.api import IgclApi, IgclError
from arctuner.tuner import SafetyLimitError

_HANDLE = 0x1234


class _LoaderStub:
    """Дублёр IgclLoader: запоминает close() и отдаёт dll с ctlClose."""

    def __init__(self, close_code: int = 0) -> None:
        self.closed = False
        self.close_code = close_code
        self.dll = SimpleNamespace(ctlClose=self._ctl_close)

    def has(self, _name: str) -> bool:
        return True

    def _ctl_close(self, _handle) -> int:
        return self.close_code

    def close(self) -> None:
        self.closed = True


def _api_with_loader(loader: _LoaderStub, *, owns: bool = True) -> IgclApi:
    api = IgclApi.__new__(IgclApi)  # без _configure_signatures: dll — дублёр
    api.loader = loader
    api._owns_loader = owns
    api._api = _HANDLE
    return api


def test_shutdown_closes_loader_and_clears_handle() -> None:
    loader = _LoaderStub()
    api = _api_with_loader(loader)

    api.shutdown()

    assert api._api is None
    assert loader.closed is True


def test_shutdown_clears_handle_and_loader_even_if_ctlclose_fails() -> None:
    """Ошибка ctlClose не оставляет handle и не держит DLL до конца процесса."""
    loader = _LoaderStub(close_code=1)
    api = _api_with_loader(loader)

    with pytest.raises(IgclError, match="ctlClose"):
        api.shutdown()

    assert api._api is None
    assert loader.closed is True


def test_shutdown_does_not_close_foreign_loader() -> None:
    """Переданный снаружи loader — чужие ресурсы, закрывать нельзя."""
    loader = _LoaderStub()
    api = _api_with_loader(loader, owns=False)

    api.shutdown()

    assert api._api is None
    assert loader.closed is False


class _FailingShutdownApi:
    """Дублёр IgclApi: initialize ок, shutdown всегда падает."""

    shutdown_calls = 0

    def initialize(self) -> None:
        pass

    def shutdown(self) -> None:
        type(self).shutdown_calls += 1
        raise IgclError(1, "ctlClose")


def test_open_keeps_original_error_when_shutdown_fails(monkeypatch) -> None:
    """Сбой закрытия не должен подменять причину неудачного open()."""
    _FailingShutdownApi.shutdown_calls = 0
    monkeypatch.setattr(context_module, "IgclApi", _FailingShutdownApi)

    def _no_devices(_api):
        raise RuntimeError("нет доступных устройств IGCL")

    monkeypatch.setattr(context_module, "find_arc_adapter", _no_devices)

    ctx = GpuContext()
    with pytest.raises(RuntimeError, match="нет доступных устройств IGCL"):
        ctx.open()

    assert _FailingShutdownApi.shutdown_calls == 1  # попытка закрытия была


def test_open_reports_missing_arc_when_shutdown_fails(monkeypatch) -> None:
    """Нет Arc + сбой ctlClose → честное «не найдена», а не ошибка закрытия."""
    _FailingShutdownApi.shutdown_calls = 0
    monkeypatch.setattr(context_module, "IgclApi", _FailingShutdownApi)
    monkeypatch.setattr(context_module, "find_arc_adapter", lambda _api: None)

    ctx = GpuContext()
    with pytest.raises(SafetyLimitError, match="не найдена"):
        ctx.open()

    assert _FailingShutdownApi.shutdown_calls == 1
