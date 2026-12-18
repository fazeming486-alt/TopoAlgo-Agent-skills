"""Skyline packing. Keep stages on legal shelves around all hard sheet obstacles."""

from itertools import permutations

from layout import intersects
from orthogonal import grow, tick, up


def adaptive_partition(spec, choices):
    x, y, X, Y = spec["intent"]["sheet"]
    gap = 10
    margin = 15 if spec["intent"].get("frameStyle") else 20
    left = up(x + margin)
    top = tick(Y - margin)
    right = X - margin
    bottom = y + margin
    obstacles = [grow(b, gap) for b in spec["intent"]["keepouts"]]
    order = tuple(choices)
    # Retain stage dependencies, try multiple priorities for filling cavities.
    orders = [order, tuple(sorted(order, key=lambda z: -choices[z]["w"] * choices[z]["h"]))]
    if len(order) <= 5:
        orders += list(permutations(order))
    out = {}
    for seq in dict.fromkeys(orders):
        boxes = {}
        penalty = 0
        for z in seq:
            w, h = choices[z]["w"], choices[z]["h"]
            options = []
            for l in {left, *[t[2] + gap for t in boxes.values()], *[up(t[2]) for t in obstacles]}:
                if l + w > right:
                    continue
                for v in {top, *[t[1] - gap for t in boxes.values()], *[tick(t[1]) for t in obstacles]}:
                    rect = [l, v - h, l + w, v]
                    if (
                        v - h < bottom
                        or any(intersects(rect, t, -0.1) for t in obstacles)
                        or any(intersects(rect, t, 9.9) for t in boxes.values())
                    ):
                        continue
                    options.append((-v, l, rect))
            if not options:
                break
            boxes[z] = min(options)[2]
        else:
            # Extend each shelf to its neighbours while respecting title strips.
            for key, b in boxes.items():
                b[2] = min(
                    [right]
                    + [t[0] - gap for t in boxes.values() if t[0] > b[2] and t[1] < b[3] and t[3] > b[1]]
                    + [
                        int(t[0] // 5 * 5)
                        for t in obstacles
                        if t[0] >= b[2] and t[1] < b[3] and t[3] > b[1]
                    ]
                )
            for b in boxes.values():
                b[1] = max(
                    [bottom]
                    + [t[3] + gap for t in boxes.values() if t[3] < b[1] and t[0] < b[2] and t[2] > b[0]]
                    + [up(t[3]) for t in obstacles if t[3] <= b[1] and t[0] < b[2] and t[2] > b[0]]
                )
            view = tuple(sorted(boxes, key=lambda k: (-boxes[k][3], boxes[k][0])))
            penalty = sum(abs(order.index(z) - i) for i, z in enumerate(view))
            key = tuple(tuple(boxes[k]) for k in order)
            out[key] = (penalty, {k: boxes[k] for k in view})
    return sorted(out.values(), key=lambda p: p[0])[:6]


def content_partition(spec, choices):
    """Keep a natural frame around each function and align adjacent rows or columns."""
    from math import log

    x, y, X, Y = spec["intent"]["sheet"]
    blocks = spec["intent"]["keepouts"]
    gap = 15
    keys = list(choices)
    # Largest empty rectangles with edges on an obstacle or a page margin.
    windows = []
    for left in [x + 20] + [q[2] + gap for q in blocks]:
        for right in [X - 20] + [q[0] - gap for q in blocks]:
            if left >= right:
                continue
            for bottom in [y + 20] + [q[3] + gap for q in blocks]:
                for top in [Y - 20] + [q[1] - gap for q in blocks]:
                    if top <= bottom:
                        continue
                    win = [left, bottom, right, top]
                    if not any(intersects(win, q) for q in blocks):
                        windows.append(win)
    results = {}
    area = sum(c["w"] * c["h"] for c in choices.values())
    n = len(keys)
    for column in (False, True):
        a, b = ("h", "w") if column else ("w", "h")

        def arrangements():
            if n <= 8:
                for mask in range(1 << (n - 1)):
                    groups = [[keys[0]]]
                    for i, k in enumerate(keys[1:]):
                        if mask & (1 << i):
                            groups.append([])
                        groups[-1].append(k)
                    yield groups
            else:
                for step in range(1, min(10, n) + 1):
                    yield [keys[i : i + step] for i in range(0, n, step)]

        for groups in arrangements():
            widths = [sum(choices[k][a] for k in g) + gap * (len(g) - 1) for g in groups]
            heights = [max(choices[k][b] for k in g) for g in groups]
            A = max(widths)
            B = sum(heights) + gap * (len(groups) - 1)
            width, height = (B, A) if column else (A, B)
            eligible = [w for w in windows if w[2] - w[0] >= width and w[3] - w[1] >= height]
            if not eligible:
                continue
            l, bot, r, t = max(eligible, key=lambda w: (w[2] - w[0]) * (w[3] - w[1]))
            left = tick((l + r - width) / 2)
            top = tick((t + bot + height) / 2)
            rects = {}
            row = 0
            for g, w, h in zip(groups, widths, heights):
                space = tick((A - w) / len(g))
                cursor = 0
                for i, k in enumerate(g):
                    size = choices[k][a] + (space if i < len(g) - 1 else A - w - space * i)
                    dx, dy, W, H = (row, cursor, h, size) if column else (cursor, row, size, h)
                    rects[k] = [left + dx, top - dy - H, left + dx + W, top - dy]
                    cursor += size + gap
                row += h + gap
            waste = width * height / area
            aspect = abs(log(width / height / 1.72))
            inflation = max(
                (R - L) * (T - D) / (choices[k]["w"] * choices[k]["h"]) for k, (L, D, R, T) in rects.items()
            )
            score = waste + 0.29 * aspect + 0.35 * inflation
            results[tuple(tuple(rects[k]) for k in keys)] = (score, rects)
    return sorted(results.values(), key=lambda v: v[0])[:5]
