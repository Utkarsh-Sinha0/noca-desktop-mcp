"""Stage 2 Local Zero-Bloat OCR Engine:
- Windows: Built-in Windows.Media.Ocr (WinRT via a persistent PowerShell worker, 0 MB install)
- Linux / Cross-OS: tesseract --tsv if available on PATH
- Returns clickable bounding boxes compatible with Set-of-Mark box_id addressing
"""

from __future__ import annotations

import atexit
import base64
import csv
import io
import json
import os
import platform
import queue
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from typing import Any

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

_WINRT_WORKER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $t) { $m = $asTask.MakeGenericMethod($t); $task = $m.Invoke($null, @($op)); $task.Wait(); $task.Result }
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
$langCount = 0
try { $langCount = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages).Count } catch { $langCount = 0 }
if ($null -eq $engine) { [Console]::Out.WriteLine('READY 0'); [Console]::Out.Flush(); exit 2 }
[Console]::Out.WriteLine('READY ' + $langCount)
[Console]::Out.Flush()
while ($true) {
  $line = [Console]::In.ReadLine()
  if ($null -eq $line -or $line -eq 'EXIT') { break }
  try {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($line)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $out = @()
    foreach ($ln in $res.Lines) { foreach ($w in $ln.Words) { $r = $w.BoundingRect; $t = ($w.Text -replace '[\x00-\x1F]', ''); $out += @{text=$t; x=[int]$r.X; y=[int]$r.Y; w=[int]$r.Width; h=[int]$r.Height} } }
    $stream.Dispose()
    $json = ConvertTo-Json -InputObject $out -Compress
    [Console]::Out.WriteLine('OK ' + $json)
  } catch {
    [Console]::Out.WriteLine('ERR ' + $_.Exception.Message)
  }
  [Console]::Out.Flush()
}
"""


@dataclass
class OcrBox:
    box_id: int
    text: str
    confidence: float
    bounds: dict[str, int]


def detect_ocr_provider() -> str:
    if platform.system() == "Windows" and shutil.which("powershell"):
        return "windows_winrt"
    if shutil.which("tesseract"):
        return "tesseract"
    return "unavailable"


class _WinRtOcrWorker:
    """Persistent Windows.Media.Ocr worker so each OCR call avoids PowerShell/WinRT cold-start cost."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._queue: queue.Queue[str] = queue.Queue()
        self._lang_count = 0

    def _start(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        self._queue = queue.Queue()
        enc = base64.b64encode(_WINRT_WORKER_SCRIPT.encode("utf-16-le")).decode("ascii")
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="replace",
            )
        except Exception:
            self._proc = None
            return False
        self._proc = proc
        q = self._queue

        def _reader(p: subprocess.Popen[str], qq: queue.Queue[str]) -> None:
            try:
                if p.stdout is not None:
                    for line in p.stdout:
                        qq.put(line.rstrip("\r\n"))
            except Exception:
                pass
            finally:
                qq.put("__EOF__")

        threading.Thread(target=_reader, args=(proc, q), daemon=True).start()
        try:
            ready = q.get(timeout=15.0)
        except queue.Empty:
            self._kill()
            return False
        if not ready.startswith("READY"):
            self._kill()
            return False
        try:
            parts = ready.split()
            self._lang_count = int(parts[1]) if len(parts) > 1 else 0
        except Exception:
            self._lang_count = 0
        return self._lang_count > 0

    def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass

    def probe(self) -> tuple[bool, str]:
        with self._lock:
            if self._start():
                return (
                    True,
                    f"Windows.Media.Ocr available ({self._lang_count} recognizer language(s))",
                )
            return False, "Windows.Media.Ocr recognizer unavailable"

    def recognize(self, image_bytes: bytes, timeout_sec: float = 10.0) -> list[OcrBox]:
        with self._lock:
            for attempt in range(2):
                if not self._start():
                    return []
                img_path = ""
                try:
                    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                        tf.write(image_bytes)
                        img_path = tf.name
                    assert self._proc is not None and self._proc.stdin is not None
                    self._proc.stdin.write(img_path + "\n")
                    self._proc.stdin.flush()
                    line = self._queue.get(timeout=timeout_sec)
                    if line.startswith("OK "):
                        payload = line[3:].strip()
                        if not payload:
                            return []
                        data = json.loads(payload, strict=False)
                        items = data if isinstance(data, list) else [data]
                        boxes: list[OcrBox] = []
                        for i, item in enumerate(items, start=1000):
                            if not isinstance(item, dict):
                                continue
                            text = _CONTROL_CHARS_RE.sub("", str(item.get("text", "")))
                            if not text:
                                continue
                            boxes.append(
                                OcrBox(
                                    box_id=i,
                                    text=text,
                                    confidence=0.95,
                                    bounds={
                                        "x": int(item["x"]),
                                        "y": int(item["y"]),
                                        "w": int(item["w"]),
                                        "h": int(item["h"]),
                                    },
                                )
                            )
                        return boxes
                    # ERR / EOF / unexpected line: restart worker and retry once
                    self._kill()
                    if attempt == 1:
                        return []
                except Exception:
                    self._kill()
                    if attempt == 1:
                        return []
                finally:
                    if img_path:
                        try:
                            os.unlink(img_path)
                        except Exception:
                            pass
            return []


