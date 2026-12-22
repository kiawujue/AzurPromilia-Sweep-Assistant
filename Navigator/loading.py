"""Run route solving off the Qt thread and present actual completion counts."""

import gc
from concurrent.futures import ThreadPoolExecutor
from queue import Empty, SimpleQueue
from time import sleep

from PySide6.QtCore import QCoreApplication, QElapsedTimer, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout

from dialog_style import dialog_parent
from model import APP_NAME
from theme import ASSETS


class Loading(QDialog):
    def reject(self):
        # A partial plan must never replace the active one.
        pass

    def __init__(self, parent, heading):
        super().__init__(dialog_parent(parent), Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedWidth(440)
        self.setWindowTitle(f"{APP_NAME} · {heading}")
        self.setStyleSheet("""
        QDialog {background:#f7faff;border:1px solid #aec9f2}
        QLabel {font:14px 'Microsoft YaHei UI';color:#456385}
        QLabel#heading {font:bold 20px 'Microsoft YaHei UI';color:#193d6c}
        QProgressBar {background:#dfebfa;border:0;border-radius:5px}
        QProgressBar::chunk {background:qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #245bcd,stop:1 #4ebaf0);border-radius:5px}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 26, 28, 26)
        layout.setSpacing(15)
        label = QLabel(APP_NAME)
        label.setObjectName("heading")
        line = QHBoxLayout()
        star = QLabel()
        star.setPixmap(QIcon(str(ASSETS / "brand.svg")).pixmap(38, 38))
        line.addWidget(star)
        identity = QVBoxLayout()
        identity.setSpacing(0)
        identity.addWidget(label)
        identity.addWidget(QLabel(heading))
        line.addLayout(identity, 1)
        layout.addLayout(line)
        self.detail = QLabel("正在整理地图与传送点…")
        layout.addWidget(self.detail)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(10)
        self.bar.setRange(0, 0)
        layout.addWidget(self.bar)

    def solve(self, work):
        # Cyclic collectors can finalize PySide widgets on the solver thread.
        enabled = gc.isenabled()
        gc.disable()
        try:
            return self.run_task(work)
        finally:
            if enabled:
                gc.enable()
                gc.collect()

    def run_task(self, work):
        updates = SimpleQueue()

        def report(done, total, text):
            updates.put((done, total, text))

        clock = QElapsedTimer()
        clock.start()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(work, report)
            self.setWindowModality(Qt.ApplicationModal)
            self.show()
            while True:
                QCoreApplication.processEvents()
                last = None
                try:
                    while True:
                        last = updates.get_nowait()
                except Empty:
                    pass
                if last:
                    done, total, text = last
                    self.detail.setText(f"{text}     {done} / {total}")
                    self.bar.setRange(0, max(total, 1))
                    self.bar.setValue(done)
                    self.repaint()
                if future.done() and updates.empty() and clock.elapsed() >= 300:
                    break
                sleep(0.016)
            self.hide()
            self.deleteLater()
            return future.result()
