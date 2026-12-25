"""Проверка опубликованных версий ArcTune без блокировки GUI."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from PySide6.QtCore import QObject, QSettings, Signal

from arctuner import __version__

REPOSITORY = "dosermen/ArcTune"
RELEASES_API_URL = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=100"
UPDATE_CHECK_INTERVAL_S = 24 * 60 * 60
_REQUEST_TIMEOUT_S = 6
_DOWNLOAD_TIMEOUT_S = 30
_MAX_ASSET_SIZE = 200 * 1024 * 1024
_VERSION_PATTERN = re.compile(r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_SHA256_PATTERN = re.compile(r"^sha256:[0-9a-fA-F]{64}$")


@dataclass(frozen=True)
class ReleaseInfo:
    """Подходящий опубликованный GUI-релиз."""

    version: str
    page_url: str
    asset_url: str | None = None
    sha256: str | None = None
    asset_size: int | None = None


def _settings() -> QSettings:
    return QSettings("ArcTune", "ArcTune")


def load_automatic_update_checks() -> bool:
    """Автоматическая фоновая проверка включена по умолчанию."""
    value = _settings().value("updates/automatic_check", True)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def save_automatic_update_checks(enabled: bool) -> None:
    _settings().setValue("updates/automatic_check", bool(enabled))


def automatic_check_due(now: float | None = None) -> bool:
    """Проверяет, пора ли выполнять фоновую проверку (не чаще раза в сутки)."""
    last_check = _settings().value("updates/last_check", 0)
    if isinstance(last_check, (int, float, str)):
        try:
            last_check_s = float(last_check)
        except ValueError:
            last_check_s = 0.0
    else:
        last_check_s = 0.0
    current_time = time.time() if now is None else now
    return current_time - last_check_s >= UPDATE_CHECK_INTERVAL_S


def mark_update_check_completed(now: float | None = None) -> None:
    _settings().setValue("updates/last_check", time.time() if now is None else now)


def _parse_version(tag: object) -> tuple[int, int, int] | None:
    if not isinstance(tag, str):
        return None
    match = _VERSION_PATTERN.fullmatch(tag)
    if match is None:
        return None
    parts = tuple(int(part) for part in match.groups())
    return parts[0], parts[1], parts[2]


def _release_info(releases: object, current_version: str = __version__) -> ReleaseInfo | None:
    """Выбирает новый релиз с GUI-архивом, включая текущий prerelease-канал."""
    current = _parse_version(current_version)
    if current is None or not isinstance(releases, list):
        return None

    candidates: list[tuple[tuple[int, int, int], ReleaseInfo]] = []
    for release in releases:
        if not isinstance(release, dict) or release.get("draft") is True:
            continue
        version = _parse_version(release.get("tag_name"))
        page_url = release.get("html_url")
        assets = release.get("assets")
        if version is None or version <= current or not isinstance(page_url, str):
            continue
        parsed_url = urlparse(page_url)
        if (
            parsed_url.scheme != "https"
            or parsed_url.hostname != "github.com"
            or not parsed_url.path.startswith(f"/{REPOSITORY}/releases/tag/")
        ):
            continue
        if not isinstance(assets, list):
            continue
        asset = next(
            (
                item
                for item in assets
                if isinstance(item, dict) and item.get("name") == "arctune-gui-x64.zip"
            ),
            None,
        )
        if asset is None:
            continue
        asset_url = asset.get("browser_download_url")
        digest = asset.get("digest")
        size = asset.get("size")
        if isinstance(asset_url, str):
            parsed_asset_url = urlparse(asset_url)
            if (
                parsed_asset_url.scheme != "https"
                or parsed_asset_url.hostname != "github.com"
                or not parsed_asset_url.path.startswith(f"/{REPOSITORY}/releases/download/")
            ):
                asset_url = None
        else:
            asset_url = None
        sha256 = (
            digest[7:].lower()
            if isinstance(digest, str) and _SHA256_PATTERN.fullmatch(digest)
            else None
        )
        asset_size = size if type(size) is int and 0 < size <= 200 * 1024 * 1024 else None
        candidates.append(
            (
                version,
                ReleaseInfo(
                    ".".join(map(str, version)),
                    page_url,
                    asset_url,
                    sha256,
                    asset_size,
                ),
            )
        )

    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def check_latest_release(current_version: str = __version__) -> ReleaseInfo | None:
    """Получает GitHub Releases и возвращает новую версию с GUI-архивом."""
    request = Request(
        RELEASES_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "ArcTune-update-check",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urlopen(request, timeout=_REQUEST_TIMEOUT_S) as response:
            payload = json.loads(response.read())
    except (OSError, URLError, json.JSONDecodeError) as exc:
        raise RuntimeError("Не удалось связаться с GitHub Releases.") from exc
    if not isinstance(payload, list):
        raise RuntimeError("GitHub вернул некорректный список релизов.")
    return _release_info(payload, current_version)


def download_release_asset(release: ReleaseInfo) -> Path:
    """Скачивает GUI-архив и проверяет его размер и SHA-256 до передачи helper."""
    if release.asset_url is None or release.sha256 is None or release.asset_size is None:
        raise RuntimeError("В релизе нет проверяемого GUI-архива с SHA-256 digest.")
    if not 0 < release.asset_size <= _MAX_ASSET_SIZE:
        raise RuntimeError("Размер архива обновления превышает допустимый лимит.")

    parsed_url = urlparse(release.asset_url)
    if (
        parsed_url.scheme != "https"
        or parsed_url.hostname != "github.com"
        or not parsed_url.path.startswith(f"/{REPOSITORY}/releases/download/")
    ):
        raise RuntimeError("Ссылка на архив обновления не принадлежит релизам ArcTune.")

    request = Request(
        release.asset_url,
        headers={"User-Agent": "ArcTune-updater", "Accept": "application/octet-stream"},
    )
    temporary_path: Path | None = None
    digest = hashlib.sha256()
    downloaded = 0
    try:
        with urlopen(request, timeout=_DOWNLOAD_TIMEOUT_S) as response:
            final_url = urlparse(response.geturl())
            if final_url.scheme != "https" or final_url.hostname not in {
                "github.com",
                "release-assets.githubusercontent.com",
                "objects.githubusercontent.com",
            }:
                raise RuntimeError("GitHub перенаправил загрузку на неизвестный сервер.")
            with tempfile.NamedTemporaryFile(
                prefix="arctune-update-",
                suffix=".zip",
                delete=False,
            ) as archive:
                temporary_path = Path(archive.name)
                while chunk := response.read(64 * 1024):
                    downloaded += len(chunk)
                    if downloaded > release.asset_size or downloaded > _MAX_ASSET_SIZE:
                        raise RuntimeError("Загруженный архив больше размера из GitHub API.")
                    digest.update(chunk)
                    archive.write(chunk)
                archive.flush()
                os.fsync(archive.fileno())
        if downloaded != release.asset_size:
            raise RuntimeError("Размер загруженного архива не совпадает с GitHub API.")
        if digest.hexdigest() != release.sha256:
            raise RuntimeError("SHA-256 архива не совпадает с digest GitHub API.")
        return temporary_path
    except (OSError, URLError) as exc:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise RuntimeError("Не удалось скачать архив обновления с GitHub.") from exc
    except Exception:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise


class _UpdateCheckSignals(QObject):
    completed = Signal(object)
    failed = Signal(str)


class _UpdateDownloadSignals(QObject):
    completed = Signal(str)
    failed = Signal(str)


class UpdateCheckTask:
    """Запускает сетевую проверку в daemon-потоке и возвращает Qt-сигналы."""

    def __init__(self) -> None:
        self.signals = _UpdateCheckSignals()

    def start(self) -> None:
        def check() -> None:
            try:
                self.signals.completed.emit(check_latest_release())
            except Exception as exc:
                self.signals.failed.emit(str(exc))

        Thread(target=check, name="ArcTuneUpdateCheck", daemon=True).start()


class UpdateDownloadTask:
    """Скачивает и проверяет релизный архив в daemon-потоке."""

    def __init__(self, release: ReleaseInfo) -> None:
        self.release = release
        self.signals = _UpdateDownloadSignals()

    def start(self) -> None:
        def download() -> None:
            try:
                path = download_release_asset(self.release)
                self.signals.completed.emit(str(path))
            except Exception as exc:
                self.signals.failed.emit(str(exc))

        Thread(target=download, name="ArcTuneUpdateDownload", daemon=True).start()
