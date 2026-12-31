"""RapidOCR (PP-OCRv5 Latin) venv discovery, atomic installer, and warm on-demand worker."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Callable

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .config import APP_ID, runtime_dir
from .ocr_worker import DEFAULT_IDLE_TIMEOUT, DET_MODEL_NAME, REC_MODEL_NAME
from .theme import current_palette

SYSTEM_OCR_VENV = Path("/usr/local/lib/snippie/ocr-venv")
_OCR_PACKAGES = ("rapidocr", "onnxruntime")
_READY_MARKER = ".ready"


def user_ocr_venv() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_ID / "ocr-venv"


def _is_valid_ocr_venv(venv_dir: Path) -> bool:
    return (
        (venv_dir / "bin" / "python").is_file()
        and (venv_dir / _READY_MARKER).is_file()
        and (venv_dir / "models" / DET_MODEL_NAME).is_file()
        and (venv_dir / "models" / REC_MODEL_NAME).is_file()
    )


def find_ocr_venv() -> Path | None:
    """Resolve the RapidOCR venv: system-wide shared copy first, then user-local."""
    for candidate in (SYSTEM_OCR_VENV, user_ocr_venv()):
        if _is_valid_ocr_venv(candidate):
            return candidate
    return None


def is_ocr_installed() -> bool:
    return find_ocr_venv() is not None


def _worker_script_path() -> Path:
    return Path(__file__).resolve().with_name("ocr_worker.py")


def _find_usable_uv() -> str | None:
    uv = shutil.which("uv")
    if uv and os.access(uv, os.X_OK):
        return uv
    return None


def _chmod_world_readable(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        try:
            os.chmod(dirpath, 0o755)
        except OSError:
            pass
        for name in filenames:
            p = Path(dirpath) / name
            if p.is_symlink():
                continue
            try:
                mode = p.stat().st_mode
                if mode & 0o100:
                    os.chmod(p, 0o755)
                else:
                    os.chmod(p, 0o644)
            except OSError:
                pass


def _run_checked(cmd: list[str], env: dict[str, str] | None = None) -> None:
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    if proc.returncode != 0:
        tail = (proc.stdout or "").strip().splitlines()[-12:]
        detail = "\n".join(tail) or f"exit code {proc.returncode}"
        raise RuntimeError(f"Command failed ({' '.join(cmd[:4])}): {detail}")


def install_ocr_venv(
    target_dir: Path,
    progress_cb: Callable[[int, str], None] | None = None,
    system_wide: bool = False,
) -> Path:
    """Atomically create a RapidOCR (PP-OCRv5 Latin) venv with pre-fetched offline models.

    Handles Python 3.14 on Kubuntu 26.04 (which ships without ensurepip/python3-venv) by
    using ``uv`` when available or ``python3 -m venv --without-pip`` + ``pip3 --python``.
    Installs into a sibling ``.tmp`` directory and atomically renames into ``target_dir``.
    """

    def emit(pct: int, msg: str) -> None:
        if progress_cb is not None:
            progress_cb(pct, msg)

    target_dir = target_dir.expanduser().resolve()
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = target_dir.parent / f".{target_dir.name}.tmp"
    old_dir = target_dir.parent / f".{target_dir.name}.old"

    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    if old_dir.exists():
        shutil.rmtree(old_dir, ignore_errors=True)

    python_bin = shutil.which("python3") or sys.executable
    venv_python = tmp_dir / "bin" / "python"
    models_dir = tmp_dir / "models"
    worker_script = _worker_script_path()

    try:
        uv_bin = _find_usable_uv()
        if uv_bin:
            emit(10, "Creating Python environment with uv…")
            _run_checked([uv_bin, "venv", "--python", python_bin, str(tmp_dir)])
            emit(30, "Installing RapidOCR & ONNX Runtime (CPU)…")
            _run_checked([uv_bin, "pip", "install", "--python", str(venv_python), *_OCR_PACKAGES])
        else:
            pip_bin = shutil.which("pip3") or shutil.which("pip")
            if not pip_bin:
                raise RuntimeError("Neither 'uv' nor 'pip3' was found on PATH to install RapidOCR.")
            emit(10, "Creating Python environment…")
            _run_checked([python_bin, "-m", "venv", "--without-pip", str(tmp_dir)])
            emit(30, "Installing RapidOCR & ONNX Runtime (CPU)…")
            _run_checked(
                [
                    pip_bin,
                    "--python",
                    str(venv_python),
                    "install",
                    "--no-cache-dir",
                    "--disable-pip-version-check",
                    *_OCR_PACKAGES,
                ]
            )

        # Guard: ensure headless OpenCV only (never GUI opencv-python)
        emit(65, "Verifying headless OpenCV & downloading PP-OCRv5 Latin models…")
        check_proc = subprocess.run(
            [
                str(venv_python),
                "-c",
                "import importlib.metadata as m; "
                "assert any(d.metadata['Name'] == 'opencv-python-headless' for d in m.distributions()), 'missing headless opencv'; "
                "assert not any(d.metadata['Name'] == 'opencv-python' for d in m.distributions()), 'GUI opencv-python installed'",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        if check_proc.returncode != 0:
            raise RuntimeError(f"OpenCV package check failed: {(check_proc.stdout or '').strip()}")

        emit(72, "Downloading & verifying PP-OCRv5 Latin ONNX models…")
        _run_checked([str(venv_python), str(worker_script), "--prefetch", str(models_dir)])

        marker = {
            "engine": "rapidocr",
            "version": "PP-OCRv5-latin",
            "det": DET_MODEL_NAME,
            "rec": REC_MODEL_NAME,
        }
        (tmp_dir / _READY_MARKER).write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")

        if system_wide or os.geteuid() == 0:
            emit(92, "Setting shared read/execute permissions…")
            _chmod_world_readable(tmp_dir)

        emit(96, "Finalizing installation…")
        if target_dir.exists():
            os.rename(target_dir, old_dir)
        try:
            os.rename(tmp_dir, target_dir)
        except Exception:
            if old_dir.exists() and not target_dir.exists():
                os.rename(old_dir, target_dir)
            raise
        if old_dir.exists():
            shutil.rmtree(old_dir, ignore_errors=True)

        emit(100, "RapidOCR (PP-OCRv5 Latin) is ready.")
        return target_dir
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


class OcrManager(QObject):
    """Manages an on-demand warm RapidOCR worker subprocess (0 MB idle RAM)."""

    finished = pyqtSignal(int, str, str)  # (request_id, text, error)

    def __init__(self, idle_timeout: float = DEFAULT_IDLE_TIMEOUT, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._idle_timeout = float(idle_timeout)
        self._proc: QProcess | None = None
        self._stdout_buf = bytearray()
        self._next_id = 1
        self._pending: dict[int, Path] = {}

    def is_worker_running(self) -> bool:
        return self._proc is not None and self._proc.state() != QProcess.ProcessState.NotRunning

    def worker_pid(self) -> int:
        if self.is_worker_running() and self._proc is not None:
            return int(self._proc.processId())
        return 0

    def _ensure_worker(self) -> tuple[bool, str]:
        if self.is_worker_running():
            return True, ""
        venv = find_ocr_venv()
        if venv is None:
            return False, "RapidOCR environment is not installed."

        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        proc.readyReadStandardOutput.connect(self._on_stdout)
        proc.finished.connect(self._on_worker_finished)
        proc.errorOccurred.connect(self._on_worker_error)
        self._proc = proc
        self._stdout_buf.clear()

        py = str(venv / "bin" / "python")
        args = [
            "-u",
            str(_worker_script_path()),
            "--serve",
            str(venv / "models"),
            "--idle-timeout",
            f"{self._idle_timeout:.2f}",
        ]
        proc.start(py, args)
        if not proc.waitForStarted(4000):
            err = proc.errorString() or "Failed to start OCR worker"
            proc.deleteLater()
            self._proc = None
            return False, err
        return True, ""

    def recognize_image(self, image: QImage) -> int:
        req_id = self._next_id
        self._next_id += 1

        if image.isNull():
            QTimer.singleShot(0, lambda rid=req_id: self.finished.emit(rid, "", "Empty image"))
            return req_id

        ok, err = self._ensure_worker()
        if not ok or self._proc is None:
            QTimer.singleShot(0, lambda rid=req_id, e=err: self.finished.emit(rid, "", e))
            return req_id

        tmp_path = runtime_dir() / f"ocr_req_{os.getpid()}_{req_id}.png"
        if not image.save(str(tmp_path), "PNG"):
            QTimer.singleShot(0, lambda rid=req_id: self.finished.emit(rid, "", "Failed to encode crop"))
            return req_id

        self._pending[req_id] = tmp_path
        payload = (json.dumps({"id": req_id, "image": str(tmp_path)}) + "\n").encode("utf-8")
        self._proc.write(payload)
        return req_id

    def _cleanup_tmp(self, req_id: int) -> None:
        tmp = self._pending.pop(req_id, None)
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _on_stdout(self) -> None:
        if self._proc is None:
            return
        self._stdout_buf.extend(bytes(self._proc.readAllStandardOutput()))
        while True:
            nl = self._stdout_buf.find(b"\n")
            if nl < 0:
                break
            line_bytes = bytes(self._stdout_buf[:nl])
            del self._stdout_buf[: nl + 1]
            line = line_bytes.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except Exception:
                continue
            req_id = int(data.get("id", 0))
            self._cleanup_tmp(req_id)
            if data.get("ok"):
                self.finished.emit(req_id, str(data.get("text", "")), "")
            else:
                self.finished.emit(req_id, "", str(data.get("error", "OCR failed")))

    def _fail_all_pending(self, reason: str) -> None:
        pending_ids = list(self._pending.keys())
        for rid in pending_ids:
            self._cleanup_tmp(rid)
            self.finished.emit(rid, "", reason)

    def _on_worker_finished(self, exit_code: int, _exit_status) -> None:
        stderr = ""
        if self._proc is not None:
            stderr = bytes(self._proc.readAllStandardError()).decode("utf-8", errors="replace").strip()
            self._proc.deleteLater()
            self._proc = None
        if self._pending:
            msg = stderr.splitlines()[-1] if stderr else f"OCR worker exited unexpectedly (code {exit_code})"
            self._fail_all_pending(msg)

    def _on_worker_error(self, _err) -> None:
        if self._proc is None or not self._pending:
            return
        if self._proc.state() == QProcess.ProcessState.NotRunning:
            self._fail_all_pending(self._proc.errorString() or "OCR worker error")

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.readyReadStandardOutput.disconnect()
                proc.finished.disconnect()
                proc.errorOccurred.disconnect()
            except (TypeError, RuntimeError):
                pass
            if proc.state() != QProcess.ProcessState.NotRunning:
                try:
                    proc.write(b'{"id":0,"cmd":"quit"}\n')
                    proc.closeWriteChannel()
                except Exception:
                    pass
                if not proc.waitForFinished(800):
                    proc.terminate()
                    if not proc.waitForFinished(800):
                        proc.kill()
                        proc.waitForFinished(400)
            proc.deleteLater()
        for rid in list(self._pending.keys()):
            self._cleanup_tmp(rid)


class OcrInstallDialog(QDialog):
    """Minimal native Fluent dialog to install RapidOCR (PP-OCRv5 Latin) on demand."""

    installed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pal = current_palette()
        self._proc: QProcess | None = None
        self._stdout_buf = bytearray()
        self._installing = False

        self.setWindowTitle("Install Text Extractor (RapidOCR)")
        self.setModal(True)
        self.setFixedWidth(440)
        self.setStyleSheet(
            f"""
            QDialog {{
                background-color: {self._pal.window_bg};
                color: {self._pal.text};
            }}
            QLabel#TitleLbl {{
                color: {self._pal.text};
                font-size: 15px;
                font-weight: 600;
            }}
            QLabel#BodyLbl {{
                color: {self._pal.text_muted};
                font-size: 13px;
            }}
            QLabel#StatusLbl {{
                color: {self._pal.text};
                font-size: 12.5px;
            }}
            QProgressBar {{
                background-color: {self._pal.surface_bg};
                border: 1px solid {self._pal.border};
                border-radius: 5px;
                height: 10px;
                text-align: center;
            }}
            QProgressBar::chunk {{
                background-color: {self._pal.accent};
                border-radius: 4px;
            }}
            QPushButton#CancelBtn {{
                background-color: transparent;
                color: {self._pal.text};
                border: 1px solid {self._pal.border_strong};
                border-radius: 6px;
                padding: 6px 16px;
                font-size: 13px;
            }}
            QPushButton#CancelBtn:hover {{ background-color: {self._pal.hover_bg}; }}
            QPushButton#InstallBtn {{
                background-color: {self._pal.accent};
                color: {self._pal.accent_text};
                border: none;
                border-radius: 6px;
                padding: 6px 18px;
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton#InstallBtn:hover {{ background-color: {self._pal.accent_hover}; }}
            QPushButton#InstallBtn:disabled {{ opacity: 0.55; }}
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)

        title = QLabel("Install RapidOCR for Text Extractor?", self)
        title.setObjectName("TitleLbl")
        root.addWidget(title)

        target_display = str(user_ocr_venv()).replace(str(Path.home()), "~")
        self._body = QLabel(
            f"Text Extractor runs offline using RapidOCR (PP-OCRv5 Latin) with zero idle RAM.\n\n"
            f"One-time install into {target_display} (~150 MB, includes ONNX models).",
            self,
        )
        self._body.setObjectName("BodyLbl")
        self._body.setWordWrap(True)
        root.addWidget(self._body)

        self._status = QLabel("", self)
        self._status.setObjectName("StatusLbl")
        self._status.setWordWrap(True)
        self._status.setVisible(False)
        root.addWidget(self._status)

        self._progress = QProgressBar(self)
        self._progress.setRange(0, 100)
        self._progress.setTextVisible(False)
        self._progress.setVisible(False)
        root.addWidget(self._progress)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self._cancel_btn = QPushButton("Cancel", self)
        self._cancel_btn.setObjectName("CancelBtn")
        self._cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cancel_btn.clicked.connect(self._on_cancel)
        btn_row.addWidget(self._cancel_btn)

        self._install_btn = QPushButton("Install", self)
        self._install_btn.setObjectName("InstallBtn")
        self._install_btn.setDefault(True)
        self._install_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._install_btn.clicked.connect(self._start_install)
        btn_row.addWidget(self._install_btn)
        root.addLayout(btn_row)

    def _start_install(self) -> None:
        if self._installing:
            return
        self._installing = True
        self._install_btn.setEnabled(False)
        self._status.setText("Starting installation…")
        self._status.setVisible(True)
        self._progress.setRange(0, 0)  # indeterminate until first step message
        self._progress.setVisible(True)
        self.adjustSize()

        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        src_root = str(Path(__file__).resolve().parents[1])
        cur_pypath = env.value("PYTHONPATH", "")
        env.insert("PYTHONPATH", f"{src_root}:{cur_pypath}" if cur_pypath else src_root)
        proc.setProcessEnvironment(env)
        proc.readyReadStandardOutput.connect(self._on_install_output)
        proc.finished.connect(self._on_install_finished)
        self._proc = proc
        self._stdout_buf.clear()
        proc.start(sys.executable, ["-u", "-m", "snippie.ocr", "--install-user", "--json-progress"])

    def _on_install_output(self) -> None:
        if self._proc is None:
            return
        self._stdout_buf.extend(bytes(self._proc.readAllStandardOutput()))
        while True:
            nl = self._stdout_buf.find(b"\n")
            if nl < 0:
                break
            line = bytes(self._stdout_buf[:nl]).decode("utf-8", errors="replace").strip()
            del self._stdout_buf[: nl + 1]
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                self._status.setText(line[:140])
                continue
            if "pct" in msg:
                self._progress.setRange(0, 100)
                self._progress.setValue(int(msg["pct"]))
            if "msg" in msg:
                self._status.setText(str(msg["msg"]))

    def _on_install_finished(self, exit_code: int, _exit_status) -> None:
        self._installing = False
        if self._proc is not None:
            self._proc.deleteLater()
            self._proc = None
        if exit_code == 0 and is_ocr_installed():
            self._progress.setRange(0, 100)
            self._progress.setValue(100)
            self._status.setText("RapidOCR installed! Text Extractor is ready.")
            self.installed.emit()
            QTimer.singleShot(500, self.accept)
        else:
            self._progress.setRange(0, 100)
            self._progress.setValue(0)
            if not self._status.text().lower().startswith("error"):
                self._status.setText(f"Installation failed (exit code {exit_code}).")
            self._install_btn.setText("Retry")
            self._install_btn.setEnabled(True)

    def _on_cancel(self) -> None:
        if self._proc is not None and self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.terminate()
            if not self._proc.waitForFinished(1200):
                self._proc.kill()
                self._proc.waitForFinished(400)
        self.reject()

    def closeEvent(self, event) -> None:
        if self._proc is not None and self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.terminate()
            self._proc.waitForFinished(1000)
        super().closeEvent(event)


