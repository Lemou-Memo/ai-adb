"""Single-threaded, constant-rate MP4 recorder for one virtual display."""

import math
import os
from pathlib import Path
import subprocess
import tempfile
from time import monotonic


class Record:
    """Feed JPEGs when due. Missing time slots repeat the last known image."""

    def __init__(self, path: Path, fps: int, seconds: int):
        if type(fps) is not int or not 1 <= fps <= 15:
            raise ValueError("fps must be an integer from 1 to 15")
        if type(seconds) is not int or seconds < 1:
            raise ValueError("seconds must be a positive integer")
        self.path = Path(path).absolute()
        if self.path.suffix.lower() != ".mp4":
            raise ValueError("Recording requires an .mp4 output path")
        if os.path.lexists(self.path):
            raise FileExistsError(str(self.path))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fps, self.seconds = fps, seconds
        self.frames = self.samples = 0
        self._last = None
        self._result = None
        self._closed = False
        self._err = tempfile.TemporaryFile()
        self._tmp = self._proc = None
        try:
            # Keep partially encoded MP4s private until ffmpeg writes the index.
            with tempfile.NamedTemporaryFile(
                dir=self.path.parent, prefix=".ai-adb-", suffix=".mp4", delete=False
            ) as temp:
                self._tmp = Path(temp.name)
            self._proc = subprocess.Popen(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-xerror", "-y",
                 "-f", "image2pipe", "-framerate", str(fps), "-vcodec", "mjpeg",
                 "-i", "pipe:0", "-an", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                 "-c:v", "libx264", "-preset", "veryfast", "-threads", "2",
                 "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(self._tmp)],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self._err,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._start = monotonic()
        except BaseException:
            self.abort()
            raise

    def due(self) -> bool:
        elapsed = monotonic() - self._start
        return not self._closed and self.frames / self.fps <= elapsed < self.seconds

    def expired(self) -> bool:
        return self._closed or monotonic() - self._start >= self.seconds

    def _error(self):
        self._err.seek(0)
        message = self._err.read(2048).decode("utf-8", errors="replace").strip()
        return RuntimeError(f"ffmpeg failed (exit {self._proc.poll()}): {message}")

    def _write_until(self, count: int):
        while self.frames < count:
            self._proc.stdin.write(self._last)
            self.frames += 1

    def feed(self, jpeg: bytes) -> None:
        if self._closed:
            raise RuntimeError("Recording is closed")
        try:
            if not jpeg or not jpeg.startswith(b"\xff\xd8"):
                raise ValueError("Expected a JPEG frame")
            # Account for capture latency without shifting subsequent deadlines.
            slot = min(self.seconds * self.fps - 1, int((monotonic() - self._start) * self.fps))
            if self._last is None:
                self._last = jpeg
            self._write_until(slot)
            self._last = jpeg
            self._write_until(slot + 1)
            self.samples += 1
        except BaseException as exc:
            error = self._error() if isinstance(exc, BrokenPipeError) else exc
            self.abort()
            raise error

    def finish(self) -> dict:
        if self._result is not None:
            return dict(self._result)
        if self._closed:
            raise RuntimeError("Recording was aborted")
        try:
            if self._last is None:
                raise RuntimeError("No JPEG frames were captured")
            elapsed = min(self.seconds, monotonic() - self._start)
            self._write_until(math.ceil(elapsed * self.fps))
            self._proc.stdin.close()
            if self._proc.wait(timeout=30) or not self._tmp.stat().st_size:
                raise self._error()
            # Publish atomically without overwriting even a concurrently created file.
            if os.name == "nt":
                self._tmp.rename(self.path)
            else:
                os.link(self._tmp, self.path)
            self._result = dict(path=str(self.path), fps=self.fps, frames=self.frames,
                                seconds=self.frames / self.fps, samples=self.samples,
                                bytes=self.path.stat().st_size)
            return dict(self._result)
        except BrokenPipeError as exc:
            raise self._error() from exc
        finally:
            self.abort()

    def abort(self) -> None:
        """Drop unpublished output, e.g. when the display disconnects."""
        if self._closed:
            return
        self._closed = True
        try:
            if self._proc is not None:
                if self._proc.poll() is None:
                    self._proc.kill()
                self._proc.wait()
                try:
                    self._proc.stdin.close()
                except BrokenPipeError:
                    pass
        finally:
            self._err.close()
            if self._tmp is not None:
                self._tmp.unlink(missing_ok=True)
            self._last = None
