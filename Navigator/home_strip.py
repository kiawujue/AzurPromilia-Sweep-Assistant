"""Mouse navigation for the ingredient, seed and dining strips."""

from home_idle import button


def settled(before, after):
    """Tolerate sub-tile drift, but never a recycled item or a changed quantity."""
    return len(before) == len(after) and all(
        a == b and abs(x - u) <= 3 and abs(y - v) <= 2
        for (a, x, y), (b, u, v) in zip(before, after, strict=True)
    )


def scan(ui, page, area, match):
    """Yield stable views. Seek bound offscreen cells first, otherwise sweep with overlap."""
    prefix, default, fallback = {
        "@seedList": ("@seed", 1, 0.31),
        "@foodList": ("@food", -1, 0.43),
        "@choices": ("?", -1, 0.26),
    }[area]
    direction = None
    reversed_once = False
    last = None
    for _ in range(32):
        frame, rows = ui.view(
            page, area if area != "@foodList" else None, stable=settled
        )
        yield frame, rows
        center = button(rows, area)
        if not center:
            return
        # Food and crop lists recycle their children. Their content width
        # describes only the current window, not the end of the inventory.
        window = button(rows, "@travel")
        travel = window if area == "@choices" else None
        rail = button(rows, "@rail")
        tiles = [(k, x) for k, x, _ in rows if k.startswith(prefix) and k != area]
        snapshot = travel, sorted(k for k, _ in tiles)
        if direction is None:
            direction = (
                (1 if travel[0] < travel[1] else -1)
                if travel and min(travel) > 3
                else default
            )
            if window and min(window) <= 3:
                direction = -1 if window[1] > 3 else 1
                reversed_once = bool(travel)
        hints = [x for k, x, _ in rows if k.startswith("~" + prefix) and match(k[1:])]
        if hints and snapshot != last and (not reversed_once or travel):
            target = min(hints, key=lambda x: abs(center[0] - x))
            direction = 1 if target < center[0] else -1
        else:
            target = None
        if snapshot == last or (travel and travel[0 if direction > 0 else 1] <= 3):
            if reversed_once:
                return
            direction *= -1
            reversed_once = True
        last = snapshot
        if rail:
            left, right = rail
            span = right - left
            if span < 50:
                return
            center = ((left + right) // 2, center[1])
            distance = (
                min(span * 0.88, abs(center[0] - target))
                if target is not None
                else span * 0.8
            )
        else:
            distance = frame.width * fallback
        if travel:
            distance = min(distance, travel[0 if direction > 0 else 1])
        if distance <= 3:
            return
        # A very short move may be interpreted as selecting a food or seed.
        distance = max(round(frame.width * 0.045), round(distance))
        if rail:
            # Anchor the press to a visible cell, keeping the endpoint inside
            # the game. Once the drag is captured it may cross viewport edges.
            desired = center[0] - direction * distance / 2
            starts = [
                x
                for _, x in tiles
                if 0.03 * frame.width < x + direction * distance < 0.97 * frame.width
            ]
            if starts:
                start = min(starts, key=lambda x: abs(x - desired))
                center = (start + direction * distance / 2, center[1])
        ui.v.driver.drag_list(frame, center, direction * distance, horizontal=True)