def _cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m snippie.ocr")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--install-system", action="store_true", help="Install shared RapidOCR venv into /usr/local/lib/snippie/ocr-venv.")
    group.add_argument("--install-user", action="store_true", help="Install user-local RapidOCR venv into ~/.local/share/snippie/ocr-venv.")
    group.add_argument("--status", action="store_true", help="Print resolved RapidOCR venv path and exit 0 if ready.")
    parser.add_argument("--json-progress", action="store_true", help="Emit progress updates as JSON lines.")
    args = parser.parse_args(argv)

    if args.status:
        venv = find_ocr_venv()
        if venv is not None:
            print(str(venv))
            return 0
        print("NOT_INSTALLED")
        return 1

    target = SYSTEM_OCR_VENV if args.install_system else user_ocr_venv()

    def progress(pct: int, msg: str) -> None:
        if args.json_progress:
            print(json.dumps({"pct": pct, "msg": msg}), flush=True)
        else:
            print(f"[{pct:3d}%] {msg}", flush=True)

    try:
        install_ocr_venv(target, progress_cb=progress, system_wide=args.install_system)
        return 0
    except Exception as exc:
        if args.json_progress:
            print(json.dumps({"pct": 0, "msg": f"Error: {exc}"}), flush=True)
        else:
            print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main())
