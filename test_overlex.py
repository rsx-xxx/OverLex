import ctypes
import hashlib
import io
import os
import tempfile
import unittest
from concurrent.futures import Future
from unittest.mock import patch, Mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["PYNPUT_BACKEND"] = "dummy"
import mss
import typography
import updates
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtWidgets import QApplication

with patch("platform.system", return_value="Windows"):
    import overlex as app

qt = QApplication.instance() or QApplication([])


class Tests(unittest.TestCase):
    def test_drag(self):
        selector = app.RegionSelector()
        selector._frame_gen = app._gen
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
            pending = app._gen
            self.assertFalse(app._win_event_filter(0x020A, data))
            self.assertEqual(listener.suppress_event.call_count, 5)
            self.assertEqual(app._gen, pending)
            with patch.object(app, "_wheel_until", 0):
                self.assertTrue(app._win_event_filter(0x020A, data))
            self.assertNotEqual(app._gen, pending)
        for widget in (app.Overlay(), app.BlockOverlay()):
            widget.present(old, 0, 0, "stale")
            self.assertFalse(widget.isVisible())

    def test_target(self):
        rows = [([[0, 0], [40, 20]], "previous", 1),
                ([[0, 22], [40, 42]], "current", 1)]
        self.assertEqual(app._hit_word(rows, 12, 23), "current")
        self.assertIsNone(app._hit_word(rows, 80, 90))

    def test_freeze_on_press(self):
        selector = app.RegionSelector()
        with patch.object(ctypes, "windll", create=True), patch.object(mss, "MSS") as grab:
            screen = grab.return_value.__enter__.return_value
            screen.monitors = [{}, dict(left=0, top=0, width=800, height=600)]
            screen.grab.return_value = Mock(size=(800, 600), bgra=bytes(800*600*4))
            selector.freeze(app._gen, 100, 100)
            self.assertFalse(selector.isVisible())
            self.assertTrue(selector._watchdog.isSingleShot())
            self.assertTrue(selector.windowFlags() & app.Qt.WindowTransparentForInput)
            with patch("threading.Thread"):
                selector.word(app._gen, 100, 100)
            self.assertFalse(selector.isVisible())
            self.assertIsNone(selector._frame)
            screen.grab.assert_called_once()

    def test_suppressed_drag(self):
        selector = app.RegionSelector()
        selector._origin = (0, 0)
        selector._frame_gen = app._gen
        selector._frame = Image.new("RGB", (800, 600), "red")
        with patch.object(ctypes, "windll", create=True) as win, \
                patch.object(app, "_armed", True), patch.object(app, "_middle_owned", True):
            win.user32.GetAsyncKeyState.return_value = 0
            selector.begin(10, 30)
            selector.move_to(100, 80)
            from PySide6.QtTest import QTest
            QTest.qWait(250)
            self.assertTrue(selector.isVisible())
            self.assertTrue(selector.windowFlags() & app.Qt.WindowDoesNotAcceptFocus)
            win.user32.GetAsyncKeyState.assert_not_called()
            selector._expire()
            self.assertFalse(selector.isVisible())
            self.assertFalse(app._armed)
            self.assertFalse(app._middle_owned)

    def test_drag_reaches_ocr(self):
        from PySide6.QtTest import QTest
        selector = app.RegionSelector()
        signals = app._Bus()
        signals.freeze.connect(selector.freeze)
        signals.sel_start.connect(selector.begin)
        signals.sel_move.connect(selector.move_to)
        signals.sel_end.connect(selector.finish)
        data = Mock()
        data.pt.x = data.pt.y = 20
        import threading
        done = threading.Event()
        with patch.object(app, "bus", signals), patch.object(app, "_tray_ref", Mock()), \
                patch.object(app, "_ms_listener", Mock()), patch.object(mss, "MSS") as grab, \
                patch.object(ctypes, "windll", create=True) as win, \
                patch.object(app, "_ocr", create=True, side_effect=lambda img: done.set() or [([[0, 0], [10, 10]], "", 1)]) as ocr:
            screen = grab.return_value.__enter__.return_value
            screen.monitors = [{}, dict(left=0, top=0, width=800, height=600)]
            screen.grab.return_value = Mock(size=(800, 600), bgra=bytes(800*600*4))
            win.user32.GetAsyncKeyState.side_effect = lambda key: 0x8000 if key == 0x11 else 0
            app._win_event_filter(app.WM_MBUTTONDOWN, data)
            for x, y in [(60, 45), (180, 90)]:
                data.pt.x, data.pt.y = x, y
                app._win_event_filter(0x0200, data)
                QTest.qWait(150)
                self.assertTrue(selector.isVisible())
                self.assertEqual(selector.capture_rect(), (20, 20, x-20, y-20))
            app._win_event_filter(app.WM_MBUTTONUP, data)
            self.assertFalse(selector.isVisible())
            self.assertTrue(done.wait(3))
            self.assertEqual(ocr.call_args.args[0].size, (160*app.OCR_SCALE, 70*app.OCR_SCALE))

    def test_notification(self):
        tray = Mock()
        tray.icon.return_value = app._make_icon()
        self.assertFalse(tray.icon().isNull())
        app.Tray.notify(tray, "OverLex", "Ready", 4000)
        tray.showMessage.assert_called_once_with("OverLex", "Ready", tray.icon(), 4000)

    def test_adaptive_colors(self):
        for bg, fg in [((244, 232, 197), (0, 0, 0)), ((22, 30, 44), (255, 255, 255))]:
            frame = Image.new("RGB", (120, 40), bg)
            frame.paste(fg, (10, 12, 80, 17))
            colors = app._sample_colors(frame)
            self.assertEqual(colors[:2], (bg, fg))
            with patch.object(app, "_exclude_from_capture"):
                for popup in (app.Overlay(), app.BlockOverlay()):
                    popup.present(app._gen, 100, 100, "Перевод", colors)
                    qt.processEvents()
                    self.assertEqual(popup._colors[0].getRgb()[:3], bg)
                    popup.hide()

    def test_legacy_windows_console(self):
        for console in (None, io.TextIOWrapper(io.BytesIO(), encoding="cp1252")):
            with patch("sys.stdout", console), patch.object(app, "_LOG", io.StringIO()) as log:
                app._log("Перевод")
                self.assertEqual(log.getvalue(), "Перевод\n")

    def test_repeated_lines(self):
        signals = app._Bus()
        presenter = app.ResultPresenter(signals)
        frame = Image.new("RGB", (320, 90), "white")
        from PIL import ImageDraw, ImageFont
        import sys
        live = sys.platform == "win32"
        if live:
            # The offscreen Qt platform on Windows lacks native font discovery.
            from PySide6.QtGui import QFontDatabase
            font_path = os.path.join(os.environ["WINDIR"], "Fonts", "segoeui.ttf")
            self.assertGreaterEqual(QFontDatabase.addApplicationFont(font_path), 0)
            draw = ImageDraw.Draw(frame)
            font = ImageFont.truetype("arial.ttf", 30)
            for y, line in enumerate(("London", "Berlin")):
                draw.text((12, 45*y+2), line, font=font, fill="black")
        else:
            frame.paste("black", (0, 45, 320, 90))

        def recognize(image):
            if live:
                return real_ocr(image)
            return [([[0, 0], [100, 40]], "London" if image.getpixel((0, 0))[0] else "Berlin", 1)]

        real_ocr = getattr(app, "_ocr", None)
        translations = {"London": "Лондон", "Berlin": "Берлин"}
        snapshots = []
        with patch.object(app, "bus", signals), patch.object(app, "_last_result_text", None), \
                patch.object(app, "_cache", app.OrderedDict()), \
                patch.object(app, "_ocr", recognize, create=True), \
                patch.object(app, "_exclude_from_capture"), \
                patch.object(app, "_tr_google", side_effect=translations.get) as google:
            for y, expected in [(0, "Лондон"), (45, "Берлин"), (0, "Лондон")]:
                gen = app._next_gen()
                previous = presenter.popup
                signals.hide_now.emit()
                if previous is not None:
                    self.assertFalse(previous.isVisible())
                selector = app.RegionSelector()
                selector._origin = (0, 0)
                selector._frame = frame
                crop = selector.crop(0, y, 320, 45)
                app._run_region(0, y, 320, 45, gen, crop)
                qt.processEvents()
                self.assertIsNotNone(presenter.popup)
                self.assertIsNot(presenter.popup, previous)
                self.assertEqual(presenter.popup._text, expected)
                snapshots.append(presenter.popup.grab().toImage())
            self.assertNotEqual(snapshots[0], snapshots[1])
            self.assertEqual(snapshots[0], snapshots[2])
            self.assertEqual(google.call_count, 2)
            presenter.clear()

    def test_queued_old_result(self):
        import threading
        signals = app._Bus()
        presenter = app.ResultPresenter(signals)
        old = app._next_gen()
        worker = threading.Thread(target=signals.show_block.emit,
                                  args=(old, 100, 100, "Старая строка", None))
        worker.start()
        worker.join()
        with patch.object(app, "_exclude_from_capture"), patch.object(app, "_last_result_text", None):
            signals.show.emit(app._next_gen(), 100, 140, "Новая", None)
            qt.processEvents()
            self.assertEqual(presenter.popup._text, "Новая")
            self.assertTrue(presenter.popup.isVisible())
            presenter.clear()

    def test_partial_popup(self):
        with patch.object(app, "_last_result_text", "Открыть меню Windows."):
            self.assertTrue(app._looks_like_self_capture("Открыть\nменю"))
            self.assertFalse(app._looks_like_self_capture("Windows"))

    def test_steam_report(self):
        import controllers
        for report_id in (0x42, 0x45, 0x47):
            report = [report_id, 9] + list((0x00040000).to_bytes(4, "little")) + [0]*40
            self.assertEqual(controllers.steam_buttons(report), controllers.BUTTONS["L5"])
        self.assertIsNone(controllers.steam_buttons([0x43] + [255]*13))
        self.assertIsNone(controllers.steam_buttons([]))

    def test_pad_gesture(self):
        import controllers
        gesture = controllers.Gesture()
        steps = [(True, 0), (True, .1), (False, .2), (False, .3),
                 (True, 1), (True, 1.5), (True, 2), (False, 2.1)]
        self.assertEqual([gesture.feed(*step) for step in steps],
                         [None, None, "screen", None, None, "area", None, None])

    def test_steam_reader(self):
        import controllers
        def report(buttons, trigger=0):
            return [0x42, 1, *buttons.to_bytes(4, "little"), *trigger.to_bytes(2, "little"), *([0]*38)]

        release, touch, face = report(0), report(0x00200000), report(0x00200001)
        click, pull, press = report(0x00400000), report(0, trigger=8192), report(controllers.BUTTONS["L5"])
        hid = Mock()
        hid.device.return_value.read.side_effect = [release, touch, face, face, release, click, release,
                                                    pull, release, press, [], release, OSError("gone")]
        actions = []
        listener = controllers.Listener(lambda: "L5", Mock(),
                                        lambda event, source: actions.append((event, source)))
        listener._open.add(b"pad")
        listener._read_steam(hid, b"pad")
        self.assertEqual(actions, [("dismiss", b"pad")]*3 + [("press", b"pad"), ("release", b"pad")])
        self.assertFalse(listener._open)
        hid.device.return_value.write.assert_not_called()
        hid.device.return_value.send_feature_report.assert_not_called()

    def test_xinput_button_edges_and_chord(self):
        from controllers import Gesture, _XInputState, _xinput_buttons, _xinput_events

        state = _XInputState()
        state.buttons = 0x1000
        state.triggers[0] = 32
        self.assertEqual(_xinput_buttons(state), 0x11000)
        gesture = Gesture()
        self.assertEqual(list(_xinput_events(gesture, 0, 0x20, 0)), ["xinput_press"])
        self.assertEqual(list(_xinput_events(gesture, 0x20, 0xA0, .1)), ["xinput_press"])
        self.assertEqual(list(_xinput_events(gesture, 0xA0, 0xA0, .2)), [])
        self.assertEqual(list(_xinput_events(gesture, 0xA0, 0, .3)), ["xinput_screen", "xinput_end"])

    def test_controller_button_dismisses_overlay_and_consumes_xinput_chord(self):
        signals = app._Bus()
        presenter = app.ResultPresenter(signals)
        overlay = app.ScreenOverlay(signals, presenter)
        with patch.object(app, "bus", signals), patch.object(app, "_exclude_from_capture"), \
                patch.object(overlay, "action") as shortcut, patch.object(app.time, "monotonic") as clock:
            clock.return_value = 10
            presenter.word(app._gen, 60, 60, "Перевод", None)
            signals.pad_select.emit("dismiss", b"steam")
            self.assertIsNone(presenter.popup)
            clock.return_value = 11
            overlay._notice("Перевод", 1000)
            signals.pad_select.emit("xinput_press", 0)
            self.assertFalse(overlay.isVisible())
            clock.return_value = 12
            signals.pad_select.emit("xinput_screen", 0)
            shortcut.assert_not_called()
            signals.pad_select.emit("xinput_end", 0)
            signals.pad_select.emit("xinput_press", 0)
            signals.pad_select.emit("xinput_screen", 0)
            shortcut.assert_called_once_with("screen")

    def test_scene_glow_and_controller_symbols(self):
        dark = app._glow_color(Image.new("RGB", (80, 40), "#123947"), (0, 0, 80, 40))
        light = app._glow_color(Image.new("RGB", (80, 40), "#E7B882"), (0, 0, 80, 40))
        self.assertGreater(dark.blue(), dark.red())
        self.assertGreater(light.red(), light.blue())
        self.assertGreater(dark.lightness(), light.lightness())
        icons = [app._controller_button_icon(button).pixmap(32).toImage() for button in app.controllers.BUTTONS]
        for i, icon in enumerate(icons):
            self.assertTrue(all(icon != other for other in icons[:i]))
        from tools.gen_icon import render
        self.assertNotEqual(render(16).tobytes(), render(16, installer=True).tobytes())

    def test_hotkey_repeat(self):
        class Key:
            home = object()
        signals = Mock()
        with patch.object(app, "_HOTKEYS", {Key.home: "screen"}), patch.object(app, "bus", signals), \
                patch.object(app, "_ctrl", True), patch.object(app, "_alt", True):
            app._kp(Key.home); app._kp(Key.home)
            signals.pad.emit.assert_called_once_with("screen")
            app._kr(Key.home); app._kp(Key.home)
            self.assertEqual(signals.pad.emit.call_count, 2)
            app._kr(Key.home)

    def test_point_hotkey_emits_one_press_and_release(self):
        with patch.object(app, "bus") as signals, patch.object(app, "_ctrl", True), \
                patch.object(app, "_alt", True):
            app._kp(app._SELECT_KEY)
            app._kp(app._SELECT_KEY)
            app._kr(app._SELECT_KEY)
            app._kr(app._SELECT_KEY)
        self.assertEqual([call.args for call in signals.pad_select.emit.call_args_list],
                         [("press", "keyboard"), ("release", "keyboard")])

    def test_trackpad_gestures_and_cancel(self):
        signals = app._Bus()
        overlay = app.ScreenOverlay(signals, app.ResultPresenter(signals))
        monitor = dict(left=0, top=0, width=800, height=600)
        with patch.object(app, "bus", signals), patch.object(app, "_current_xy") as pointer, \
                patch.object(app, "_active_monitor", return_value=monitor), \
                patch.object(app, "_exclude_from_capture"), patch.object(app.time, "monotonic") as clock, \
                patch.object(app.threading, "Thread") as worker:
            for cursor, duration, point, area, word in (
                ((41, 41), .15, (40, 40), None, True),
                ((41, 41), .60, (40, 40), None, False),
                ((41, 41), .90, (40, 40), None, False),
                ((150, 95), .65, None, (40, 40, 150, 95), False),
            ):
                clock.return_value = 10
                pointer.return_value = (40, 40)
                signals.pad_select.emit("press", b"pad")
                clock.return_value += duration
                pointer.return_value = cursor
                overlay._track_pointer()
                if overlay._preview_phase == "loading":
                    signals.pad_preview.emit(app._gen, None)
                pulsing = app.controllers.HOLD_S <= duration < app.controllers.HOLD_S+app.HOLD_PULSE_S
                self.assertEqual(overlay._pulse is not None, pulsing)
                self.assertEqual(overlay.isVisible(), area is not None or pulsing)
                if pulsing and area is None:
                    anchor, _ = overlay._pulse
                    image = overlay.grab().toImage()
                    x, y = round(anchor.x()*image.devicePixelRatio()), round(anchor.y()*image.devicePixelRatio())
                    self.assertTrue(any(image.pixelColor(px, y).alpha() > 0
                                        for px in range(x, x+round(24*image.devicePixelRatio()))))
                signals.pad_select.emit("release", b"another pad")
                self.assertIsNotNone(overlay._selection)
                signals.pad_select.emit("release", b"pad")
                self.assertFalse(overlay.isVisible())
                self.assertIsNone(overlay._pulse)
                self.assertEqual(worker.call_args.kwargs["args"], (monitor, app._gen, point, area, word))
                overlay.clear()
            worker.reset_mock()
            signals.pad_select.emit("press", b"pad")
            signals.pad_select.emit("cancel", b"pad")
            signals.pad_select.emit("release", b"pad")
            worker.assert_not_called()
            self.assertFalse(overlay._track.isActive())

    def test_hold_glow_dwells_then_releases_only_visible_paragraphs(self):
        def row(x, y, text):
            return [(x, y), (x+170, y), (x+170, y+18), (x, y+18)], text, 1

        rows = [row(25, 40, "Open the gate"), row(25, 83, "Follow the trail"),
                row(25, 129, "Enter the tower"), row(300, 83, "Other column"),
                row(25, 260, "Other section")]
        image = Image.new("RGB", (800, 600), "#172234")
        blocks = app._paragraph_chain(app._group_blocks(rows), 40, 45)
        self.assertEqual([block[4] for block in blocks],
                         ["Open the gate", "Follow the trail", "Enter the tower"])
        preview = image, app._screen_boxes(rows), blocks
        signals = app._Bus()
        overlay = app.ScreenOverlay(signals, app.ResultPresenter(signals))
        monitor = dict(left=0, top=0, width=800, height=600)
        first, second_result = Future(), Future()
        with patch.object(app, "bus", signals), patch.object(app, "_current_xy", return_value=(40, 45)), \
                patch.object(app, "_active_monitor", return_value=monitor), \
                patch.object(app, "_exclude_from_capture"), patch.object(app.time, "monotonic") as clock, \
                patch.object(app, "_prefetch_hold", side_effect=[first, second_result]) as submit, \
                patch.object(app.threading, "Thread") as worker:
            clock.return_value = 10
            signals.pad_select.emit("press", b"pad")
            clock.return_value = 10.3
            overlay._track_pointer()
            self.assertIs(worker.call_args.kwargs["target"], app._scan_pad_hold)
            signals.pad_preview.emit(app._gen, preview)
            self.assertFalse(overlay._glow)
            submit.assert_not_called()
            clock.return_value = 10.5
            overlay._track_pointer()
            self.assertEqual(len(overlay._glow), 1)
            submit.assert_called_once_with(app._gen, "Open the gate")

            clock.return_value = 10.55
            overlay._track_pointer()
            rect, progress, anchor, color = overlay._glow[0]
            self.assertGreater(color.blue(), color.red())
            self.assertGreater(progress, 0)
            self.assertLess(progress, 1)
            rendered = overlay.grab().toImage()
            scale = rendered.devicePixelRatio()
            y = round(anchor.y()*scale)
            for x in (anchor.x()-5, anchor.x(), anchor.x()+5):
                self.assertGreater(rendered.pixelColor(round(x*scale), y).alpha(), 0)
            self.assertEqual(rendered.pixelColor(round((rect.right()-4)*scale), y).alpha(), 0)

            clock.return_value = 11
            overlay._track_pointer()
            self.assertEqual(overlay._glow[0][1], 1)
            clock.return_value = 12
            overlay._track_pointer()
            self.assertEqual(len(overlay._glow), 1)
            clock.return_value = 12.15
            overlay._track_pointer()
            self.assertEqual(len(overlay._glow), 2)
            self.assertEqual([call.args[-1] for call in submit.call_args_list],
                             ["Open the gate", "Follow the trail"])
            rendered = overlay.grab().toImage()
            second, _, anchor, _ = overlay._glow[1]
            self.assertGreater(rendered.pixelColor(round(anchor.x()*scale), round(second.top()*scale)).alpha(), 0)
            self.assertEqual(rendered.pixelColor(round((second.right()-4)*scale), round(second.top()*scale)).alpha(), 0)
            signals.pad_select.emit("release", b"pad")
            args, kwargs = worker.call_args.kwargs["args"], worker.call_args.kwargs["kwargs"]
            self.assertEqual(kwargs["count"], 2)
            self.assertFalse(overlay._glow)
            self.assertTrue(overlay._activity.isActive())
            first.set_result("Откройте ворота")
            second_result.set_result("Идите по тропе")
            with patch.object(app, "_capture_monitor") as capture, patch.object(app, "_ocr") as ocr, \
                    patch.object(app, "_tr") as translate:
                app._run_screen(*args, **kwargs)
                translate.assert_not_called()
                capture.assert_not_called()
                ocr.assert_not_called()
            self.assertFalse(overlay._activity.isActive())

            clock.return_value = 20
            signals.pad_select.emit("press", b"pad")
            self.assertFalse(overlay.isVisible())
            self.assertIsNone(overlay._selection)
            signals.pad_select.emit("release", b"pad")
            clock.return_value = 20.2
            signals.pad_select.emit("press", b"pad")
            clock.return_value = 20.75
            overlay._track_pointer()
            signals.pad_select.emit("release", b"pad")
            self.assertIs(worker.call_args.kwargs["target"], app._scan_pad_hold)
            signals.pad_preview.emit(app._gen, preview)
            self.assertEqual(worker.call_args.kwargs["kwargs"]["count"], 1)
            self.assertFalse(overlay._glow)
            overlay.clear()

    def test_hold_excludes_heading_and_stops_at_dialog_gap(self):
        def row(l, t, r, b, text):
            return [(l, t), (r, t), (r, b), (l, b)], text, 1

        rows = [row(88, 55, 290, 94, "Hemisphere"),
                row(108, 108, 503, 137, "Reeds. A vast temperate band. The"),
                row(109, 148, 520, 178, "coastline is bent into a large half-lake."),
                row(106, 215, 490, 243, "Many city-states litter the landscape.")]
        chain = app._paragraph_chain(app._group_blocks(rows, selection=True), 285, 160)
        self.assertEqual(len(chain), 1)
        self.assertTrue(chain[0][4].startswith("Reeds."))
        self.assertEqual(len(chain[0][6]), 2)

    def test_wide_speaker_heading_and_nearly_aligned_body(self):
        def row(l, t, r, b, text):
            return [(l, t), (r, t), (r, b), (l, b)], text, 1

        for heading in ("MAGISTER NICHOLAS DARROW", "Magister Nicholas Darrow"):
            rows = [row(65, 60, 465, 98, heading),
                    row(85, 108, 445, 143, "He furrows his brow. The moonlight"),
                    row(91, 150, 439, 187, "makes him look like a marble bust.")]
            blocks = app._group_blocks(rows, selection=True)
            self.assertEqual([len(block[6]) for block in blocks], [1, 2])
            self.assertEqual(app._point_block(blocks, 340, 168), blocks[1:])
        overlay = app.ScreenOverlay(app.bus, app.ResultPresenter(app.bus))
        overlay.resize(600, 300)
        bounds = ((85/600, 108/300, 445/600, 143/300), (89/600, 150/300, 441/600, 187/300))
        patches = [(rect, rect, Image.new("RGB", (100, 35)), (240, 218, 170), rect) for rect in bounds]
        cards = overlay._layout([("Он хмурит брови. В лунном свете он похож на мраморный бюст.",
                                  patches, typography.Face("Arial"), 34/300, None)])
        self.assertEqual([card[3][1] for card in cards], [0, 0])
        self.assertEqual([card[6].left() for card in cards], [89, 89])

    def test_hold_keeps_short_wrapped_tail_with_quote(self):
        def row(left, top, right, bottom, text):
            return [(left, top), (right, top), (right, bottom), (left, bottom)], text, 1

        rows = [row(65, 30, 465, 60, '“A creature that survives through'),
                row(65, 77, 510, 108, 'reliance on the group, and on greater'),
                row(64, 127, 193, 150, 'creatures.”'),
                row(64, 184, 426, 213, '“Another thought entirely.”')]
        for point in ((260, 90), (105, 135)):
            chain = app._paragraph_chain(app._group_blocks(rows, selection=True), *point)
            self.assertEqual(len(chain), 1)
            self.assertEqual(len(chain[0][6]), 3)
            self.assertTrue(chain[0][4].endswith('creatures.”'))

        # A real gap should still stop an unfinished fragment from pulling in nearby UI.
        separated = rows[:2] + [row(65, 155, 193, 178, 'creatures.”')]
        self.assertEqual([len(b[6]) for b in app._group_blocks(separated, selection=True)], [2, 1])

    def test_focused_dialogue_borrows_clear_width_before_border(self):
        if os.name == "nt":
            from PySide6.QtGui import QFontDatabase
            font_id = QFontDatabase.addApplicationFont(os.path.join(os.environ["WINDIR"], "Fonts", "arial.ttf"))
            self.assertGreaterEqual(font_id, 0)
            self.addCleanup(QFontDatabase.removeApplicationFont, font_id)
        img = Image.new("RGB", (680, 200), "#182c45")
        # A narrow divider is a barrier even with identical background on either side.
        draw = ImageDraw.Draw(img)
        for x, color in enumerate(("#20344D", "#283C55", "#30445D", "#283C55", "#20344D"), 568):
            draw.line((x, 24, x, 160), fill=color)
        bounds = (38, 55, 245, 86)
        room = app._line_space(bounds, [], *img.size, search_panel=True)
        clear = app._panel_line_space(img, bounds, room, img.crop(bounds))
        self.assertGreater(clear[2]*img.width, 530)
        self.assertLess(clear[2]*img.width, 570)
        neighbor = (360, 54, 420, 88)
        bounded = app._line_space(bounds, [neighbor], *img.size, search_panel=True)
        self.assertLess(app._panel_line_space(img, bounds, bounded, img.crop(bounds))[2]*img.width, 360)

        overlay = app.ScreenOverlay(app.bus, app.ResultPresenter(app.bus))
        overlay.resize(*img.size)
        target = tuple(value/limit for value, limit in zip(bounds, (680, 200, 680, 200)))
        line = (target, target, img.crop(bounds), (240, 222, 175), clear)
        cards = overlay._layout([("Мы должны сохранять бдительность.", [line], typography.Face("Arial"),
                                  26/200, None)])
        self.assertEqual(cards[0][1].pixelSize(), 26)
        self.assertEqual(cards[0][6].left(), 38)

    def test_ctrl_middle_hold_routes_to_shared_selection(self):
        data = Mock()
        data.pt.x, data.pt.y = 120, 80
        signals = app._Bus()
        overlay = app.ScreenOverlay(signals, app.ResultPresenter(signals))
        monitor = dict(left=0, top=0, width=800, height=600)
        with patch.object(app, "bus", signals), patch.object(app, "_tray_ref", Mock()), \
                patch.object(app, "_ms_listener", Mock()) as listener, \
                patch.object(ctypes, "windll", create=True) as win, \
                patch.object(app, "_active_monitor", return_value=monitor), \
                patch.object(app.time, "monotonic") as clock, patch.object(app.threading, "Thread") as worker:
            win.user32.GetAsyncKeyState.return_value = 0x8000
            clock.return_value = 10
            app._win_event_filter(app.WM_MBUTTONDOWN, data)
            self.assertEqual(overlay._selection[0], "mouse")
            self.assertEqual(overlay._selection[3], (120, 80))
            clock.return_value = 10.55
            app._win_event_filter(app.WM_MBUTTONUP, data)
            self.assertIs(worker.call_args.kwargs["target"], app._run_screen)
            self.assertEqual(worker.call_args.kwargs["args"][2:], ((120, 80), None, False))
            self.assertEqual(listener.suppress_event.call_count, 2)
            overlay.clear()

    def test_inline_selection_preserves_bounds_and_colors(self):
        def line(l, t, r, b, text):
            return [(l, t), (r, t), (r, b), (l, b)], text, 1

        bg, fg = (27, 40, 80), (252, 192, 72)
        img = Image.new("RGB", (500, 200), bg)
        draw = ImageDraw.Draw(img)
        draw.rectangle((25, 33, 124, 47), fill=fg)
        draw.rectangle((25, 58, 105, 72), fill=fg)
        rows = [line(20, 30, 130, 50, "Open the"), line(20, 55, 110, 75, "blue door"),
                line(260, 30, 390, 50, "Private chat")]
        signals = app._Bus()
        overlay = app.ScreenOverlay(signals, app.ResultPresenter(signals))
        overlay.resize(500, 200)
        monitor = dict(left=-500, top=0, width=500, height=200)
        raw = Mock(size=img.size, bgra=img.tobytes("raw", "BGRX"))
        with patch.object(app, "bus", signals), patch.object(mss, "MSS") as mss_mock, \
                patch.object(app, "_ocr", return_value=rows), patch.object(app, "_exclude_from_capture"), \
                patch.object(app, "_tr", return_value="Откройте синюю дверь") as translate:
            mss_mock.return_value.__enter__.return_value.grab.return_value = raw
            for options in ({"point": (-460, 63)}, {"selection": (-485, 25, -350, 78)}):
                translate.reset_mock()
                app._run_screen(monitor, app._gen, **options)
                translate.assert_called_once_with("Open the blue door")
                self.assertEqual([card[0].getRect() for card in overlay._cards if card[4] is not None],
                                 [(20, 30, 110, 20), (20, 55, 90, 20)])
                self.assertEqual(" ".join(card[2] for card in overlay._cards if card[2]), "Откройте синюю дверь")
                self.assertEqual(overlay._cards[0][3][0].getRgb()[:3], fg)
                self.assertEqual(overlay._cards[0][4].pixelColor(10, 8).getRgb()[:3], bg)
                overlay.grab()
                overlay.clear()

    def test_font_match_recognizes_family_style_and_size(self):
        from pathlib import Path
        from PySide6.QtGui import QFontDatabase

        if os.name == "nt":
            fonts = Path(os.environ["WINDIR"]) / "Fonts"
            cases = (("timesi.ttf", "Times New Roman", True), ("cour.ttf", "Courier New", False))
            for name in ("times.ttf", "timesi.ttf", "cour.ttf"):
                font_id = QFontDatabase.addApplicationFont(str(fonts / name))
                self.assertGreaterEqual(font_id, 0)
                self.addCleanup(QFontDatabase.removeApplicationFont, font_id)
        else:
            fonts = Path("/System/Library/Fonts/Supplemental")
            cases = (("Times New Roman Italic.ttf", "Times New Roman", True),
                     ("Courier New.ttf", "Courier New", False))
        text = "Open the blue door beside the stairs"
        for filename, family, italic in cases:
            for pixels in (22, 34, 48):
                with self.subTest(family=family, pixels=pixels):
                    font = ImageFont.truetype(str(fonts / filename), pixels)
                    img = Image.new("RGB", (1200, 75), "#192741")
                    ImageDraw.Draw(img).text((8, 8), text, font=font, fill="#efbd76")
                    _, _, _, ink = app._line_patch(img, (0, 0, img.width, img.height))
                    match = typography.match_font(text, ink)
                    self.assertIsNotNone(match)
                    self.assertEqual((match.face.family, match.face.italic), (family, italic))
                    self.assertAlmostEqual(match.pixels, pixels, delta=2.5)
        self.assertIsNone(typography.match_font(text, Image.new("L", (100, 20))))

    def test_inline_layout_starts_at_source_size_and_shrinks_only_to_fit(self):
        signals = app._Bus()
        overlay = app.ScreenOverlay(signals, app.ResultPresenter(signals))
        overlay.resize(600, 300)
        patch = Image.new("RGB", (270, 32))
        bounds = (30/600, 60/300, 280/600, 80/300)
        patch_bounds = (28/600, 55/300, 282/600, 85/300)
        space = (30/600, 55/300, 280/600, 85/300)
        patches = [(bounds, patch_bounds, patch, (255, 255, 255), space)]
        face = typography.Face("Arial")
        # The screenshot has 600 physical rows while Qt lays it out in 300 logical rows.
        short = overlay._layout([("Щит", patches, face, 56/600, None)])
        long = overlay._layout([("Очень длинная строка перевода, которой нужно больше места",
                                 patches, face, 56/600, None)])
        self.assertEqual(short[0][1].pixelSize(), 28)
        self.assertLess(long[0][1].pixelSize(), 28)
        self.assertEqual(short[0][0], long[0][0])

    def test_inline_layout_keeps_source_size_with_room_beside_label(self):
        if os.name == "nt":
            from PySide6.QtGui import QFontDatabase
            name = os.path.join(os.environ["WINDIR"], "Fonts", "arial.ttf")
            font_id = QFontDatabase.addApplicationFont(name)
            self.assertGreaterEqual(font_id, 0)
            self.addCleanup(QFontDatabase.removeApplicationFont, font_id)
        signals = app._Bus()
        overlay = app.ScreenOverlay(signals, app.ResultPresenter(signals))
        overlay.resize(600, 300)
        source = (40, 56, 130, 80)
        neighbor = (410, 56, 558, 80)
        bg = Image.new("RGB", (90, 24))
        bounds = (40/600, 56/300, 130/600, 80/300)
        space = app._line_space(source, (source, neighbor), 600, 300)
        patches = [(bounds, bounds, bg, (255, 255, 255), space)]
        cards = overlay._layout([("СОХРАНИТЬ", patches, typography.Face("Arial"), 32/300, None)])
        self.assertEqual(cards[0][1].pixelSize(), 32)
        self.assertEqual(cards[0][6].left(), source[0])
        self.assertLessEqual(cards[0][6].right(), (source[2]+neighbor[0])/2)

    def test_inline_results_and_notice_keep_a_screen_gutter(self):
        overlay = app.ScreenOverlay(app.bus, app.ResultPresenter(app.bus))
        overlay.resize(640, 320)
        safe = app._inset_screen(overlay.rect())
        face = typography.Face("Arial")
        for bounds, room in (([0, 0, .23, .065], [0, 0, .6, .08]),
                             ([.8, .935, 1, 1], [.65, .92, 1, 1])):
            source = (bounds, bounds, Image.new("RGB", (80, 20)), (255, 255, 255), room)
            cards = overlay._layout([("Сохранить", [source], face, 24/320, None)])
            self.assertEqual(len(cards), 1)
            self.assertEqual(cards[0][2], "Сохранить")
            self.assertTrue(safe.contains(cards[0][6]))
        overlay.resize(200, 80)
        with patch.object(app, "_exclude_from_capture"):
            overlay._notice("Перевод слишком длинный для маленького экрана", 1000)
        self.assertTrue(app._inset_screen(overlay.rect()).contains(overlay._cards[0][0]))
        overlay.clear()

    def test_popups_fit_inset_work_area_on_negative_origin_screen(self):
        screen = Mock(availableGeometry=Mock(return_value=app.QRect(-300, -170, 290, 155)))
        safe = app._inset_screen(screen.availableGeometry())
        with patch.object(app.QApplication, "screenAt", return_value=screen), \
                patch.object(app, "_exclude_from_capture"), patch.object(app, "_grab_focus"):
            for kind in (app.Overlay, app.BlockOverlay):
                for x, y in ((-299, -169), (-11, -169), (-299, -16), (-11, -16)):
                    popup = kind()
                    popup.present(app._gen, x, y, "Откройте дверь и следуйте к башне. " * 4)
                    self.assertTrue(safe.contains(popup.geometry()), popup.geometry())
                    popup.close()

    def test_paragraph_uses_an_extra_row_only_when_clear(self):
        source = [(30, 20, 160, 43, "Open the"), (30, 53, 160, 76, "blue door")]
        boxes = [line[:4] for line in source]
        self.assertIsNotNone(app._paragraph_space(source, boxes, 500, 300))
        self.assertIsNone(app._paragraph_space(source, boxes+[(35, 91, 130, 100)], 500, 300))

        font = typography.Face("Arial").font(24)
        metrics = app.QFontMetricsF(font)
        word = "Сохранить"
        width = round(max(metrics.horizontalAdvance(word), metrics.tightBoundingRect(word).width()))+3
        rows = (app.QRect(30, 20, width, 30), app.QRect(30, 53, width, 30))
        extra = app.QRect(30, 86, width, 30)
        fit, wrapped, rooms = app.ScreenOverlay._fit_inline(" ".join([word]*3), typography.Face("Arial"),
                                                           24, rows, rows, extra)
        self.assertEqual(fit.pixelSize(), 24)
        self.assertEqual(wrapped, [word]*3)
        self.assertEqual(rooms[-1], extra)

    def test_blocks(self):
        def word(x, y, w, text):
            return [[x, y], [x+w, y], [x+w, y+20], [x, y+20]], text, 1
        rows = [word(10, 10, 50, "Find"), word(66, 12, 40, "the"), word(10, 36, 60, "sword"),
                word(600, 10, 80, "Inventory"), word(10, 300, 40, "60")]
        blocks = app._group_blocks(rows)
        self.assertEqual([b[4] for b in blocks], ["Find the sword", "Inventory", "60"])
        self.assertEqual(blocks[0][:4], (10, 10, 106, 56))
        self.assertEqual([app._worth_translating(b[4]) for b in blocks], [True, True, False])
        self.assertFalse(app._worth_translating("Перевод Windows"))
        self.assertFalse(app._worth_translating("60 FPS"))
        self.assertTrue(app._worth_translating("Map"))

    def test_batch_translation(self):
        with patch.object(app, "_tr", side_effect=lambda t: t.upper()) as tr:
            self.assertEqual(app._tr_many(["one", "two"]), ["ONE", "TWO"])
            tr.assert_called_once()
        with patch.object(app, "_tr", side_effect=lambda t: t.replace("\n", " ").upper()):
            self.assertEqual(app._tr_many(["one", "two"]), ["ONE", "TWO"])

    def test_screen_toggle(self):
        from PySide6.QtTest import QTest
        signals = app._Bus()
        presenter = app.ResultPresenter(signals)
        monitor = dict(left=0, top=0, width=800, height=600)
        rows = [([[40, 400], [300, 400], [300, 430], [40, 430]], "Open the door", 1)]
        with patch.object(app, "bus", signals), patch.object(mss, "MSS") as grab, \
                patch.object(app, "_tray_ref", None), \
                patch.object(app, "_active_monitor", return_value=monitor), \
                patch.object(app, "_exclude_from_capture"), \
                patch.object(app, "_ocr", create=True, return_value=rows) as ocr, \
                patch.object(app, "_tr", return_value="Откройте дверь"):
            screen = grab.return_value.__enter__.return_value
            screen.grab.return_value = Mock(size=(800, 600), bgra=bytes(800*600*4))
            overlay = app.ScreenOverlay(signals, presenter)

            def settle():
                for _ in range(200):
                    if overlay._pending is None: return
                    QTest.qWait(50)
                self.fail("scan did not finish")

            signals.pad.emit("screen")
            self.assertEqual(overlay._cards[0][2], "Перевожу…")
            settle()
            self.assertEqual([c[2] for c in overlay._cards], ["Откройте дверь"])
            self.assertTrue(overlay.rect().contains(overlay._cards[0][0]))
            self.assertTrue(overlay.windowFlags() & app.Qt.WindowTransparentForInput)
            overlay.grab()
            signals.pad.emit("screen")
            self.assertFalse(overlay.isVisible())
            ocr.return_value = []
            signals.pad.emit("area")
            settle()
            self.assertEqual(overlay._cards[0][2], "Текст не найден")
            overlay.clear()

    @unittest.skipUnless(os.name == "nt", "Windows HID and XInput")
    def test_windows_controller_apis(self):
        import controllers
        import hid
        self.assertIsInstance(hid.enumerate(controllers.VALVE, 0), list)
        state = controllers._XInputState()
        self.assertEqual(ctypes.sizeof(state), 16)
        self.assertIn(ctypes.WinDLL("xinput1_4").XInputGetState(0, ctypes.byref(state)), (0, 1167))

    def test_release(self):
        url = f"https://github.com/{updates.REPO}/releases/download/v1.2.10/{updates.NAME}"
        asset = dict(name=updates.NAME, browser_download_url=url, size=3,
                     digest="sha256:" + hashlib.sha256(b"abc").hexdigest())
        entry = dict(tag_name="v1.2.10", draft=False, prerelease=False, assets=[asset])
        offer = updates.select([dict(entry, tag_name="latest"), entry], "v1.2.9")
        self.assertIsNone(updates.select([entry], "v1.2.10"))
        self.assertIsNone(updates.select([dict(entry, prerelease=True)], "v1.2.9"))
        dmg = dict(asset, name=updates.MAC_NAME, browser_download_url=url.replace(updates.NAME, updates.MAC_NAME))
        mac_offer = updates.select([dict(entry, assets=[asset, dmg])], "v1.2.9", updates.MAC_NAME)
        with tempfile.TemporaryDirectory() as folder, patch("tempfile.tempdir", folder):
            with patch("updates.urlopen", return_value=io.BytesIO(b"abc")):
                self.assertEqual(updates.download(offer).read_bytes(), b"abc")
            with patch("updates.urlopen", return_value=io.BytesIO(b"abc")):
                self.assertEqual(updates.download(mac_offer).name, updates.MAC_NAME)
            with patch("updates.urlopen", return_value=io.BytesIO(b"xyz")):
                with self.assertRaises(ValueError):
                    updates.download(offer)

    def test_startup_update_offer_keeps_badge_when_deferred(self):
        from PySide6.QtWidgets import QMessageBox

        with patch.object(app, "_autostart_get", return_value=False):
            tray = app.Tray(app._make_icon(), qt)
        self.addCleanup(tray.hide)
        with patch.object(updates, "version", return_value=(1, 0, 0)):
            tray._setup_updates()
        for menu in (tray._menu, tray._pad_menu):
            self.assertTrue(all(not action.icon().isNull() for action in menu.actions() if not action.isSeparator()))
        self.addCleanup(tray._daily.stop)
        self.assertTrue(tray._startup.isActive())
        tray._startup.stop()
        with patch.object(tray, "_update") as check:
            tray._startup.timeout.emit()
            check.assert_called_once_with("startup")

        base = tray.icon().cacheKey()
        offer = ("v1.0.1", "test", 3, "test")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No) as prompt:
            tray._update_done("offer", offer, "startup")
            prompt.assert_called_once()
            self.assertIn(offer[0], tray.toolTip())
            self.assertIn("Update available", tray._check.text())
            self.assertNotEqual(tray.icon().cacheKey(), base)
            tray._update_done("offer", offer, "background")
            self.assertEqual(prompt.call_count, 1)
            tray._check.trigger()
            self.assertEqual(prompt.call_count, 2)
            tray._update_done("offer", None, "background")
            self.assertEqual(tray.icon().cacheKey(), base)
