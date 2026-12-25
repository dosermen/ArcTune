"""Точка входа отдельного Windows-процесса установки GUI-обновления."""

from __future__ import annotations

import ctypes
import sys
import tempfile
import traceback
from pathlib import Path

from arctuner.gui.updater import run_update_helper


def main() -> int:
    """Запускает update helper и сообщает о неудаче системным диалогом."""
    archive_path = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    try:
        return run_update_helper(sys.argv[1:])
    except Exception as exc:
        log_dir = Path.home() / "AppData" / "Local" / "ArcTune"
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "updater.log").write_text(
                f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}",
                encoding="utf-8",
            )
        except OSError:
            pass
        ctypes.windll.user32.MessageBoxW(
            None,
            f"Не удалось установить обновление ArcTune.\n{exc}\n\n"
            f"Подробности: {log_dir / 'updater.log'}",
            "ArcTune Update",
            0x10,
        )
        return 1
    finally:
        if (
            archive_path is not None
            and archive_path.name.startswith("arctune-update-")
            and archive_path.suffix == ".zip"
            and archive_path.parent.resolve() == Path(tempfile.gettempdir()).resolve()
        ):
            archive_path.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
