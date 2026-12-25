"""Установка portable GUI-обновления отдельным процессом после выхода приложения."""

from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable, Sequence
from ctypes import wintypes
from pathlib import Path

_MAX_ARCHIVE_SIZE = 200 * 1024 * 1024
_MAX_EXECUTABLE_SIZE = 150 * 1024 * 1024
_WAIT_TIMEOUT_MS = 120_000
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 0x00000102
_ERROR_INVALID_PARAMETER = 87


def _wait_for_process(process_id: int, timeout_ms: int = _WAIT_TIMEOUT_MS) -> None:
    """Ждёт завершения исходного GUI-процесса через Windows process handle."""
    if sys.platform != "win32":
        raise RuntimeError("Установка portable обновлений поддерживается только в Windows.")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    process = kernel32.OpenProcess(_SYNCHRONIZE, False, process_id)
    if not process:
        error = ctypes.get_last_error()
        if error == _ERROR_INVALID_PARAMETER:
            return  # GUI успел завершиться до OpenProcess
        raise OSError(error, "Не удалось открыть процесс ArcTune для ожидания")
    try:
        result = kernel32.WaitForSingleObject(process, timeout_ms)
        if result == _WAIT_TIMEOUT:
            raise TimeoutError("ArcTune не завершился за отведённое время.")
        if result != _WAIT_OBJECT_0:
            raise OSError(ctypes.get_last_error(), "Ошибка ожидания завершения ArcTune")
    finally:
        kernel32.CloseHandle(process)


def _clean_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for key in tuple(environment):
        if key.startswith("_PYI") or key == "_MEIPASS2":
            environment.pop(key, None)
    return environment


def _launch_executable(path: Path, arguments: Sequence[str]) -> subprocess.Popen[bytes]:
    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    creation_flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    return subprocess.Popen(
        [str(path), *arguments],
        cwd=path.parent,
        env=_clean_environment(),
        close_fds=True,
        creationflags=creation_flags,
    )


def _verify_process_started(process: object) -> None:
    """Считает startup успешным, если новый GUI не завершился за 5 секунд."""
    if not isinstance(process, subprocess.Popen):
        return
    try:
        return_code = process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        return
    raise RuntimeError(f"Новая версия ArcTune завершилась при запуске (код {return_code}).")


def _unique_sibling(target: Path, suffix: str) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    candidate = target.with_name(f"{target.name}.{suffix}-{stamp}")
    sequence = 1
    while candidate.exists():
        candidate = target.with_name(f"{target.name}.{suffix}-{stamp}-{sequence}")
        sequence += 1
    return candidate


def _extract_executable(archive_path: Path, destination_dir: Path) -> Path:
    if not archive_path.is_file() or archive_path.stat().st_size > _MAX_ARCHIVE_SIZE:
        raise RuntimeError("Архив обновления отсутствует или превышает лимит размера.")
    try:
        with zipfile.ZipFile(archive_path) as archive:
            entries = [item for item in archive.infolist() if item.filename == "arctune-gui.exe"]
            if len(entries) != 1 or entries[0].file_size <= 0:
                raise RuntimeError("Архив должен содержать ровно один arctune-gui.exe.")
            entry = entries[0]
            if entry.file_size > _MAX_EXECUTABLE_SIZE:
                raise RuntimeError("GUI-файл в архиве превышает допустимый размер.")
            with tempfile.NamedTemporaryFile(
                prefix=".arctune-update-",
                suffix=".tmp",
                dir=destination_dir,
                delete=False,
            ) as staged:
                staged_path = Path(staged.name)
                with archive.open(entry) as source:
                    shutil.copyfileobj(source, staged, length=1024 * 1024)
                staged.flush()
                os.fsync(staged.fileno())
            if staged_path.stat().st_size != entry.file_size:
                staged_path.unlink(missing_ok=True)
                raise RuntimeError("Размер извлечённого GUI-файла не совпадает с ZIP.")
            return staged_path
    except zipfile.BadZipFile as exc:
        raise RuntimeError("Архив обновления повреждён.") from exc


def install_update_archive(
    archive_path: str | Path,
    expected_sha256: str,
    process_id: int,
    *,
    executable_path: str | Path,
    restart_minimized: bool = False,
    wait_for_process: Callable[[int], None] = _wait_for_process,
    launch_executable: Callable[
        [Path, Sequence[str]], subprocess.Popen[bytes] | None
    ] = _launch_executable,
) -> Path:
    """Проверяет архив, ждёт старый процесс и атомарно заменяет portable GUI.

    Returns:
        Путь к сохранённой резервной копии предыдущего EXE.

    Raises:
        RuntimeError: архив, digest, ожидание или установка некорректны.
    """
    archive = Path(archive_path)
    target = Path(executable_path).resolve()
    if target.name.lower() != "arctune-gui.exe" or not target.is_file():
        raise RuntimeError("Целевой файл должен быть существующим arctune-gui.exe.")
    if not re_full_sha256(expected_sha256):
        raise RuntimeError("Неверный формат SHA-256 для обновления.")
    if archive.stat().st_size > _MAX_ARCHIVE_SIZE:
        raise RuntimeError("Архив обновления превышает допустимый размер.")
    digest = hashlib.sha256()
    with archive.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    actual_sha256 = digest.hexdigest()
    if actual_sha256.lower() != expected_sha256.lower():
        raise RuntimeError("SHA-256 архива обновления не совпадает.")

    wait_for_process(process_id)
    staged_path = _extract_executable(archive, target.parent)
    backup_path = _unique_sibling(target, "previous")
    failed_path = _unique_sibling(target, "failed-update")
    try:
        shutil.copy2(target, backup_path)
        os.replace(staged_path, target)
        arguments = ("--minimized",) if restart_minimized else ()
        try:
            process = launch_executable(target, arguments)
            _verify_process_started(process)
        except Exception as exc:
            os.replace(target, failed_path)
            os.replace(backup_path, target)
            try:
                launch_executable(target, arguments)
            except Exception as restart_exc:
                raise RuntimeError(
                    "Новый файл не запустился; старая версия восстановлена, "
                    "но её запуск также завершился ошибкой."
                ) from restart_exc
            raise RuntimeError(
                f"Новая версия не запустилась; старая версия восстановлена и запущена. "
                f"Неудачный файл сохранён: {failed_path.name}"
            ) from exc
        return backup_path
    except Exception:
        staged_path.unlink(missing_ok=True)
        raise


def re_full_sha256(value: str) -> bool:
    """True только для 64 шестнадцатеричных символов."""
    return len(value) == 64 and all(character in "0123456789abcdefABCDEF" for character in value)


def run_update_helper(arguments: Sequence[str]) -> int:
    """Helper: archive, SHA-256, PID, target EXE, optional ``--minimized``."""
    if len(arguments) not in (4, 5):
        raise RuntimeError("Неверные параметры helper обновления.")
    archive_path, expected_sha256, raw_process_id, executable_path = arguments[:4]
    try:
        process_id = int(raw_process_id)
    except ValueError as exc:
        raise RuntimeError("PID исходного процесса некорректен.") from exc
    backup = install_update_archive(
        archive_path,
        expected_sha256,
        process_id,
        executable_path=executable_path,
        restart_minimized=len(arguments) == 5 and arguments[4] == "--minimized",
    )
    Path(archive_path).unlink(missing_ok=True)
    return 0 if backup else 1
