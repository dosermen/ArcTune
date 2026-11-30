"""Стресс-нагрузка и проверка нагрузки для AutoTune.

Проверка нагрузки — по дельте activity_counter из телеметрии (тот же
критерий, что у autofind._wait_for_load). Чтение передаётся как колбэк
`read_telemetry`, поэтому модуль не привязан к IgclApi напрямую.

Внешний стресс-нагрузчик запускается один раз перед поиском (external_cmd
в TuningConfig) и останавливается ПОСЛЕ поиска. Команда из профиля
разбирается на [exe, arg...] и запускается без shell: `&&`, `|`, `%VAR%`
и прочий shell-синтаксис не исполняются. Потомки процесса снимаются
через taskkill /T.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
import time
from collections.abc import Callable

from arctuner.igcl.api import TelemetrySnapshot
from arctuner.tuner import SafetyLimitError

# Запуск из GUI: окно консоли не должно вспыхивать (на не-Windows — 0).
_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _activity(read_telemetry: Callable[[], TelemetrySnapshot]) -> int | None:
    """Считывает activity_counter через переданный источник телеметрии.

    Сбой чтения телеметрии — не «нет нагрузки»: ошибка пробрасывается
    вызывающему (правило проекта: ошибки IGCL не глотаются).
    """
    return read_telemetry().activity_counter


def verify_stress(
    read_telemetry: Callable[[], TelemetrySnapshot],
    *,
    interval: float = 0.5,
    timeout: float = 6.0,
    stop_check: Callable[[], bool] | None = None,
) -> bool:
    """Проверка: GPU под нагрузкой? (без запуска процессов, только замер).

    Args:
        read_telemetry: колбэк-источник снимков телеметрии.
        interval: пауза между замерами.
        timeout: максимум ожидания роста активности; 0 — одно чтение
            с паузой 0.1 с (activity_counter обновляется не мгновенно).
        stop_check: необязательный предикат отмены; True — сразу вернуть False.
            Вызывающий должен отдельно проверить флаг и поставить честную
            причину «остановлено», а не «нет нагрузки».

    Returns:
        True, если activity_counter вырос хотя бы раз (GPU реально работает).
    """
    if timeout <= 0:
        # Одно чтение с паузой — activity_counter обновляется драйвером не мгновенно.
        t1 = read_telemetry()
        time.sleep(0.1)
        if stop_check is not None and stop_check():
            return False
        t2 = read_telemetry()
        return bool(
            t1.activity_counter is not None
            and t2.activity_counter is not None
            and t2.activity_counter > t1.activity_counter
        )

    deadline = time.monotonic() + timeout
    prev = _activity(read_telemetry)
    while time.monotonic() < deadline:
        time.sleep(max(interval, 0.05))
        if stop_check is not None and stop_check():
            # Отмена во время ожидания нагрузки: не досыпаем весь timeout.
            return False
        cur = _activity(read_telemetry)
        if prev is not None and cur is not None and cur > prev:
            return True
        prev = cur
    return False


def launch_stress(
    read_telemetry: Callable[[], TelemetrySnapshot],
    *,
    external_cmd: str | None = None,
    settle_time: float = 2.0,
    verify_interval: float = 1.0,
    verify_timeout: float = 60.0,
) -> bool:
    """Запускает стресс-нагрузку (если задана команда) и ждёт подтверждения.

    Args:
        read_telemetry: колбэк-источник снимков телеметрии.
        external_cmd: команда стресса; None — пользователь запускает сам.
        settle_time: пауза перед первой проверкой (дать процессу стартовать).
        verify_interval: интервал опроса activity_counter.
        verify_timeout: максимум времени на подтверждение нагрузки.

    Returns:
        True, если GPU начал работать.

    Raises:
        OSError: внешний процесс не удалось запустить (cmd=None — нет).
    """
    if external_cmd and start_external(external_cmd) is None:
        raise OSError(f"не удалось запустить стресс-нагрузчик: {external_cmd}")
    time.sleep(settle_time)
    deadline = time.monotonic() + verify_timeout
    prev = _activity(read_telemetry)
    while time.monotonic() < deadline:
        time.sleep(verify_interval)
        cur = _activity(read_telemetry)
        if prev is not None and cur is not None and cur > prev:
            return True
        prev = cur
    return False


def split_command(cmd: str) -> list[str]:
    """Разбирает строку команды на [exe, arg...] без участия shell.

    Windows-пути с пробелами задаются в кавычках; кавычки снимаются, чтобы
    Popen получил чистый аргумент. ``posix=False`` сохраняет обратные слэши
    в путях (``C:\\Program Files\\...``), которые posix-режим съел бы.

    Args:
        cmd: строка команды из профиля/настройки, например
            ``"C:\\bench\\bench.exe" --run 60``.

    Returns:
        Непустой список: первый элемент — исполняемый файл, далее аргументы.

    Raises:
        SafetyLimitError: пустая команда или незакрытая кавычка.
    """
    try:
        parts = shlex.split(cmd, posix=False)
    except ValueError as exc:
        raise SafetyLimitError(f"команда стресс-нагрузчика не разбирается: {exc}") from exc
    if not parts:
        raise SafetyLimitError("команда стресс-нагрузчика пуста")
    return [
        part[1:-1] if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'" else part
        for part in parts
    ]


def start_external(cmd: str) -> subprocess.Popen | None:
    """Запускает внешний стресс-нагрузчик без shell.

    Returns:
        Объект процесса; None — запуск не удался (файл не найден и т.п.).
    """
    try:
        args = split_command(cmd)
        return subprocess.Popen(
            args,
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,  # окно консоли не должно вспыхивать из GUI
        )
    except (OSError, SafetyLimitError):
        return None


def terminate_stress(proc: subprocess.Popen) -> None:
    """Останавливает стресс-нагрузчик вместе с дочерними процессами.

    Windows: нагрузчик может породить свои процессы — terminate() снимет
    только родителя, поэтому дерево снимается taskkill /T по PID.
    """
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            timeout=10.0,
            creationflags=_NO_WINDOW,
        )
    else:
        proc.terminate()
    proc.wait(timeout=5.0)


def wait_for_load(
    read_telemetry: Callable[[], TelemetrySnapshot],
    *,
    timeout: float = 60.0,
    interval: float = 0.5,
) -> bool:
    """Ждёт появления нагрузки (обёртка verify_stress, совместимый интерфейс)."""
    return verify_stress(read_telemetry, interval=interval, timeout=timeout)
