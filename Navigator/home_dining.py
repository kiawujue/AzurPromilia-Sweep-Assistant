"""Food values from the game's FoodTpl. Displayed buffs are applied separately."""

from recovery import clock as time

import home_strip
from home_cooking import GRADES
from home_inventory import spendable

FOODS = {
    "红果": (306000, 1),
    "清月果": (306001, 1),
    "苦阳果": (306002, 1),
    "桃荔子": (306003, 1),
    "汁石": (306004, 1),
    "斑红菇": (306006, 1),
    "鹰咬豆": (306012, 1),
    "曼德龙草": (307000, 2),
    "水霖花": (307001, 2),
    "余烬菇": (307002, 2),
    "空之莲": (307003, 2),
    "霜狼茅": (307004, 2),
    "震雷果": (307005, 2),
    "喵须草": (307006, 2),
    "夜明菇": (307007, 2),
    "薰影草": (307008, 2),
    "强效的曼德龙草": (307009, 4),
    "强效的水霖花": (307010, 4),
    "强效的余烬菇": (307011, 4),
    "强效的空之莲": (307012, 4),
    "强效的霜狼茅": (307013, 4),
    "强效的震雷果": (307014, 4),
    "强效的喵须草": (307015, 4),
    "强效的夜明菇": (307016, 4),
    "强效的薰影草": (307017, 4),
    "雾荧蕈": (602001, 1),
    "赤化汁石": (602002, 1),
    "晶幽莓": (602003, 1),
    "普通金麦面包": (9000101, 34),
    "优质金麦面包": (9000102, 53),
    "卓越金麦面包": (9000103, 68),
    "完美金麦面包": (9000104, 87),
    "臻品金麦面包": (9000105, 100),
    "普通玉米煎饼": (9000201, 23),
    "优质玉米煎饼": (9000202, 30),
    "卓越玉米煎饼": (9000203, 38),
    "完美玉米煎饼": (9000204, 49),
    "臻品玉米煎饼": (9000205, 60),
    "普通惊奇爆谷": (9000301, 15),
    "优质惊奇爆谷": (9000302, 19),
    "卓越惊奇爆谷": (9000303, 23),
    "完美惊奇爆谷": (9000304, 30),
    "臻品惊奇爆谷": (9000305, 38),
    "普通禽肉卷饼": (9000401, 14),
    "优质禽肉卷饼": (9000402, 16),
    "卓越禽肉卷饼": (9000403, 19),
    "完美禽肉卷饼": (9000404, 24),
    "臻品禽肉卷饼": (9000405, 29),
    "普通大块头炭烤肉": (9000601, 17),
    "优质大块头炭烤肉": (9000602, 19),
    "卓越大块头炭烤肉": (9000603, 22),
    "完美大块头炭烤肉": (9000604, 27),
    "臻品大块头炭烤肉": (9000605, 32),
    "普通卷卷蛋饼": (9000701, 35),
    "优质卷卷蛋饼": (9000702, 54),
    "卓越卷卷蛋饼": (9000703, 69),
    "完美卷卷蛋饼": (9000704, 88),
    "臻品卷卷蛋饼": (9000705, 100),
    "普通奶香薯泥": (9001001, 92),
    "优质奶香薯泥": (9001002, 100),
    "卓越奶香薯泥": (9001003, 100),
    "完美奶香薯泥": (9001004, 100),
    "臻品奶香薯泥": (9001005, 100),
    "普通红茄汁": (9001101, 100),
    "优质红茄汁": (9001102, 100),
    "卓越红茄汁": (9001103, 100),
    "完美红茄汁": (9001104, 100),
    "臻品红茄汁": (9001105, 100),
    "普通茄红肉丸": (9001201, 100),
    "优质茄红肉丸": (9001202, 100),
    "卓越茄红肉丸": (9001203, 100),
    "完美茄红肉丸": (9001204, 100),
    "臻品茄红肉丸": (9001205, 100),
    "普通暖洋洋炖菜": (9001401, 100),
    "优质暖洋洋炖菜": (9001402, 100),
    "卓越暖洋洋炖菜": (9001403, 100),
    "完美暖洋洋炖菜": (9001404, 100),
    "臻品暖洋洋炖菜": (9001405, 100),
    "普通红烩肉排": (9001501, 97),
    "优质红烩肉排": (9001502, 100),
    "卓越红烩肉排": (9001503, 100),
    "完美红烩肉排": (9001504, 100),
    "臻品红烩肉排": (9001505, 100),
    "普通新月炖肉": (9001601, 97),
    "优质新月炖肉": (9001602, 100),
    "卓越新月炖肉": (9001603, 100),
    "完美新月炖肉": (9001604, 100),
    "臻品新月炖肉": (9001605, 100),
    "普通狼牙月薯": (9001701, 88),
    "优质狼牙月薯": (9001702, 100),
    "卓越狼牙月薯": (9001703, 100),
    "完美狼牙月薯": (9001704, 100),
    "臻品狼牙月薯": (9001705, 100),
    "普通夏露露风味烤串": (9001801, 75),
    "优质夏露露风味烤串": (9001802, 86),
    "卓越夏露露风味烤串": (9001803, 100),
    "完美夏露露风味烤串": (9001804, 100),
    "臻品夏露露风味烤串": (9001805, 100),
    "普通甘味酱菜": (9002101, 24),
    "优质甘味酱菜": (9002102, 27),
    "卓越甘味酱菜": (9002103, 35),
    "完美甘味酱菜": (9002104, 46),
    "臻品甘味酱菜": (9002105, 57),
    "普通浓郁茄汁烩面": (9002401, 100),
    "优质浓郁茄汁烩面": (9002402, 100),
    "卓越浓郁茄汁烩面": (9002403, 100),
    "完美浓郁茄汁烩面": (9002404, 100),
    "臻品浓郁茄汁烩面": (9002405, 100),
    "普通红萝排骨汤": (9002501, 22),
    "优质红萝排骨汤": (9002502, 25),
    "卓越红萝排骨汤": (9002503, 30),
    "完美红萝排骨汤": (9002504, 37),
    "臻品红萝排骨汤": (9002505, 45),
    "普通金麦腿扒千层": (9002601, 100),
    "优质金麦腿扒千层": (9002602, 100),
    "卓越金麦腿扒千层": (9002603, 100),
    "完美金麦腿扒千层": (9002604, 100),
    "臻品金麦腿扒千层": (9002605, 100),
    "普通蛋烧满味": (9002701, 76),
    "优质蛋烧满味": (9002702, 94),
    "卓越蛋烧满味": (9002703, 100),
    "完美蛋烧满味": (9002704, 100),
    "臻品蛋烧满味": (9002705, 100),
    "普通小份波波饼": (9002901, 50),
    "优质小份波波饼": (9002902, 75),
    "卓越小份波波饼": (9002903, 100),
    "完美小份波波饼": (9002904, 100),
    "臻品小份波波饼": (9002905, 100),
    "普通清爽沙拉": (9003001, 31),
    "优质清爽沙拉": (9003002, 39),
    "卓越清爽沙拉": (9003003, 46),
    "完美清爽沙拉": (9003004, 61),
    "臻品清爽沙拉": (9003005, 76),
    "普通风拂麦田": (9003101, 94),
    "优质风拂麦田": (9003102, 100),
    "卓越风拂麦田": (9003103, 100),
    "完美风拂麦田": (9003104, 100),
    "臻品风拂麦田": (9003105, 100),
    "普通丰获恩典": (9003201, 100),
    "优质丰获恩典": (9003202, 100),
    "卓越丰获恩典": (9003203, 100),
    "完美丰获恩典": (9003204, 100),
    "臻品丰获恩典": (9003205, 100),
    "普通南瓜杰克蛋糕": (9003301, 75),
    "优质南瓜杰克蛋糕": (9003302, 95),
    "卓越南瓜杰克蛋糕": (9003303, 100),
    "完美南瓜杰克蛋糕": (9003304, 100),
    "臻品南瓜杰克蛋糕": (9003305, 100),
    "普通浮浮云朵糖": (9003401, 41),
    "优质浮浮云朵糖": (9003402, 49),
    "卓越浮浮云朵糖": (9003403, 61),
    "完美浮浮云朵糖": (9003404, 81),
    "臻品浮浮云朵糖": (9003405, 100),
    "普通秋日田园派": (9003501, 75),
    "优质秋日田园派": (9003502, 100),
    "卓越秋日田园派": (9003503, 100),
    "完美秋日田园派": (9003504, 100),
    "臻品秋日田园派": (9003505, 100),
    "普通圆滚滚南瓜包": (9003601, 92),
    "优质圆滚滚南瓜包": (9003602, 100),
    "卓越圆滚滚南瓜包": (9003603, 100),
    "完美圆滚滚南瓜包": (9003604, 100),
    "臻品圆滚滚南瓜包": (9003605, 100),
    "普通双色派派糖": (9003901, 96),
    "优质双色派派糖": (9003902, 100),
    "卓越双色派派糖": (9003903, 100),
    "完美双色派派糖": (9003904, 100),
    "臻品双色派派糖": (9003905, 100),
    "璐璐卡爱心药膳(改)": (9004001, 4),
    "普通璐璐卡营养餐": (9004101, 13),
    "优质璐璐卡营养餐": (9004102, 14),
    "卓越璐璐卡营养餐": (9004103, 17),
    "完美璐璐卡营养餐": (9004104, 20),
    "臻品璐璐卡营养餐": (9004105, 24),
    "普通星临者素肉丸": (9004201, 23),
    "优质星临者素肉丸": (9004202, 27),
    "卓越星临者素肉丸": (9004203, 34),
    "完美星临者素肉丸": (9004204, 45),
    "臻品星临者素肉丸": (9004205, 57),
    "普通红茄蜜": (9004301, 21),
    "优质红茄蜜": (9004302, 25),
    "卓越红茄蜜": (9004303, 31),
    "完美红茄蜜": (9004304, 41),
    "臻品红茄蜜": (9004305, 51),
    "金红蜜语": (9004501, 10),
    "普通汁汁炖肉": (9004601, 77),
    "优质汁汁炖肉": (9004602, 89),
    "卓越汁汁炖肉": (9004603, 100),
    "完美汁汁炖肉": (9004604, 100),
    "臻品汁汁炖肉": (9004605, 100),
    "飞燕舒芙蕾": (9004801, 9),
    "普通派派酥": (9004901, 80),
    "优质派派酥": (9004902, 100),
    "卓越派派酥": (9004903, 100),
    "完美派派酥": (9004904, 100),
    "臻品派派酥": (9004905, 100),
    "普通珍珠薯泥": (9005101, 100),
    "优质珍珠薯泥": (9005102, 100),
    "卓越珍珠薯泥": (9005103, 100),
    "完美珍珠薯泥": (9005104, 100),
    "臻品珍珠薯泥": (9005105, 100),
    "普通跑得快": (9005301, 75),
    "优质跑得快": (9005302, 86),
    "卓越跑得快": (9005303, 100),
    "完美跑得快": (9005304, 100),
    "臻品跑得快": (9005305, 100),
    "普通蜜汁新月薯": (9005501, 21),
    "优质蜜汁新月薯": (9005502, 26),
    "卓越蜜汁新月薯": (9005503, 31),
    "完美蜜汁新月薯": (9005504, 41),
    "臻品蜜汁新月薯": (9005505, 51),
    "三花露": (9005601, 30),
    "普通隔夜金麦": (9005701, 40),
    "优质隔夜金麦": (9005702, 49),
    "卓越隔夜金麦": (9005703, 62),
    "完美隔夜金麦": (9005704, 82),
    "臻品隔夜金麦": (9005705, 100),
    "普通火辣辣辣红果": (9005801, 85),
    "优质火辣辣辣红果": (9005802, 99),
    "卓越火辣辣辣红果": (9005803, 100),
    "完美火辣辣辣红果": (9005804, 100),
    "臻品火辣辣辣红果": (9005805, 100),
    "普通谷仓满溢": (9006001, 75),
    "优质谷仓满溢": (9006002, 93),
    "卓越谷仓满溢": (9006003, 100),
    "完美谷仓满溢": (9006004, 100),
    "臻品谷仓满溢": (9006005, 100),
    "滋滋盐焗肉": (9006201, 32),
    "普通友爱团子": (9006301, 6),
    "优质友爱团子": (9006302, 9),
    "卓越友爱团子": (9006303, 11),
    "完美友爱团子": (9006304, 14),
    "臻品友爱团子": (9006305, 16),
    "普通幸运甜糕": (9006401, 79),
    "优质幸运甜糕": (9006402, 100),
    "卓越幸运甜糕": (9006403, 100),
    "完美幸运甜糕": (9006404, 100),
    "臻品幸运甜糕": (9006405, 100),
    "普通红茄烘蛋": (9006701, 80),
    "优质红茄烘蛋": (9006702, 95),
    "卓越红茄烘蛋": (9006703, 100),
    "完美红茄烘蛋": (9006704, 100),
    "臻品红茄烘蛋": (9006705, 100),
    "普通蜂蜜松饼": (9007401, 32),
    "优质蜂蜜松饼": (9007402, 47),
    "卓越蜂蜜松饼": (9007403, 60),
    "完美蜂蜜松饼": (9007404, 75),
    "臻品蜂蜜松饼": (9007405, 88),
    "普通金麦奶早餐": (9007501, 28),
    "优质金麦奶早餐": (9007502, 35),
    "卓越金麦奶早餐": (9007503, 42),
    "完美金麦奶早餐": (9007504, 54),
    "臻品金麦奶早餐": (9007505, 67),
}
CAKE = 9102001
NAME = "普通小份波波饼"
WHEAT = "普通金麦"
TABLE = "pageSatiety"
# This home's table displays +55 for the base 50-point biscuit.
CAKE_SCORE = 55