_WINRT_WORKER = _WinRtOcrWorker()
atexit.register(_WINRT_WORKER._kill)


def probe_windows_ocr() -> tuple[bool, str]:
    """Return (available, detail) for Windows.Media.Ocr WinRT recognizer availability."""
    if platform.system() != "Windows" or not shutil.which("powershell"):
        return False, "Windows PowerShell / WinRT OCR not available"
    return _WINRT_WORKER.probe()


def run_local_ocr(
    image_bytes: bytes, engine: str = "os_native", timeout_sec: int = 10
) -> tuple[list[OcrBox], str]:
    """Run local OS-native or Tesseract OCR on raw PNG/JPEG bytes, returning clickable boxes."""
    if not image_bytes or engine == "off":
        return [], "disabled"

    provider = detect_ocr_provider() if engine == "os_native" else engine
    if provider == "tesseract" and shutil.which("tesseract"):
        return _run_tesseract(image_bytes, timeout_sec), "tesseract"
    if provider == "windows_winrt" and platform.system() == "Windows":
        return _run_windows_ocr(image_bytes, timeout_sec), "windows_winrt"
    return [], "unavailable"


def _run_tesseract(image_bytes: bytes, timeout_sec: int) -> list[OcrBox]:
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        tf.write(image_bytes)
        img_path = tf.name
    try:
        proc = subprocess.run(
            ["tesseract", img_path, "stdout", "--psm", "11", "tsv"],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        if proc.returncode != 0:
            return []
        reader = csv.DictReader(io.StringIO(proc.stdout), delimiter="\t")
        boxes: list[OcrBox] = []
        idx = 1000  # OCR box IDs start at 1000 to avoid colliding with semantic box IDs
        for row in reader:
            txt = (row.get("text") or "").strip()
            if not txt:
                continue
            try:
                conf = float(row.get("conf", -1))
                if conf < 40.0:
                    continue
                boxes.append(
                    OcrBox(
                        box_id=idx,
                        text=txt,
                        confidence=round(conf / 100.0, 3),
                        bounds={
                            "x": int(row["left"]),
                            "y": int(row["top"]),
                            "w": int(row["width"]),
                            "h": int(row["height"]),
                        },
                    )
                )
                idx += 1
            except Exception:
                continue
        return boxes
    finally:
        try:
            os.unlink(img_path)
        except Exception:
            pass


def _run_windows_ocr(image_bytes: bytes, timeout_sec: int) -> list[OcrBox]:
    """Invoke built-in Windows 10/11 Windows.Media.Ocr via the persistent WinRT worker."""
    return _WINRT_WORKER.recognize(image_bytes, timeout_sec=timeout_sec)
