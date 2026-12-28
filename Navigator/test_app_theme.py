"""Window-level integration of the responsive catalogue and page shortcuts."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import app
import model
import route_book
import tasks
from test_combat import state


class WindowTests(TestCase):
    def test_home_checks(self):
        u = self.u
        page = u.ensure_home()
        page.cfg["master"] = True
        u.switch_page(2)
        u.begin_run(2, "定时任务")
        u.frame = state()
        u.frame.in_battle = True
        with patch.object(page, "refresh_inventory") as refresh:
            u.poll_home()
            refresh.assert_not_called()
            u.frame.in_battle = False
            u.frame.mode, u.frame.top_page = "play", "pageMainCity"
            u.poll_home()
            u.poll_home()
            self.assertEqual(refresh.call_count, 1)
            u.tasks.home_interval.emit("挂机")
            u.poll_home()
            u.run_log.home_stop.emit("2")
            u.poll_home()
            self.assertEqual(refresh.call_count, 3)
            u.end_run()
            u.begin_run(0, "测试路径")
            u.poll_home()
            self.assertEqual(refresh.call_count, 3)
            u.end_run()

    def setUp(self):
        self.qt = QApplication.instance() or QApplication([])
        folder = Path(self.enterContext(TemporaryDirectory()))
        for name, value in [
            ("game_pid", lambda: 1),
            ("read", state),
            ("STATE", folder / "nav.txt"),
            ("BOSS_SETTING", folder / "boss.json"),
            ("Tasks", lambda host: tasks.Tasks(host, folder / "tasks.json")),
        ]:
            self.enterContext(patch.object(app, name, value))
        self.enterContext(patch.object(route_book, "CACHE", folder / "plans"))
        catalog = {
            k: v
            for k, v in model.spawn_groups().items()
            if v.object_id in (4500229, 4500030, 6100086)
        }
        self.enterContext(patch.object(app, "spawn_groups", return_value=catalog))
        # The route progress dialog is a separate top-level window during construction.
        self.enterContext(patch.object(app.Loading, "run_task", lambda _, work: work(lambda *args: None)))
        self.u = app.App(folder / "history.json")
        self.u.timer.stop()
        self.u.setAttribute(Qt.WA_DontShowOnScreen, self.qt.platformName() != "offscreen")
        self.u.show()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.u.hide()
        self.u.close()
        self.u.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)

    def resize(self, width, height):
        self.u.resize(width, height)
        for _ in range(4):
            self.qt.processEvents()

    def test_background_choice_requires_risk_acknowledgement(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QMessageBox

        u = self.u
        u.frame = None
        warnings = []
        def click(name):
            dialog = self.qt.activeModalWidget()
            if dialog.icon() == QMessageBox.Warning:
                warnings.append((dialog.text(), dialog.defaultButton().text()))
            next(b for b in dialog.buttons() if b.text() == name).click()
        def choose_background(answer):
            QTimer.singleShot(0, lambda: click(answer))
            click("后台模式")
        with patch.object(u, "attach") as attach:
            QTimer.singleShot(0, lambda: choose_background("取消"))
            u.toggle_connection()
            attach.assert_not_called()
            QTimer.singleShot(0, lambda: choose_background("继续使用后台模式"))
            u.toggle_connection()
            attach.assert_called_once_with(use_background=True)
            attach.reset_mock()
            QTimer.singleShot(0, lambda: click("前台模式"))
            u.toggle_connection()
            attach.assert_called_once_with()
        self.assertEqual(warnings, [("使用后台模式会提高账号风险。", "取消")] * 2)

    def test_connection_waits_for_new_reader_and_cleans_up(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ):
            root = Path(tmp)
            (root / "mods").mkdir()
            (root / "runtime").mkdir()
            (root / "runtime/bootstrap.lua").touch()
            status = root / "status.json"
            status.write_text('{"pid":42,"mods":[]}')
            u = self.u
            u.session = app.Session(root)
            with (
                patch("game_connection.resolve", return_value=(42, root)),
                patch.object(model, "ROOT", root),
                patch.object(app, "game_pid", model.game_pid),
                patch.object(app, "read", return_value=state()) as read,
            ):
                try:
                    u.attach()
                    read.assert_not_called()
                    self.assertIsNone(u.frame)
                    self.assertEqual(u.connect.text(), "连接中…")
                    self.assertTrue((u.session.folder / "mod.ini").is_file())
                    status.write_text(json.dumps({
                        "pid": 42, "mods": [{"id": model.READER_ID, "state": "running"}]
                    }))
                    u.poll()
                    read.assert_called_once()
                    self.assertIsNotNone(u.frame)
                    self.assertEqual(u.connect.text(), "已连接")
                    self.assertEqual(u.game_pid, 42)
                    self.assertTrue(u.connect.isEnabled())
                    u.connect.click()
                    self.assertIsNone(u.frame)
                    self.assertNotIn("KIBO_GAME_PID", os.environ)
                    self.assertFalse(u.session.owned)
                    self.assertEqual(u.connect.text(), "连接游戏")
                finally:
                    u.close()
            self.assertFalse(list((root / "mods").iterdir()))

    def test_reader_restarts_in_background_and_waits_for_live_data(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "mods").mkdir()
        (root / "runtime").mkdir()
        (root / "runtime/bootstrap.lua").touch()
        status = root / "status.json"
        session = self.u.session = app.Session(root)
        session.connect()
        self.addCleanup(session.close)
        self.enterContext(patch.dict(os.environ, KIBO_GAME_PID="42"))
        self.enterContext(patch.object(model, "ROOT", root))
        self.enterContext(patch.object(app, "game_pid", model.game_pid))
        failure = {"id": model.READER_ID, "state": "failed",
                   "message": "Lua callback exceeded its 100 ms execution budget"}
        status.write_text(json.dumps({"pid": 42, "runtime": "ready", "mods": [failure]}))
        with patch("bridge.time.monotonic", return_value=10):
            self.u.poll()
        self.assertEqual(self.u.connect.text(), "重载中…")
        self.assertIsNone(self.u.frame)
        self.assertFalse((session.folder / "mod.ini").exists())
        status.write_text('{"pid":42,"runtime":"ready","mods":[]}')
        os.utime(status, (status.stat().st_mtime + 1,)*2)
        with patch("bridge.time.monotonic", return_value=12):
            self.u.poll()
        self.assertIsNone(self.u.frame)
        self.assertTrue((session.folder / "mod.ini").exists())
        failure.update(state="running", message="")
        status.write_text(json.dumps({"pid": 42, "runtime": "ready", "mods": [failure]}))
        self.u.poll()
        self.assertIsNotNone(self.u.frame)
        self.assertEqual(self.u.connect.text(), "已连接")

    def test_sweep_buttons_fit_beside_long_family_name(self):
        u = self.u
        u.title.setText("乌尔·狼神降临族")
        self.resize(1030, 600)
        self.assertGreaterEqual(u.title.height(), u.title.heightForWidth(u.title.width()))
        for action in (u.test_path_button, u.sweep_button):
            self.assertTrue(action.isVisible())
            self.assertGreaterEqual(action.width(), action.sizeHint().width())
            self.assertTrue(action.parentWidget().rect().contains(action.geometry()))

    def test_resize_keeps_current_selection_and_system_editor(self):
        u = self.u
        self.resize(1420, 840)
        self.assertEqual(u.pets.columnCount(), 5)
        u.pets.setCurrentCell(*divmod(len(u.ids) - 1, 5))
        self.assertTrue(u.pen.isEnabled())
        u.pen.click()
        pet, shape = u.pet, u.chart.shape
        for width, cols in [(1030, 3), (1230, 4), (1420, 5)]:
            with self.subTest(width=width):
                self.resize(width, 600)
                self.assertEqual(u.pets.columnCount(), cols)
                self.assertEqual(u.pet, pet)
                self.assertIs(u.chart.shape, shape)
                self.assertTrue(u.chart.editing)
                self.assertEqual(
                    u.pets.currentRow() * cols + u.pets.currentColumn(), u.ids.index(pet)
                )
        u.cancel_system()

    def test_schedule_preview_follows_game_map_even_between_rounds(self):
        u = self.u
        folder = Path(self.enterContext(TemporaryDirectory()))
        rp = app.route_preview
        for key in ("CONTROL", "SETTING", "GEOMETRY", "TARGET"):
            self.enterContext(patch.object(rp, key, folder / key))
        u.switch_page(2)
        t, view = u.tasks, u.overview
        t.new_button.click()
        t.items = [[100, route_book.FAMILY, next(iter(u.book[100, route_book.FAMILY])), None],
                   [0, tasks.SCAN, 0, "follow"]]
        t.dirty()
        view.choose(100)
        view.refresh()
        u.preview_check.setChecked(False)
        view.preview_check.click()
        self.assertTrue(u.preview_check.isChecked())
        data = rp.GEOMETRY.read_text("utf8")
        self.assertEqual(data.count("\nG "), len(view.chart.links))
        chart = view.chart
        first = chart.links[0].stop.point
        self.assertIn(first.title + "1", data)
        self.assertNotIn(" 奇波1\n", data)
        self.assertIn(chart.links[-1].stop.point.name, data)
        view.begin_edit()
        view.command("mode")
        shape = chart.shape
        end = shape.edges[0].knots[-1]
        original = rp.xyz(end)
        shape.checkpoint()
        end.x += 12
        end.y += 3
        shape.update({end})
        chart.edit_changed()
        u.sync_preview()
        def marker():
            return next(row for row in rp.GEOMETRY.read_text("utf8").splitlines()
                        if row.startswith("M s0:end "))
        self.assertIn(rp.xyz(end) + " " + first.title + "1", marker())
        self.assertNotIn(original, marker())
        view.command("undo")
        u.sync_preview()
        self.assertIn(original, marker())
        view.command("cancel")
        t.active = True
        t.worker = None
        u.begin_run(2, "测试")
        view.hide()
        u.frame = model.Frame(1, 101, 0, 0, 0, 1920, 1080, "play")
        u.sync_preview()
        data = rp.GEOMETRY.read_text("utf8")
        self.assertEqual(data.splitlines()[1], "101")
        self.assertEqual(data.count("\nG "), len(model.transfer_nodes(101)))
        self.assertTrue(rp.CONTROL.exists())
        t.active = False
        view.preview_check.click()
        self.assertFalse(rp.CONTROL.exists())

    def test_schedule_boss_zones_follow_global_setting(self):
        u = self.u
        u.switch_page(2)
        t, view = u.tasks, u.overview
        t.new_button.click()
        t.items = [[0, tasks.SCAN, 0, "follow"]]
        for enabled in (True, False):
            u.boss_settings.set_avoidance(enabled)
            for mixed in (False, True):
                t.mixed.setChecked(mixed)
                view.refresh()
                self.assertEqual(view.chart.avoid_boss, enabled)
                self.assertFalse(view.chart.include_boss)
                view.begin_edit()
                self.assertTrue(view.chart.editing)
                self.assertEqual(view.chart.avoid_boss, enabled)
                view.command("cancel")

    def test_task_controls_fit_after_switching_pages(self):
        u = self.u
        self.resize(1410, 860)
        u.switch_page(2)
        t = u.tasks
        t.new_button.click()
        pet = next(iter(u.book[100, route_book.FAMILY]))
        t.items = [[100, route_book.FAMILY, pet, None], [0, tasks.SCAN, 0, "follow"]]
        t.render()
        self.qt.processEvents()
        for page in (0, app.LOG_PAGE, 0):
            u.switch_page(page)
            self.qt.processEvents()
            u.switch_page(2)
            self.qt.processEvents()
            for i in range(t.steps.count()):
                row = t.steps.itemWidget(t.steps.item(i))
                self.assertLessEqual(row.geometry().right(), t.steps.viewport().rect().right())
                self.assertFalse(row.findChild(app.QCheckBox).visibleRegion().isEmpty())
                self.assertFalse(row.findChild(app.QPushButton, "taskDelete").visibleRegion().isEmpty())

    def test_permanent_task_overview_retains_world_and_zoom_in_log(self):
        u = self.u
        self.resize(1030, 680)
        u.switch_page(2)
        t = u.tasks
        self.assertTrue(t.left.isVisible())
        self.assertTrue(t.mixed.isVisible())
        self.assertTrue(t.radius.isVisible())
        self.assertTrue(u.overview.preview_check.isVisible())
        self.assertFalse(any(b.text() == "显示连线" for b in u.overview.findChildren(app.QCheckBox)))
        self.assertTrue(u.overview.pen.isVisible())
        self.assertFalse(t.mixed.isChecked())
        t.new_button.click()
        self.assertTrue(t.panel.isVisible())
        self.assertFalse(t.left.isVisible())
        t.items = [[100, route_book.FAMILY, next(iter(u.book[100, route_book.FAMILY])), None],
                   [0, tasks.SCAN, 0, "follow"]]
        t.render()
        t.mixed.click()
        view = u.overview
        view.refresh()
        self.qt.processEvents()
        self.assertTrue(view.isVisible())
        self.assertGreater(len(view.chart.spots), len(model.transfer_nodes(100)))
        self.assertLessEqual(t.steps.itemWidget(t.steps.item(0)).width(), t.steps.viewport().width())
        view.tabs.button(101).click()
        self.qt.processEvents()
        self.assertEqual(len(view.chart.spots), len(model.transfer_nodes(101)))
        view.chart.zoom = 3
        u.begin_run(2, "定时任务")
        u.run_log.map_toggle.click()
        view.refresh()
        self.qt.processEvents()
        self.assertTrue(view.isVisible())
        self.assertEqual(view.chart.world, 101)
        self.assertEqual(view.chart.zoom, 3)
        u.run_log.map_toggle.click()
        self.assertTrue(view.isHidden())
        u.switch_page(2)
        self.assertTrue(view.isVisible())
        u.end_run()

    def test_switch_tools_keeps_draft_vertex_and_pen_draggable(self):
        from PySide6.QtCore import QPoint

        u = self.u
        self.resize(1170, 790)
        u.switch_page(2)
        t, view = u.tasks, u.overview
        t.new_button.click()
        t.items = [[100, route_book.FAMILY, next(iter(u.book[100, route_book.FAMILY])), None]]
        t.render()
        view.choose(100)
        view.begin_edit()
        self.qt.processEvents()
        c = view.chart
        self.assertTrue(view.commands["wire"].isChecked())
        self.assertTrue(view.commands["mode"].isVisible())
        shape = c.shape
        knot = shape.place(shape.edges[0].knots[-1].x, shape.edges[0].knots[-1].z)
        shape.cut(shape.edges[0], 0)
        view.commands["mode"].click()
        self.qt.processEvents()
        self.assertIn(knot, shape.vertices)
        self.assertFalse(c.wiring())

        def drag(role, delta):
            pt = next(pt.toPoint() for pt, k, side in c.hit_items if k is knot and side == role)
            QTest.mousePress(c, Qt.LeftButton, Qt.NoModifier, pt)
            QTest.mouseMove(c, pt + delta, 20)
            QTest.mouseRelease(c, Qt.LeftButton, Qt.NoModifier, pt + delta)
            self.qt.processEvents()

        station = shape.edges[0].knots[-1]
        knot.x += 35
        c.repaint()
        x = knot.x
        drag("vertex", QPoint(12, 10))
        self.assertNotEqual(knot.x, x)
        drag("right", QPoint(8, 8))
        self.assertNotEqual(knot.right, (0, 0))
        knot = station
        x = knot.x
        drag("vertex", QPoint(-15, 12))
        self.assertNotEqual(knot.x, x)
        view.commands["wire"].click()
        self.assertTrue(c.wiring())
        self.assertTrue(shape.cuts)
        view.profile.click()
        self.qt.processEvents()
        self.assertTrue(c.profile)
        self.assertTrue(shape.cuts)
        self.assertIn(station, [k for _, k, role in c.hit_items if role == "height"])
        view.profile.click()
        self.assertFalse(c.profile)
        self.assertTrue(c.wiring())
        view.command("cancel")
        t.load(-1)

    def test_task_overlay_edit_roundtrip_and_remove(self):
        u = self.u
        u.switch_page(2)
        t, view = u.tasks, u.overview
        t.new_button.click()
        t.name.setText("沿途")
        t.items = [[w, route_book.FAMILY, next(iter(u.book[w, route_book.FAMILY])), None]
                   for w in (100, 101)]
        t.render()
        t.mixed.click()
        self.enterContext(patch.object(tasks.QMessageBox, "question", return_value=tasks.QMessageBox.Yes))
        for w in (100, 101):
            view.choose(w)
            view.begin_edit()
            shape = view.chart.shape
            edge = shape.edges[0]
            shape.checkpoint()
            edge.insert(0, 0.5, edge.knots[-1].y + 3)
            shape.update(set(edge.knots))
            view.changed()
            view.profile.click()
            view.command("save")
            self.assertFalse(view.chart.editing)
        self.assertEqual(len(t.path_edits), 2)
        doc = json.loads(json.dumps(tasks.task_document(u, t.draft())))
        imported, _ = tasks.unpack_task(u, doc, ["沿途"])
        self.assertEqual(imported["path_edits"], t.path_edits)
        self.assertNotIn("single", imported)
        t.back_to_list()
        self.assertTrue(t.left.isVisible())
        t.mixed.click()
        self.assertTrue(t.panel.isVisible())
        self.assertFalse(t.mixed.isChecked())
        view.refresh()
        self.assertTrue(view.pen.isVisible())
        view.pen.click()
        self.assertFalse(t.mixed.isChecked())
        self.assertTrue(view.original_edit)
        self.assertTrue(view.chart.wiring())
        view.command("cancel")
        t.edit_task()
        self.assertTrue(t.panel.isVisible())
        self.assertTrue(view.isVisible())
        with patch.object(tasks.QMessageBox, "question", return_value=tasks.QMessageBox.Cancel):
            t.remove(0)
        self.assertEqual(len(t.path_edits), 2)
        t.remove(0)
        self.assertEqual(len(t.items), 1)
        self.assertEqual({key[:3] for key in t.path_edits}, {"101"})
        t.save()

    def test_tricks_between_home_and_log(self):
        self.assertEqual(self.u.pages.button(5).text(), "家园中枢")
        self.assertEqual(self.u.pages.button(6).text(), "奇波特技")
        self.assertEqual(self.u.pages.button(7).text(), "运行日志")
        self.u.switch_page(5)
        self.assertTrue(self.u.stack.currentWidget().isAncestorOf(self.u.home_page))
        self.u.switch_page(6)
        self.assertTrue(self.u.stack.currentWidget().isAncestorOf(self.u.trick_page))
        self.assertFalse(self.u.trick_page.start.isEnabled())

    def test_script_start_opens_log_and_keeps_owner_available(self):
        for owner in (0, 1, 2, 4, 6):
            self.u.switch_page(0)
            self.u.begin_run(owner, "测试")
            self.assertEqual(self.u.stack.currentIndex(), app.LOG_PAGE)
            self.assertTrue(self.u.pages.button(app.LOG_PAGE).isChecked())
            self.assertTrue(self.u.pages.button(owner).isEnabled())
            self.u.end_run()

    def test_station_header_sorts_without_changing_route(self):
        from PySide6.QtCore import QPoint

        u = self.u
        self.resize(1230, 680)
        u.pets.setCurrentCell(*divmod(u.ids.index(500147), u.pets.columnCount()))
        route = list(u.path)
        header = u.places.horizontalHeader()
        self.assertFalse(header.isSortIndicatorShown())
        for col in (1, 2, 3, 4, 5, 0):
            x = header.sectionViewportPosition(col) + header.sectionSize(col) // 2
            for descending in (False, True):
                QTest.mouseClick(header.viewport(), Qt.LeftButton, pos=QPoint(x, 12))
                self.assertEqual((u.sort_column, u.descending), (col, descending))
                self.assertEqual(u.path, route)
                self.assertEqual(header.sortIndicatorSection(), col)
                self.assertGreaterEqual(u.places.columnWidth(3), 68)
                self.assertEqual(u.places.horizontalScrollBar().maximum(), 0)

    def test_catalogue_rarity_changes_without_count_change(self):
        u = self.u
        self.resize(1230, 680)
        u.pets.setCurrentCell(*divmod(u.ids.index(500147), u.pets.columnCount()))
        frame = u.kibo.display[100]
        for code in ("0", "1", "2", "3", "4", "5", "?", "0"):
            with self.subTest(code=code):
                # Slot zero is another form in the same family.
                frame.rarities[4500229] = "0" + code * 2
                u.update_status()
                rare = code in "12345"
                self.assertEqual(u.tiles[500147][0].badge.isVisible(), rare)
                self.assertFalse(u.tiles[500148][0].badge.isVisible())
                self.assertEqual(u.places.item(0, 3).font().bold(), rare)
                self.assertFalse(u.places.item(0, 2).font().bold())
                for col in range(u.places.columnCount()):
                    item = u.places.item(0, col)
                    self.assertEqual(item.data(Qt.BackgroundRole) is not None, rare)
                u.places.viewport().grab()
        frame.rarities[4500229] = "500"
        u.update_status()
        self.assertFalse(u.tiles[500147][0].badge.isVisible())
        u.by_family.click()
        self.assertTrue(u.tiles[u.pet][0].badge.isVisible())
        self.assertEqual(u.places.item(0, 3).text(), "闪光星彩")
        u.search.setText("没有匹配项")
        self.assertFalse(u.pet_hints.up.isVisible() or u.pet_hints.down.isVisible())
        self.assertFalse(u.place_hints.up.isVisible() or u.place_hints.down.isVisible())

    def test_rare_markers_follow_both_scrollbars(self):
        u = self.u
        self.resize(1030, 600)
        for table, hints in ((u.pets, u.pet_hints), (u.places, u.place_hints)):
            table.setRowCount(40)
            self.qt.processEvents()
            hints.set_rows([0, 39])
            bar = table.verticalScrollBar()
            for value, above, below in (
                (0, False, True),
                (bar.maximum() // 2, True, True),
                (bar.maximum(), True, False),
            ):
                bar.setValue(value)
                self.assertEqual(hints.up.isVisible(), above)
                self.assertEqual(hints.down.isVisible(), below)
            hints.set_rows([])
            self.assertFalse(hints.up.isVisible() or hints.down.isVisible())
        self.assertGreaterEqual(u.places.columnWidth(3), 68)
        self.assertEqual(u.places.horizontalScrollBar().maximum(), 0)

    def test_search_empty_state_and_task_exit_confirmation(self):
        u = self.u
        self.resize(1030, 600)
        u.search.setText("未收录奇波")
        self.assertTrue(u.no_matches.isVisible())
        self.assertFalse(u.pets.isVisible())
        self.assertFalse(u.sweep_button.isEnabled() and u.path)
        u.search.clear()
        self.assertTrue(u.pets.isVisible())
        self.assertFalse(u.no_matches.isVisible())
        u.pages.button(2).click()
        t = u.tasks
        t.name.setText("巡游")
        t.show_add()
        t.apply_button.click()
        self.assertTrue(t.items)
        with patch.object(app.QMessageBox, "question", return_value=app.QMessageBox.Cancel):
            self.assertFalse(u.close())
            self.assertTrue(u.isVisible())
        with patch.object(app.QMessageBox, "question", return_value=app.QMessageBox.Save):
            self.assertTrue(u.close())
            self.assertTrue(t.file.exists())

    def test_keyboard_search_and_navigation_are_scoped_to_the_visible_page(self):
        u = self.u
        self.resize(1230, 680)
        if self.qt.platformName() != "offscreen":
            self.qt.setActiveWindow(u)
        u.pages.button(0).setFocus()
        QTest.keyClick(u, Qt.Key_F, Qt.ControlModifier)
        self.assertTrue(u.search.hasFocus())
        for index in range(6):
            self.assertTrue(u.pages.button(index).shortcut().isEmpty())
            QTest.keyClick(u.search, Qt.Key_1 + index, Qt.ControlModifier)
            self.assertEqual(u.stack.currentIndex(), 0)
        QTest.mouseClick(u.pages.button(2), Qt.LeftButton)
        QTest.qWait(135)
        self.assertEqual(u.stack.currentIndex(), 2)
        t = u.tasks
        t.show_add()
        t.world.setFocus()
        QTest.keyClick(t.world, Qt.Key_F, Qt.ControlModifier)
        self.assertTrue(t.search.hasFocus())
        QTest.keyClick(t.search, Qt.Key_Escape)
        self.assertIs(t.pages.currentWidget(), t.main)