GROUPS = {}
FAMILY = {}
for name in FOODS:
    title = name[2:] if name[:2] in GRADES else name.removeprefix("强效的")
    FAMILY[name] = title
    GROUPS.setdefault(title, []).append(name)


def settings(data):
    d = data if isinstance(data, dict) else {}
    selected = d.get("foods", [])
    threshold = d.get("below")
    foods = []
    grades = {}
    # Migrate former per-quality selections without enabling other qualities.
    if isinstance(selected, list):
        for name in selected:
            if not isinstance(name, str):
                continue
            title = FAMILY.get(name, name)
            if title not in GROUPS:
                continue
            if title not in foods:
                foods.append(title)
            if (
                name in GROUPS[title]
                and len(GROUPS[title]) > 1
                and name not in grades.setdefault(title, [])
            ):
                grades[title].append(name)
    raw_grades = d.get("grades", {})
    if isinstance(raw_grades, dict):
        for title, names in raw_grades.items():
            if title in GROUPS and isinstance(names, list):
                grades[title] = [n for n in GROUPS[title] if n in names]
    # Base herbs share their group name. Persist both defaults for new selections
    # so old base-only selections remain distinguishable on reload.
    for title, variants in GROUPS.items():
        if title in variants and len(variants) > 1:
            grades.setdefault(title, variants.copy())
    raw = d.get("ranks", {})
    ranks = {}
    if isinstance(raw, dict):
        for name, rank in raw.items():
            title = FAMILY.get(name, name)
            if title in GROUPS and type(rank) is int and 1 <= rank <= len(FOODS):
                ranks[title] = min(rank, ranks.get(title, rank))
    if "ranks" not in d:
        ranks = {n: i for i, n in enumerate(foods, 1)}
    elif len(set(ranks.values())) != len(ranks):
        ranks = {n: i for i, n in enumerate(sorted(ranks, key=ranks.get), 1)}
    return {
        "enabled": d.get("enabled") is True,
        "bake": d.get("bake") is True,
        "below": threshold
        if type(threshold) is int and 0 <= threshold <= 9999999
        else 20000,
        "foods": sorted(foods, key=lambda n: ranks.get(n, len(FOODS) + 1)),
        "ranks": ranks,
        "grades": grades,
    }


