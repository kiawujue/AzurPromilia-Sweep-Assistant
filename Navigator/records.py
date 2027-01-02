"""Per-world observations and location hints. Hints never authorize a throw."""

import json
import math
import time

from model import RARITY_ORDER, WORLDS, Frame, alive, refresh_text


def _valid_id(value):
    return type(value) is int and value > 0


def _valid_codes(codes, mask):
    return isinstance(codes, str) and len(codes) == len(mask) and not set(codes) - set("012345?")


def _valid_row(row, now):
    # Old records end at xyz. A missing rarity must never mean "normal".
    if not isinstance(row, list) or len(row) not in (5, 6):
        return False
    when, gid, mask, src, xyz = row[:5]
    if (
        not _valid_id(when)
        or when > now
        or not _valid_id(gid)
        or not isinstance(mask, str)
        or not mask
        or set(mask) - {"0", "1"}
        or src not in ("L", "C")
        or not isinstance(xyz, list)
        or len(xyz) not in (0, 3)
        or (len(row) == 6 and row[5] != "" and not _valid_codes(row[5], mask))
    ):
        return False
    try:
        return all(type(v) in (int, float) and math.isfinite(v) for v in xyz)
    except OverflowError:
        return False


def _records(entries):
    now = int(time.time())
    for key, row in entries.items():
        try:
            world, obj = map(int, key.split("/"))
        except (ValueError, TypeError, AttributeError):
            continue
        if world in WORLDS and obj > 0 and key == f"{world}/{obj}" and _valid_row(row, now):
            yield world, obj, row


def _frame(world):
    return Frame(0, world, 0, 0, 0, 0, 0, "play", groups_ready=True)


def _add(frame, obj, row):
    _, gid, mask, src, xyz = row[:5]
    frame.groups[obj] = gid, mask, src
    if xyz:
        frame.born[obj] = tuple(xyz)
    if len(row) == 6 and row[5]:
        frame.rarities[obj] = row[5]


def special_hints(previous, frame):
    """Remember locations across partial radar reads. Never modify actor data."""
    hints = previous.copy()
    for obj, detail in frame.markers.items():
        if detail or obj not in hints:
            hints[obj] = detail
    for obj, row in frame.groups.items():
        codes = frame.rarities.get(obj, "")
        if obj not in hints and (not isinstance(codes, str) or not codes.strip("0?")):
            continue
        if not _valid_id(obj) or not isinstance(row, (tuple, list)) or len(row) != 3:
            continue
        gid, mask, source = row
        if not _valid_id(gid) or not isinstance(mask, str) or source not in ("C", "L"):
            continue
        detail = hints.get(obj)
        if not mask.strip("0") or (detail and (
            detail[0] != gid or detail[1] >= len(mask) or mask[detail[1]] == "0"
        )):
            hints.pop(obj, None)
        if not _valid_codes(codes, mask):
            continue
        rare = [(gid, i, int(c)) for i, c in enumerate(codes) if mask[i] == "1" and c in "12345"]
        if rare:
            hints[obj] = max(rare, key=lambda item: RARITY_ORDER.index(item[2]))
        elif source == "L" and "?" not in mask and all(
            bit == "0" or code == "0" for bit, code in zip(mask, codes)
        ):
            hints.pop(obj, None)
    # Nearby actors can report their rarity one scan before the group row.
    for entity, code in frame.local_rarities.items():
        slot = frame.foes.get(entity)
        if slot and code in range(1, 6):
            obj, gid, index = slot
            row = frame.groups.get(obj)
            if row and row[0] == gid and 0 <= index < len(row[1]) and row[1][index] == "1":
                hints[obj] = (gid, index, code)
    return hints


def saved_hints(data):
    result = {}
    if isinstance(data, dict):
        for key, value in data.items():
            try:
                world, obj = map(int, key.split("/"))
            except (TypeError, ValueError, AttributeError):
                continue
            if world not in WORLDS or obj <= 0:
                continue
            if value is None:
                result.setdefault(world, {})[obj] = None
            elif (isinstance(value, list) and len(value) == 3 and _valid_id(value[0])
                  and type(value[1]) is int and value[1] >= 0 and _valid_id(value[2]) and value[2] <= 5):
                result.setdefault(world, {})[obj] = tuple(value)
    return result


class SpecialRoutes:
    """Carry one schedule segment's discoveries across short-lived workers."""

    def __init__(self, path=None, revision=None):
        self.path, self.revision = path, revision
        self.hints = {}
        self.last = None
        if path and path.is_file():
            try:
                data = json.loads(path.read_text("utf8"))
            except (OSError, ValueError):
                return
            if isinstance(data, dict) and data.get("round") == revision:
                self.hints = saved_hints(data.get("markers"))

    def observe(self, frame):
        if (frame.mode != "play" or frame.world not in WORLDS or frame.scene not in (0, frame.world)
                or not frame.groups_ready):
            return
        sample = (frame.world, frame.group_start or frame.seq, frame.markers,
                  {e: (frame.foes.get(e), code) for e, code in frame.local_rarities.items() if code})
        if self.last == sample:
            return
        self.last = sample
        old = self.hints.get(frame.world, {})
        current = special_hints(old, frame)
        if current == old:
            return
        self.hints[frame.world] = current
        if self.path:
            from sharing import write_json
            rows = {f"{w}/{obj}": detail for w, hints in self.hints.items() for obj, detail in hints.items()}
            write_json(self.path, {"round": self.revision, "markers": rows})
        return current.keys() - old.keys()


