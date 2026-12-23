import ctypes
import hashlib
import io
import os
import tempfile
import unittest
from unittest.mock import patch, Mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["PYNPUT_BACKEND"] = "dummy"
import mss
import updates
from PIL import Image
from PySide6.QtWidgets import QApplication

with patch("platform.system", return_value="Windows"):
    import overlex as app

qt = QApplication.instance() or QApplication([])


class Tests(unittest.TestCase):
    def test_drag(self):
        selector = app.RegionSelector()
        selector._origin = (0, 0)
        selector._frame = Image.new("RGB", (800, 600), "red")
        selector.begin(10, 30)
        qt.processEvents()
        with patch("threading.Thread") as worker:
            selector.finish(app._gen, 110, 70)
            image = worker.call_args.kwargs["args"][-1]
            self.assertEqual(image.size, (100, 40))
            self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))
            self.assertIsNone(selector._frame)

    def test_input(self):
        data = Mock()
        data.pt.x = data.pt.y = 20
        old = app._gen
        with patch.object(app, "_ms_listener", Mock()) as listener, \
                patch.object(app, "_tray_ref", Mock()), \
                patch.object(ctypes, "windll", create=True) as win:
            win.user32.GetAsyncKeyState.return_value = 0x8000
            app._win_event_filter(app.WM_MBUTTONDOWN, data)
            self.assertTrue(app._armed)
            self.assertNotEqual(old, app._gen)
            win.user32.GetAsyncKeyState.return_value = 0
            for msg in (0x020A, 0x020E, app.WM_MBUTTONUP):
                app._win_event_filter(msg, data)
            self.assertEqual(listener.suppress_event.call_count, 4)
            self.assertFalse(app._armed)
            self.assertTrue(app._win_event_filter(0x020A, data))
        for widget in (app.Overlay(), app.BlockOverlay()):
            widget.present(old, 0, 0, "stale")
            self.assertFalse(widget.isVisible())

    def test_release(self):
        url = f"https://github.com/{updates.REPO}/releases/download/v1.2.10/{updates.NAME}"
        asset = dict(name=updates.NAME, browser_download_url=url, size=3,
                     digest="sha256:" + hashlib.sha256(b"abc").hexdigest())
        entry = dict(tag_name="v1.2.10", draft=False, prerelease=False, assets=[asset])
        offer = updates.select([dict(entry, tag_name="latest"), entry], "v1.2.9")
        self.assertIsNone(updates.select([entry], "v1.2.10"))
        self.assertIsNone(updates.select([dict(entry, prerelease=True)], "v1.2.9"))
        with tempfile.TemporaryDirectory() as folder, patch("tempfile.tempdir", folder):
            with patch("updates.urlopen", return_value=io.BytesIO(b"abc")):
                self.assertEqual(updates.download(offer).read_bytes(), b"abc")
            with patch("updates.urlopen", return_value=io.BytesIO(b"xyz")):
                with self.assertRaises(ValueError):
                    updates.download(offer)
