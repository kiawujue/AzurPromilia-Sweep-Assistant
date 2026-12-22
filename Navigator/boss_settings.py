"""Global boss avoidance and a separate boss inclusion choice per sweep target."""

import json
from copy import copy
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile

import boss_avoid
import region_bosses
from model import WORLDS


def has_boss(world, pet):
    """Show the option for every form of a family with a boss on this map."""
    return any(
        boss.world == world and boss_avoid.same_family(boss, pet)
        for boss in region_bosses.REGION_BOSSES.values()
    )


@dataclass(frozen=True)
class Policy:
    include: bool = True
    avoid: bool = False

    def __post_init__(self):
        if type(self.include) is not bool or type(self.avoid) is not bool:
            raise ValueError("BOSS 选项必须是开关值")

    def blocked(self, spot, pet=None):
        # A shared encounter can contain a different family than the active sweep.
        target = spot.pet if pet is None else pet
        boss = region_bosses.boss_for(spot)
        if boss and (not self.include or (self.avoid and not boss_avoid.same_family(boss, target))):
            return True
        return self.avoid and boss_avoid.unsafe(spot, target if self.include else None)


def _key(world, mode, pet):
    if (
        type(world) is not int
        or world not in WORLDS
        or type(mode) is not int
        or mode not in (0, 3)  # Name and family. Older modes 1 and 2 are retired.
        or type(pet) is not int
        or pet <= 0
    ):
        raise ValueError("请先选择地图和奇波")
    return f"{world}/{mode}/{pet}"


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("重复的 BOSS 设置")
    return data


class Settings:
    def __init__(self, path):
        self.path = Path(path)
        self.default, self._items = self._read()

    def _read(self):
        try:
            data = json.loads(self.path.read_text("utf-8-sig"), object_pairs_hook=_unique)
            if type(data) is bool:
                # Retain the former global choice for every unmodified target.
                return Policy(not data, data), {}
            if (
                not isinstance(data, dict)
                or set(data) != {"schema", "default_include", "avoid", "items"}
                or type(data["schema"]) is not int
                or data["schema"] != 1
                or not isinstance(data["items"], dict)
            ):
                raise ValueError("不支持的 BOSS 设置格式")
            items = {}
            for key, value in data["items"].items():
                world, mode, pet = map(int, key.split("/"))
                if _key(world, mode, pet) != key or type(value) is not bool:
                    raise ValueError("无效的 BOSS 设置目标")
                items[key] = value
            return Policy(data["default_include"], data["avoid"]), items
        except FileNotFoundError:
            return Policy(), {}
        except (TypeError, ValueError) as exc:
            raise ValueError(f"BOSS 设置无效，请检查 {self.path.name}") from exc

    @property
    def avoid(self):
        return self.default.avoid

    def with_avoidance(self, enabled):
        """Preview a global change without touching the active settings or disk."""
        preview = copy(self)
        preview.default = replace(self.default, avoid=enabled)
        preview._items = self._items.copy()
        return preview

    def get(self, world, mode, pet):
        include = self._items.get(_key(world, mode, pet), self.default.include)
        return Policy(include, self.avoid)

    def set_avoidance(self, enabled):
        default, items = self._read()
        self._save(replace(default, avoid=enabled), items)

    def set(self, world, mode, pet, policy):
        key = _key(world, mode, pet)
        if type(policy) is not Policy:
            raise ValueError("请检查 BOSS 选项")
        # Reload before changing one entry. Refuse to overwrite a damaged file.
        default, items = self._read()
        default = replace(default, avoid=policy.avoid)
        if policy.include == default.include:
            items.pop(key, None)
        else:
            items[key] = policy.include
        self._save(default, items)

    def _save(self, default, items):
        data = {
            "schema": 1,
            "default_include": default.include,
            "avoid": default.avoid,
            "items": items,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        pending = None
        try:
            with NamedTemporaryFile(
                "w", encoding="utf8", dir=self.path.parent, suffix=".tmp", delete=False
            ) as temp:
                pending = Path(temp.name)
                json.dump(data, temp, indent=2)
            pending.replace(self.path)
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)
        self.default, self._items = default, items
