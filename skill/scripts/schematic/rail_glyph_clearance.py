"""Opt-in clearance for an isolated power/ground glyph's terminal stem."""
from geometry import flag_caption, flag_glyph, label_area
from layout import bounds, box, intersects, on, segments


def clearance(plan):
    wires = list(plan["wires"])
    marks = list(plan["marks"])
    bodies = [box(b) if isinstance(b, dict) else tuple(b) for b in (p["bbox"] for p in plan["parts"].values())]
    pins = {tuple(p[:2]) for p in plan["pins"].values()}
    repaired = []
    for i, mark in enumerate(marks):
        shapes = [bounds(a,b) for a,b in flag_glyph(mark)]
        if not shapes:
            continue
        name = mark["net"]
        if not any(intersects(g,bounds(a,b),1) for g in shapes for w in wires if w["net"] != name
                   for a,b in segments(w)):
            continue
        point = (mark["x"], mark["y"])
        candidates = [
            j for j,w in enumerate(wires) if w["net"] == name and not w["label"]
            and len(w["points"]) == 2 and tuple(w["points"][-1]) == point
        ]
        if len(candidates) != 1:
            continue
        j = candidates[0]
        anchor = tuple(wires[j]["points"][0])
        others = [(a,b,w["net"]) for k,w in enumerate(wires) if k != j for a,b in segments(w)]
        order = 0 if anchor[0] == point[0] else 1
        if anchor == point or not (anchor[0] == point[0] or anchor[1] == point[1]):
            continue
        # Retain any stem that carries another pin, marker, or a same-net branch.
        endpts = pins | {(m["x"],m["y"]) for k,m in enumerate(marks) if k != i}
        if any(p != anchor and on(p,anchor,point) for p in endpts):
            continue
        if any(n == name and any(p != anchor and on(p,anchor,point) for p in (a,b))
               for a,b,n in others):
            continue
        foreign = [bounds(a,b) for a,b,n in others if n != name]
        same = [(a,b) for a,b,n in others if n == name]
        labels = [label_area(w) for w in wires if w["label"]]
        markers = [flag_caption(m) for k,m in enumerate(marks) if k != i]
        markers.extend(bounds(a,b) for k,m in enumerate(marks) if k != i for a,b in flag_glyph(m))

        def shift(p, delta):
            q=list(p)
            q[order]+=delta
            return tuple(q)

        for offset in (s*x for x in range(15,86,5) for s in (-1,1)):
            knee, tip = shift(anchor,offset), shift(point,offset)
            line = [bounds(anchor,knee),bounds(knee,tip)]
            if any(intersects(r,q,1) for r in line for q in [*bodies,*foreign,*labels,*markers]):
                continue
            if any(p != anchor and (on(p,anchor,knee) or on(p,knee,tip)) for p in pins):
                continue
            if any(intersects(r,bounds(a,b)) and not on(anchor,a,b)
                   for r in line for a,b in same):
                continue
            # Even the existing anchor contact may not turn into an overlap
            # with a separate run. That would obscure a new segment.
            if any(on(anchor,a,b) and (on(knee,a,b) or on(tip,a,b)) for a,b in same):
                continue
            new={**mark,"x":tip[0],"y":tip[1]}
            glyph=[bounds(a,b) for a,b in flag_glyph(new)]+[flag_caption(new)]
            if any(intersects(g,q,2) for g in glyph for q in [*foreign,*bodies,*labels,*markers]):
                continue
            wires[j]={**wires[j],"points":[anchor,knee,tip]}
            marks[i]=new
            repaired.append((name,point,tip))
            break
    return dict(plan,wires=wires,marks=marks),repaired
