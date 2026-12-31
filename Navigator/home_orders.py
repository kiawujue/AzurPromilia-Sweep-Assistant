"""Daily board. Always identify a card by both its instance and recipe, never its position."""

from recovery import clock as time
from collections import Counter

from home_idle import CENTER, button

BOARD = "PageHomeExchangeOrder"
UNPRODUCIBLE = {303008, 303005}  # 闪硝矿、苍火黄矿


def blocked(items):
    return any(item in UNPRODUCIBLE for item, _, _ in items)


def current(inv):
    return inv.orders is not None and inv.order_end > time.time()


def action(inv, *, after_collect=False):
    if not current(inv):
        return None
    for key, items in inv.orders.items():
        if blocked(items) and inv.order_refreshes > 0:
            return "refresh", key
    stock = inv.total if after_collect else inv.bag
    for key, items in inv.orders.items():
        if (
            items
            and not blocked(items)
            and all(stock[name] >= qty for _, name, qty in items)
        ):
            return "submit", key
    return None


def shortages(inv):
    if not current(inv):
        return {}
    need = Counter()
    for items in inv.orders.values():
        if not blocked(items):
            for _, name, qty in items:
                need[name] += qty
    return need - inv.total - inv.in_progress


def process(ui, active, *, opened=False):
    """Re-read after every action, including when the game recycles a card."""
    v = ui.v
    if not opened:
        ui.back()
        ui.tap(CENTER, "@orders")
    ui.view(BOARD, "@back")
    inv = v.stock()
    if not current(inv):
        v.log("订单 · 看板数据未同步，本轮不提交")
    attempted = set()
    budget = inv.order_refreshes
    while active() and (choice := action(inv)):
        kind, key = choice
        if choice in attempted or (kind == "refresh" and budget <= 0):
            break
        attempted.add(choice)
        label = "刷新" if kind == "refresh" else "提交"
        target = "@" + kind + key
        try:
            frame, rows = v.observe(
                lambda page, r, target=target, key=key: (
                    page == BOARD and button(r, "@order" + key) and button(r, target)
                ),
                timeout=3,
            )
        except TimeoutError:
            v.log(f"订单 · 未确认 {key} 的{label}按钮，暂不操作")
            break
        if not active():
            break
        desc = "、".join(f"{name} × {qty}" for _, name, qty in inv.orders[key])
        v.click(frame, button(rows, target), delay=0.25)
        end = time.monotonic() + 5
        while True:
            inv = v.stock()
            if current(inv) and key not in inv.orders:
                break
            if time.monotonic() >= end:
                v.log(f"订单 · {label} {desc} 未确认，避免重复点击")
                break
        if not current(inv) or key in inv.orders:
            break
        if kind == "refresh":
            budget -= 1
        v.log(
            f"订单 · 已{label} {desc}，还剩 {len(inv.orders)} 单，刷新剩余 {inv.order_refreshes} 次"
        )
    if (
        current(inv)
        and not inv.order_refreshes
        and any(map(blocked, inv.orders.values()))
    ):
        v.log("订单 · 刷新次数已用完，保留含闪硝矿或苍火黄矿的订单")
    ui.close_page(BOARD, CENTER)
    v.hub()
    return v.stock()
