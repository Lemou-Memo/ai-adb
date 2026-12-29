"""Run from ai-adb with python -B -m unittest discover -s tests -p test_media_writer.py."""

from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from media_writer import Record


class RecordTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "录 屏.mp4"

    def test_invalid_arguments(self):
        for fps, duration in ((0, 1), (16, 1), (1, 0), (1, 0.5)):
            with self.assertRaises(ValueError):
                Record(self.out, fps, duration)
        self.out.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            Record(self.out, 8, 1)
        self.assertEqual(self.out.read_bytes(), b"keep")

    def test_encoder_missing(self):
        with patch("media_writer.subprocess.Popen", side_effect=FileNotFoundError("ffmpeg")):
            with self.assertRaises(FileNotFoundError):
                Record(self.out, 8, 1)
        self.assertEqual(list(self.out.parent.iterdir()), [])

    def test_schedule(self):
        with patch("media_writer.subprocess.Popen") as popen, patch("media_writer.monotonic") as clock:
            clock.return_value = 0.0
            rec = Record(self.out, 4, 1)
            self.addCleanup(rec.abort)
            self.assertTrue(rec.due())
            rec.feed(b"\xff\xd8one")
            self.assertFalse(rec.due())
            clock.return_value = 0.25
            self.assertTrue(rec.due())
            clock.return_value = 0.81
            rec.feed(b"\xff\xd8two")
            sends = popen.return_value.stdin.write.call_args_list
            self.assertEqual([x.args[0] for x in sends], [b"\xff\xd8one"] * 3 + [b"\xff\xd8two"])
            self.assertFalse(rec.expired())
            clock.return_value = 1.0
            self.assertTrue(rec.expired())
            self.assertFalse(rec.due())

    def recorder(self, fps=4, seconds=1):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe are required for the integration tests")
        rec = Record(self.out, fps, seconds)
        self.addCleanup(rec.abort)
        return rec

    def jpeg(self, color):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("optional Pillow dependency for the encoding integration test")
        buf = BytesIO()
        Image.new("RGB", (159, 99), color).save(buf, "JPEG")
        return buf.getvalue()

    def test_no_frame_and_encoding_errors(self):
        with self.assertRaisesRegex(RuntimeError, "No JPEG"):
            self.recorder().finish()
        with self.assertRaisesRegex(ValueError, "JPEG"):
            self.recorder().feed(b"")
        rec = self.recorder()
        with self.assertRaisesRegex(RuntimeError, "ffmpeg"):
            rec.feed(b"\xff\xd8broken")
            rec.finish()
        self.assertEqual(list(self.out.parent.iterdir()), [])

    def test_concurrent_file_not_overwritten(self):
        rec = self.recorder()
        rec.feed(self.jpeg("blue"))
        self.out.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            rec.finish()
        self.assertEqual(self.out.read_bytes(), b"keep")
        self.assertEqual(list(self.out.parent.iterdir()), [self.out])

    def test_real_clock_and_decode(self):
        blue = self.jpeg("blue")
        rec = self.recorder(fps=5)
        rec.feed(blue)
        while not rec.expired():
            time.sleep(0.02)
        result = rec.finish()
        self.assertEqual(result, rec.finish())
        self.assertEqual(result["frames"], 5)
        self.assertEqual(result["samples"], 1)
        streams = json.loads(subprocess.check_output(
            ["ffprobe", "-v", "error", "-of", "json", "-show_streams", self.out]
        ))["streams"]
        self.assertEqual(len(streams), 1)
        video = streams[0]
        self.assertEqual(video["codec_name"], "h264")
        self.assertEqual(float(video["duration"]), 1.0)
        self.assertEqual((video["width"], video["height"]), (160, 100))
        pixels = subprocess.check_output(["ffmpeg", "-v", "error", "-i", self.out,
                                          "-vf", "scale=1:1", "-pix_fmt", "rgb24",
                                          "-f", "rawvideo", "pipe:1"])
        self.assertEqual(len(pixels), 5 * 3)
        self.assertTrue(all(x > 200 for x in pixels[2::3]))

    def test_early_finish(self):
        with patch("media_writer.monotonic") as clock:
            clock.return_value = 0.0
            rec = self.recorder(fps=10, seconds=5)
            rec.feed(self.jpeg("blue"))
            clock.return_value = 0.75
            self.assertEqual(rec.finish()["seconds"], 0.8)


if __name__ == "__main__":
    unittest.main()
