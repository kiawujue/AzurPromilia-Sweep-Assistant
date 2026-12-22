"""Foreground flash recognition, using the red/yellow cross cue described by ok-ap."""

import cv2
import mss
import numpy as np
import win32gui


def cross(mask, light, gap=11):
    # Candidate intersections of independent horizontal and vertical line segments.
    bars = []
    for horizontal in (True, False):

        def kernel(length, horizontal=horizontal):
            return cv2.getStructuringElement(
                cv2.MORPH_RECT, (length, 1) if horizontal else (1, length)
            )

        joined = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel(gap))
        bars.append(cv2.morphologyEx(joined, cv2.MORPH_OPEN, kernel(62)))
    centers = cv2.bitwise_and(*bars)
    if not cv2.countNonZero(centers):
        return False
    _, _, _, points = cv2.connectedComponentsWithStats(centers)
    for x, y in np.rint(points[1:]).astype(int):
        if not 75 < x < 885 or not 60 < y < 477 or light[y - 6 : y + 7, x - 6 : x + 7].max() < 235:
            continue
        patch = mask[y - 57 : y + 58, x - 57 : x + 58] > 0

        # Reject solid fills and broad highlights. Expect thin rays on four sides.
        def rays(p):
            along = p[54:61].any(axis=0)
            thin = along & (p[45:70].sum(axis=0) < 12)
            return along[:38].sum() >= 23 and along[-38:].sum() >= 23 and thin.sum() >= 20

        if rays(patch) and rays(patch.T):
            return True
    return False


def identify(image):
    if image is None or not image.size:
        return None
    view = cv2.resize(image, (960, 540), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(view, cv2.COLOR_BGR2HSV)
    red = cv2.bitwise_or(
        cv2.inRange(hsv, (0, 58, 150), (12, 255, 255)),
        cv2.inRange(hsv, (165, 58, 150), (179, 255, 255)),
    )
    if cross(red, hsv[:, :, 2], gap=23):
        return "red"
    yellow = cv2.inRange(hsv, (12, 36, 155), (39, 255, 255))
    return "yellow" if cross(yellow, hsv[:, :, 2]) else None


class Watch:
    def __init__(self, window):
        self.window = window
        self.capture = mss.mss()
        self.next = 0
        self.last = {}
        self.pending = {}

    def close(self):
        self.capture.close()

    def observe(self, now):
        if now < self.next:
            return
        self.next = now + 1 / 60
        _, _, w, h = win32gui.GetClientRect(self.window)
        x, y = win32gui.ClientToScreen(self.window, (0, 0))
        if min(w, h) < 160:
            raise RuntimeError("游戏窗口不可见，停止战斗")
        color = identify(np.asarray(self.capture.grab((x, y, x + w, y + h))))
        self.record(color, now)

    def record(self, color, now):
        # Keep observing during the counter so a sustained flash is not a new edge.
        if color:
            if color not in self.last:
                self.pending[color] = now
            self.last[color] = now
        else:
            for seen, stamp in list(self.last.items()):
                if now - stamp >= 0.24:
                    del self.last[seen]

    def sample(self, now):
        for color in ("red", "yellow"):
            stamp = self.pending.pop(color, None)
            if stamp is not None and now - stamp <= 0.16:
                self.pending.clear()
                return color
        return None