class LiveRarities:
    """Keep live evidence separate from sparse history and from automation frames."""

    def __init__(self):
        self._rows = {}
        self._world = self._motion_ms = None
        self._seq = 0

    def begin(self, frame):
        # Opening the map suspends observations. Changing worlds or restarting
        # the game/reader ends our ability to follow a member's lifetime.
        if (
            frame.world != self._world
            or frame.seq < self._seq
            or (
                frame.motion_ms is not None
                and self._motion_ms is not None
                and frame.motion_ms < self._motion_ms
            )
        ):
            self._rows.clear()
            self._motion_ms = None
        self._world, self._seq = frame.world, frame.seq
        if frame.motion_ms is not None:
            self._motion_ms = frame.motion_ms

    def resolve(self, obj, gid, mask, source, xyz, codes):
        previous = self._rows.get(obj)
        if not previous and (source != "L" or not codes.strip("0?")):
            return codes
        known = {}
        if previous and previous[:3] == (gid, xyz, len(mask)):
            known = previous[3]
        result = list(codes or "?" * len(mask))
        for slot, bit in enumerate(mask):
            code = result[slot]
            if bit != "1":
                known.pop(slot, None)
            elif source == "L" and code != "?":
                if code == "0":
                    known.pop(slot, None)
                else:
                    known[slot] = code
            elif source == "C" and slot in known:
                # A distant group may report all zeros after the actors unload.
                # A conflicting positive reading ends this slot's exemption.
                if code in "0?":
                    result[slot] = known[slot]
                elif code != known[slot]:
                    known.pop(slot)
        if known:
            self._rows[obj] = gid, xyz, len(mask), known
        else:
            self._rows.pop(obj, None)
        return "".join(result) if codes or (source == "C" and known) else ""


class History:
    def __init__(self, path=None):
        self.path = path
        self._live = LiveRarities()
        self.entries = {}
        self.hints = {}
        self.saved = 0
        self.changed = False
        self.error = ""
        if path and path.exists():
            try:
                data = json.loads(path.read_text("utf8"))
                if not isinstance(data, dict):
                    raise TypeError("刷新记录格式无效")
                self.hints = saved_hints(data.get("special_markers"))
                self.entries = {f"{world}/{obj}": row for world, obj, row in _records(data)}
            except (OSError, ValueError, TypeError):
                self.error = "上次刷新记录读取失败"

    def frames(self) -> dict[int, Frame]:
        """Display-only observations, with no player, camera or combat data."""
        result = {}
        for world, obj, row in _records(self.entries):
            if world not in result:
                result[world] = _frame(world)
            _add(result[world], obj, row)
        for world, frame in result.items():
            frame.markers = special_hints({}, frame) | self.hints.get(world, {})
        return result

    def stamp(self, world, obj):
        if not _valid_id(world) or world not in WORLDS or not _valid_id(obj):
            return ""
        row = self.entries.get(f"{world}/{obj}")
        if not _valid_row(row, int(time.time())):
            return ""
        try:
            return time.strftime("%m-%d %H:%M:%S", time.localtime(row[0]))
        except (ValueError, OSError, OverflowError):
            return ""

    def observe(self, f):
        if (
            not f
            or not f.groups_ready
            or not f.groups
            or f.mode != "play"
            or not _valid_id(f.seq)
            or not _valid_id(f.world)
            or f.world not in WORLDS
            or f.scene not in (0, f.world)
        ):
            return
        hints = special_hints(self.hints.get(f.world, {}), f)
        if hints != self.hints.get(f.world, {}):
            self.hints[f.world] = hints
            self.changed = True
        self._live.begin(f)
        now = int(time.time())
        for obj, state in f.groups.items():
            if not _valid_id(obj) or not isinstance(state, (tuple, list)) or len(state) != 3:
                continue
            gid, mask, src = state
            xyz = f.born.get(obj, ())
            if not isinstance(xyz, (tuple, list)):
                continue
            row = [now, gid, mask, src, list(xyz)]
            if not _valid_row(row, now):
                continue
            key = f"{f.world}/{obj}"
            old = self.entries.get(key)
            codes = f.rarities.get(obj, "")
            if not _valid_codes(codes, mask):
                codes = ""
            codes = self._live.resolve(obj, gid, mask, src, tuple(xyz), codes)
            if old and len(old) == 6 and old[1:3] == row[1:3] and old[4] == row[4]:
                # Live and synced sources can alternate for the same members.
                if not codes:
                    codes = old[5]
                elif old[5] and "?" in codes:
                    codes = "".join(a if a != "?" else b for a, b in zip(codes, old[5]))
            row.append(codes)
            if not old or old[1:] != row[1:]:
                self.changed = True
            self.entries[key] = row
        if self.changed or now - self.saved >= 60:
            self.flush()

    def flush(self):
        if self.path and self.entries:
            try:
                tmp = self.path.with_suffix(".tmp")
                hints = {f"{w}/{obj}": v for w, rows in self.hints.items() for obj, v in rows.items()}
                data = self.entries | {"special_markers": hints} if hints else self.entries
                tmp.write_text(json.dumps(data, separators=(",", ":")), "utf8")
                tmp.replace(self.path)
                self.error = ""
            except OSError:
                self.error = "刷新记录暂未写入磁盘"
        self.saved = int(time.time())
        self.changed = False

    def previous(self, s):
        stamp = self.stamp(s.world, s.object_id)
        if not stamp:
            return ""
        try:
            frame = _frame(s.world)
            _add(frame, s.object_id, self.entries[f"{s.world}/{s.object_id}"])
            n = alive(s, frame)
            if n is None:
                return ""
            return f"上次 {stamp}  {refresh_text(s, frame)}  {n}/{len(s.sites)}"
        except (TypeError, ValueError, IndexError, OverflowError, OSError):
            return ""
