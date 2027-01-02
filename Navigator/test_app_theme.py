"""Window-level integration of the responsive catalogue and page shortcuts."""

import json
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import app
import model
import route_book
import tasks
from test_combat import state


class WindowTests(TestCase):
    def test_boss_tab_after_kibo_keeps_chest_page_id(self):
        u = self.u
        self.assertEqual([u.nav.layout().itemAt(i).widget().text() for i in range(3)],
                         ["奇波扫荡", "BOSS扫荡", "宝箱扫荡"])
        with patch("chest_page.ChestPage.refresh"):
            u.pages.button(4).click()
        self.assertTrue(u.chest_page.isVisible())
        self.assertEqual(u.stack.currentIndex(), 4)
        u.pages.button(0).click()
        self.assertEqual(u.stack.currentIndex(), 0)

    def test_navigation_icons_and_order_survive_reflow(self):
        u = self.u
        expected = [(0, "奇波扫荡"), (8, "BOSS扫荡"), (4, "宝箱扫荡"),
                    (app.EGG_PAGE, "奇波蛋扫荡"), (app.HOME_PAGE, "家园中枢"),
                    (3, "自动捕捉"), (1, "战斗方案"), (2, "定时任务"),
                    (app.TRICK_PAGE, "奇波特技"), (app.LOG_PAGE, "运行日志")]
        for width in (1600, 1430, 1030, 1230, 1600):
            self.resize(width, 680)
            grid = u.nav.layout()
            self.assertEqual(grid.count(), len(expected))
            self.assertTrue(u.wordmark.isVisible())
            for i, (page, title) in enumerate(expected):
                tab = grid.itemAt(i).widget()
                self.assertIs(tab, u.pages.button(page))
                self.assertEqual(tab.text(), title)
                self.assertTrue(tab.isVisible() and not tab.icon().isNull())
                self.assertTrue(u.nav.rect().contains(tab.geometry()))
                self.assertGreaterEqual(tab.width(), tab.sizeHint().width())
                self.assertEqual(grid.getItemPosition(i)[:2], divmod(i, 5 if width < 1430 else 10))

    def test_egg_tab_selection_map_and_worker(self):
        import eggs
        u = self.u
        self.resize(1600,780)
        self.assertEqual(u.nav.layout().itemAt(3).widget().text(), "奇波蛋扫荡")
        u.frame = replace(state(),world=100,top_page="pageMainCity")
        boxes = {i: eggs.Egg(100,i,k,510+i*12,140,-380+i*10) for i,k in enumerate(eggs.TYPES,1)}
        remote = {4:replace(boxes[4],world=101)}
        with patch("eggs.EggFeed.__enter__") as read,patch("launch.start",return_value=object()) as start:
            read.return_value.sample.return_value = eggs.Sample(1000,0,boxes,set(),remote)
            read.return_value.file = Path("b"*32+".txt")
            u.pages.button(app.EGG_PAGE).click()
            p = u.egg_page
            self.assertEqual(p.list.rowCount(),4)
            with patch.object(u.route_publisher, "publish") as publish:
                u.route_publisher.update(p.chart, False, chest=True)
                data = publish.call_args.args[0]
                self.assertEqual(sum(row.endswith(" 1.8 5") for row in data.splitlines()), 4)
            colors = {"EggPlain":"#25405d","EggElement":"#8034bf","EggRare":"#145ec8","EggSpecial":"#cf2639"}
            for i, spot in enumerate(p.rows):
                item = p.list.item(i,1)
                self.assertEqual(item.foreground().color().name(), colors[spot.kind])
                self.assertTrue(item.textAlignment() & Qt.AlignLeft)
            p.chart.picked.emit(2)
            self.assertEqual(len(p.list.selectedIndexes()),4)
            QTest.mouseClick(p.detail, Qt.LeftButton)
            self.assertIsNone(p.chart.selected)
            self.assertIsNone(u.waypoint.spot)
            self.assertEqual(p.list.currentRow(), -1)
            self.assertNotIn(" · ", p.detail.text())
            for k,btn in p.checks.items():
                if k != "EggSpecial":
                    btn.click()
            self.assertEqual(p.list.rowCount(),1)
            p.tabs.button(101).click()
            self.assertEqual(p.rows[0].name,"特殊蛋")
            self.assertEqual(len(p.overview_legs(101)),1)
            with patch.object(u,"ready_reason",return_value=""):
                p.go.click()
            start.assert_called_once_with(None,egg_route=("b"*32,("EggSpecial",)),avoid_boss=True)
            self.assertEqual(u.overview.owner,app.EGG_PAGE)
            u.overview.toggle(True)
            u.overview.refresh()
            for world in (100, 101):
                u.overview.choose(world)
                self.assertEqual(len(u.overview.chart.spots), 1)
                self.assertEqual(u.overview.chart.spots[0].kind, "EggSpecial")
            u.worker = None
            u.end_run()
            p.tick()
            p.disconnect_feed()

    def test_boss_page_filters_live_quota_and_launch(self):
        from PySide6.QtWidgets import QPushButton,QCheckBox
        u = self.u
        self.resize(1230, 680)
        with patch.dict(model.DAILY_BOSSES, {}, clear=True):
            u.frame = model.parse("1\nP\t100\t1\t2\t3\t1920\t1080\tplay\nBOSS_COUNTS\t1\t200585,4,1\nEND\t100")
            u.pages.button(8).click()
            p = u.boss_page
            zones = app.route_preview.schedule_geometry(p.chart)[0].partition("\nG nearby\n")[2]
            self.assertEqual(sum(row.endswith(" 7 10") for row in zones.splitlines()), len(p.rows))
            i = next(i for i,b in enumerate(p.rows) if b.name == "角斗蜥")
            self.assertEqual(p.places.item(i,2).text(), "4 / 5")
            self.assertIs(type(p.places.itemDelegate()), type(u.places.itemDelegate()))
            p.chart.picked.emit(i)
            self.assertEqual(len(p.places.selectedIndexes()),p.places.columnCount())
            self.assertEqual(p.places.currentRow(),i)
            self.assertEqual(p.grid.currentRow(),i)
            QTest.mouseClick(p.summary, Qt.LeftButton)
            self.assertIsNone(u.waypoint.spot)
            self.assertIsNone(p.chart.selected)
            self.assertEqual((p.places.currentRow(), p.grid.currentRow()), (-1, -1))
            p.places.setCurrentCell(0,1)
            self.assertEqual(p.chart.selected,p.chart.spots[0])
            p.checks["normal"].click()
            p.checks["daily"].click()
            self.assertEqual(len(p.rows), 5)
            import sweep_network, route_preview
            self.assertEqual(len(p.chart.overview), 5)
            self.assertEqual(len(list(sweep_network.anchors(p.chart))), 5)
            self.assertEqual(len(route_preview.schedule_geometry(p.chart)[1]), 5)
            self.assertTrue(all(link.node for link in p.chart.links))
            p.tabs.button(101).click()
            self.assertEqual(len(p.rows), 3)
            self.assertEqual(len(p.chart.overview), 3)
            self.assertEqual(p.places.item(0,2).text(), "待读取")
            p.checks["elite"].click()
            self.assertFalse(p.start_button.isEnabled())
            p.checks["daily"].click()
            with (patch.object(u, "ready_reason", return_value=""),
                  patch("boss_page.launch.start") as launch,
                  patch.object(u, "begin_run"), patch.object(u, "running")):
                p.start_button.click()
                launch.assert_called_once_with(None, boss_types=["daily"])
                u.worker = None
            u.pages.button(2).click()
            self.assertFalse(any(b.text() in {"重新生成","自动避障"} for cls in (QPushButton,QCheckBox)
                                 for b in u.findChildren(cls)))

    def test_daily_boss_single_line_and_map_only(self):
        from PySide6.QtWidgets import QLabel, QPushButton
        u = self.u
        self.resize(1230, 680)
        with patch.dict(model.DAILY_BOSSES, {}, clear=True):
            frame = "1\nP\t100\t1\t2\t3\t1920\t1080\tplay\nDAILY_HEADS\t{}\nGROUPS\t100\t0\nEND\t100"
            u.frame = model.parse(frame.format("10001218,9107,500053,-366.6,131.24,-115.4"))
            u.sync_daily_bosses()
            u.kibo.observe(u.frame)
            u.search.setText("日常BOSS")
            self.resize(1230, 680)
            self.assertEqual(u.ids,[500053])
            self.assertFalse(u.include_boss.isChecked())
            self.assertFalse(u.path)
            u.include_boss.click()
            self.assertEqual(u.places.item(0,0).text(), "日常BOSS1")
            self.assertFalse(u.places.wordWrap())
            self.assertGreater(u.places.columnWidth(0), u.places.fontMetrics().horizontalAdvance("日常BOSS888"))
            self.assertEqual(u.places.horizontalScrollBar().maximum(), 0)
            self.assertIsNone(u.chart.elevation)
            self.assertIn("地图", [x.text() for x in u.findChildren(QLabel)])
            self.assertFalse({"放大高度", "上下联动"} & {b.text() for b in u.findChildren(QPushButton)})
            u.frame = model.parse(frame.format("-"))
            u.sync_daily_bosses()
            self.assertFalse(u.ids)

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
            u.begin_run(app.EGG_PAGE, "奇波蛋扫荡 · 两张地图")
            u.poll_home()
            self.assertEqual(refresh.call_count, 4)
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

    def test_resize_keeps_current_selection_and_automatic_preview(self):
        u = self.u
        self.resize(1420, 840)
        self.assertEqual(u.pets.columnCount(), 5)
        u.pets.setCurrentCell(*divmod(len(u.ids) - 1, 5))
        self.assertFalse(hasattr(u,"pen"))
        pet, shape = u.pet, u.chart.shape
        for width, cols in [(1030, 3), (1230, 4), (1420, 5)]:
            with self.subTest(width=width):
                self.resize(width, 600)
                self.assertEqual(u.pets.columnCount(), cols)
                self.assertEqual(u.pet, pet)
                self.assertIs(u.chart.shape, shape)
                self.assertFalse(u.chart.editing)
                self.assertEqual(
                    u.pets.currentRow() * cols + u.pets.currentColumn(), u.ids.index(pet)
                )

    def test_manual_pin_is_independent_of_routes_and_table_selection(self):
        u = self.u
        self.resize(1420, 840)
        folder = Path(self.enterContext(TemporaryDirectory()))
        u.waypoint.path = folder / "waypoint.status"
        u.preview_check.setChecked(False)
        u.places.selectRow(0)
        u.locate_spot(0, 5)
        self.assertIsNone(u.waypoint.spot)
        u.places.cellClicked.emit(0, 1)
        self.assertEqual(u.waypoint.spot, u.chart.spots[0])
        with patch.object(u.session, "owned", True):
            u.sync_waypoint()
            self.assertTrue(u.waypoint.path.is_file())
            self.assertFalse(u.route_publisher.header)
            self.assertFalse(u.overview.chart.cancel_pin.isHidden())
            u.chart.cancel_pin.click()
            self.assertFalse(u.waypoint.path.exists())
            self.assertIsNone(u.waypoint.spot)
            self.assertIsNone(u.chart.selected)
            self.assertIsNone(u.spot)
            self.assertEqual(u.places.currentRow(), -1)

    def test_left_click_outside_items_clears_point_and_stays_cleared(self):
        u = self.u
        self.resize(1420, 840)
        cells = u.places.viewport()
        empty = cells.rect().bottomRight() - QPoint(6, 6)
        self.assertFalse(u.places.indexAt(empty).isValid())
        for widget, pos in ((cells, empty), (u.route_note, u.route_note.rect().center()),
                            (u, QPoint(4, 4)), (u.chart, QPoint(50, 65))):
            row = u.places.visualItemRect(u.places.item(0, 1)).center()
            QTest.mouseClick(cells, Qt.LeftButton, pos=row)
            spot = u.chart.spots[0]
            self.assertEqual(u.waypoint.spot, spot)
            QTest.mouseClick(u.search, Qt.LeftButton)
            QTest.mouseClick(widget, Qt.RightButton, pos=pos)
            self.assertEqual(u.waypoint.spot, spot)
            QTest.mouseClick(widget, Qt.LeftButton, pos=pos)
            self.assertIsNone(u.waypoint.spot)
            self.assertIsNone(u.chart.selected)
            self.assertIsNone(u.spot)
            self.assertFalse(u.places.selectedIndexes())
            self.assertEqual(u.places.currentRow(), -1)
            self.assertFalse(u.status_line.text() or u.composition.text())
            u.preview()
            self.assertIsNone(u.chart.selected)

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
        routes, _, zones = data.partition("\nG nearby\n")
        self.assertEqual(routes.count("\nG "), len(view.chart.links))
        self.assertIn("Z C ", zones)
        chart = view.chart
        first = chart.links[0].stop.point
        self.assertIn(first.title + "1", data)
        self.assertNotIn(" 奇波1\n", data)
        self.assertIn(chart.links[-1].stop.point.name, data)
        self.assertFalse(hasattr(view, "begin_edit"))
        self.assertFalse(chart.editing)
        summary = view.status.text()
        chart.picked.emit(0)
        self.assertIsNotNone(chart.selected)
        QTest.mouseClick(view.status, Qt.LeftButton)
        self.assertIsNone(u.waypoint.spot)
        self.assertIsNone(chart.selected)
        self.assertTrue(view.ignore_button.isHidden())
        self.assertEqual(view.status.text(), summary)
        point = rp.xyz(chart.shape.edges[0].knots[-1])
        self.assertIn(point + " " + first.title + "1", data)
        view.refresh()
        u.sync_preview()
        self.assertIn(point + " " + first.title + "1", rp.GEOMETRY.read_text("utf8"))
        t.active = True
        t.worker = None
        u.begin_run(2, "测试")
        chart.picked.emit(0)
        self.assertTrue(chart.cancel_pin.isEnabled())
        QTest.mouseClick(u, Qt.LeftButton, pos=QPoint(4, 4))
        self.assertIsNone(u.waypoint.spot)
        self.assertIsNone(chart.selected)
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

    def test_mixed_worker_overview_only_uses_live_corners_during_handoff(self):
        u = self.u
        u.switch_page(2)
        t, view = u.tasks, u.overview
        t.mixed.setChecked(True)
        t.active = True
        u.begin_run(2, "定时任务")
        u.preview_check.setChecked(True)
        world = view.chart.world
        u.frame = model.Frame(1, world, 0, 0, 0, 1920, 1080, "play", mixed_path="0 3 0 6 8 3 12 3 0")
        draft = f"{world}\nG s0\nL 2\nP 0 0 0\nP 12 0 0\nM s0:end K 12 0 0 目标"
        try:
            t.worker = object()
            with (patch.object(view, "game_preview", return_value=(draft, {})),
                  patch.object(u.route_publisher,"publish_fixed", return_value=False),
                  patch.object(u.route_publisher,"publish") as send):
                u.sync_preview()
                air = view.chart.native_paths["live_mixed"][0]
                self.assertEqual([(p.x,p.y,p.z) for p in air],[(0,3,0),(6,8,3),(12,3,0)])
                u.frame.mixed_path = "walk 0 0 0 8 1 0"
                u.sync_preview()
                self.assertFalse(view.chart.native_paths["live_walk"][0])
                self.assertEqual(len(view.chart.native_paths["live_walk"][1]), 2)
                u.frame.mixed_path = "air 0 3 0 8 5 0"
                u.sync_preview()
                self.assertEqual(len(view.chart.native_paths["live_air"][0]), 2)
                self.assertFalse(view.chart.native_paths["live_air"][1])
                u.frame.mixed_path = ""
                u.sync_preview()
                self.assertFalse(view.chart.native_paths)
                self.assertNotIn("\nP ",send.call_args.args[0])
        finally:
            t.worker = None
            t.active = False
            u.end_run()

    def test_schedule_boss_zones_follow_global_setting(self):
        u = self.u
        u.switch_page(2)
        t, view = u.tasks, u.overview
        t.new_button.click()
        t.items = [[0, tasks.SCAN, 0, "follow"]]
        for mixed in (False, True):
            t.mixed.setChecked(mixed)
            view.refresh()
            self.assertTrue(view.chart.avoid_boss)
            self.assertFalse(view.chart.include_boss)
            self.assertFalse(view.chart.editing)
            self.assertTrue(view.can_leave())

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
                self.assertIsNone(row.findChild(app.QCheckBox))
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
        self.assertFalse(hasattr(u.overview, "pen"))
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

    def test_schedule_has_no_geometry_draft_in_either_mode(self):
        u = self.u
        u.switch_page(2)
        t, view = u.tasks, u.overview
        t.new_button.click()
        t.items = [[100, route_book.FAMILY, next(iter(u.book[100, route_book.FAMILY])), None]]
        t.render()
        for enabled in (True, False):
            t.mixed.setChecked(enabled)
            view.refresh()
            self.assertTrue(view.chart.links)
            self.assertFalse(view.chart.editing)
            self.assertFalse(hasattr(view,"command"))
            self.assertNotIn("path_edits",t.draft())
            self.assertNotIn("pins",t.draft())

    def test_schedule_import_discards_old_geometry_without_changing_actions(self):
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
            view.refresh()
            self.assertTrue(view.chart.links)
            self.assertFalse(view.chart.editing)
        doc = json.loads(json.dumps(tasks.task_document(u, t.draft())))
        self.assertEqual(doc["routes"],{})
        doc["task"]["path_edits"]={"100:old":{"knots":[]}}
        doc["task"]["pins"]={"101:old":3}
        doc["routes"]={"100":{"old":"recording"}}
        imported, attached = tasks.unpack_task(u, doc, ["沿途"])
        self.assertFalse(attached)
        self.assertNotIn("path_edits",imported)
        self.assertNotIn("pins",imported)
        self.assertEqual(imported["items"], t.items)
        self.assertNotIn("single", imported)
        t.remove(0)
        self.assertEqual(len(t.items), 1)
        self.assertEqual(t.items[0][0],101)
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

    def test_other_pages_are_browsable_and_locked_during_run(self):
        u = self.u
        self.resize(1280,780)
        u.frame = None
        u.begin_run(0, "只读检查")
        with patch("eggs.EggFeed.__enter__") as feed:
            for page in (8,4,app.EGG_PAGE,5,3,1,2,6,7,0):
                self.assertTrue(u.pages.button(page).isEnabled())
                QTest.mouseClick(u.pages.button(page), Qt.LeftButton)
                self.qt.processEvents()
                self.assertEqual(u.stack.currentIndex(),page)
                self.assertEqual(u.run_owner,0)
            feed.assert_not_called()
        self.assertFalse(u.editor.save_button.isEnabled())
        self.assertFalse(u.tasks.new_button.isEnabled())
        self.assertFalse(u.home_page.refresh.isEnabled())
        self.assertFalse(u.boss_page.start_button.isEnabled())
        check=u.egg_page.checks["EggRare"]
        self.assertFalse(check.isEnabled())
        check.click()
        self.assertTrue(check.isChecked())
        u.switch_page(7)
        self.assertEqual(u.overview.owner,0)
        self.assertTrue(u.run_log.stop.isEnabled())
        u.end_run()
        self.assertTrue(check.isEnabled())
        self.assertTrue(u.tasks.new_button.isEnabled())
        self.assertTrue(u.home_page.refresh.isEnabled())
        self.assertIsNone(u.run_owner)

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