def allowed(rule, title):
    return rule.get("grades", {}).get(title, GROUPS[title])


def target(rule, capacity):
    return min(rule["below"], capacity) if rule["enabled"] else 0


def cake_job(rule, inv, level, capacity, score, gates=None):
    if not rule["bake"] or NAME not in allowed(rule, FAMILY[NAME]):
        return
    projected = level + score * (
        inv.pending[NAME] + inv.in_progress[NAME] + inv.bag[NAME]
    )
    if projected >= target(rule, capacity):
        return
    count = min(100, spendable(inv.bag, gates or {}, WHEAT, 4) // 4)
    if count:
        for n in inv.buildings.get("烹饪锅", []):
            if inv.free_slots(n):
                return n, count


def levels(rows):
    current = next(
        (int(k[6:]) for k, _, _ in rows if k.startswith("@level") and k[6:].isdigit()),
        None,
    )
    cap = next(
        (int(k[4:]) for k, _, _ in rows if k.startswith("@cap") and k[4:].isdigit()),
        None,
    )
    if current is not None and cap and 0 <= current <= cap:
        return current, cap


def candidates(rule, inv):
    foods = []
    for title in sorted(
        rule["foods"], key=lambda n: rule["ranks"].get(n, len(FOODS) + 1)
    ):
        foods.extend(n for n in GROUPS[title] if n in allowed(rule, title))
    if rule["bake"] and NAME not in foods and NAME in allowed(rule, FAMILY[NAME]):
        foods.append(NAME)
    return [name for name in foods if inv.bag[name] > 0]


def refill(ui, rule, inv):
    from home_idle import CENTER, button

    v = ui.v
    if inv.satiety is not None:
        level, cap = inv.satiety
        if level >= target(rule, cap) or not candidates(rule, inv):
            v.log(f"餐桌 · 饱食度 {level}/{cap}，无需进入餐桌")
            return inv, inv.satiety
    ui.tap(CENTER, "@table")
    ignored = set()
    for _ in range(len(rule["foods"]) + 2):
        v.driver.deadline = time.monotonic() + 95
        f, rows = v.observe(lambda t, r: t == TABLE and levels(r) is not None)
        level, cap = levels(rows)
        v.log(f"餐桌 · 饱食度 {level}/{cap}")
        if level >= target(rule, cap):
            break
        choices = [n for n in candidates(rule, inv) if n not in ignored]
        if not choices:
            if rule["bake"] and inv.bag[WHEAT] < 4:
                v.log(f"餐桌 · 无可补充食物，普通金麦 {inv.bag[WHEAT]}/4，跳过补做")
            break
        name = choices[0]
        key = "@food" + str(FOODS[name][0])
        for f, rows in home_strip.scan(ui, TABLE, "@foodList", key.__eq__):
            point = button(rows, key)
            if point:
                break
        ignored.add(name)
        if not point:
            v.log(f"餐桌 · 未识别到可用的{name}，跳过")
            continue
        if not levels(rows) or levels(rows)[0] >= target(rule, levels(rows)[1]):
            break
        v.click(f, point)
        after = v.stock()
        v.log(f"餐桌 · {name} 放入 {inv.bag[name] - after.bag[name]} 个")
        inv = after
    ui.close_page(TABLE, CENTER)
    v.hub()
    return inv, (level, cap)
