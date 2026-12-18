"""Opt-in topology-preserving movement of a painted rail marker's terminal stem."""
from geometry import flag_caption, flag_glyph, label_area
from layout import bounds, box, intersects, on, segments


def stroke_contacts(mark, foreign, gap=1):
    return {n for a,b,n in foreign if n != mark["net"]
            and any(intersects(bounds(a,b),bounds(c,d),gap) for c,d in flag_glyph(mark))}


def envelope_contacts(mark, foreign, gap=1):
    strokes = flag_glyph(mark)
    if not strokes:
        return set()
    points = [p for stroke in strokes for p in stroke]
    envelope = (min(p[0] for p in points), min(p[1] for p in points),
                max(p[0] for p in points), max(p[1] for p in points))
    return {n for a,b,n in foreign if n != mark["net"] and intersects(envelope,bounds(a,b),gap)}


def dist(a,b):
    return abs(a[0]-b[0])+abs(a[1]-b[1])


def qualify(plan, marks, wires, i):
    """A mark must have one exclusive end segment. Shared conductors never move."""
    from audit import islands
    m = marks[i]
    pt = (m["x"],m["y"])
    foreign = [(a,b,w["net"]) for w in wires if w["net"] != m["net"] for a,b in segments(w)]
    hits = stroke_contacts(m,foreign)
    if not hits:
        return None
    touching = [(j,w) for j,w in enumerate(wires)
                if any(on(pt,a,b) for a,b in segments(w))]
    if len(touching)!=1:
        return None
    j,w = touching[0]
    if w["net"]!=m["net"] or w["label"] or len(w["points"])!=2:
        return None
    a,b = map(tuple,w["points"])
    if pt not in (a,b):
        return None
    anchor = b if a==pt else a
    blockers = {tuple(p[:2]) for p in plan["pins"].values()}
    blockers.update((v["x"],v["y"]) for k,v in enumerate(marks) if k!=i)
    other = [(a,b,v["net"]) for k,v in enumerate(wires) if k!=j for a,b in segments(v)]
    if (any(q!=anchor and on(q,anchor,pt) for q in blockers)
        or any(any(q!=anchor and on(q,anchor,pt) for q in (a,b)) for a,b,_ in other)):
        return None
    home = [(a,b) for a,b,n in other if n==m["net"]]
    roots,_ = islands(home)
    attached = {r for (a,b),r in zip(home,roots) if on(anchor,a,b)}
    # The only retained conductive piece can be a symbol pin at the anchor.
    targets = {anchor}
    for (a,b),r in zip(home,roots):
        if r not in attached:
            continue
        axis = 0 if a[1] == b[1] else 1
        lo,hi = sorted((a[axis], b[axis]))
        for t in {lo,hi,*range(int(lo//5+1)*5,int(hi)+1,5)}:
            q=(t,a[1]) if axis==0 else (a[0],t)
            if dist(anchor,q)<=55:
                targets.add(q)
    return j, w, pt, anchor, sorted(targets), blockers, other, foreign, hits


def repair(plan, zones):
    wires,marks = list(plan["wires"]), list(plan["marks"])
    details=[]
    bodies=[box(v["bbox"]) if isinstance(v["bbox"],dict) else tuple(v["bbox"])
            for v in plan["parts"].values()]
    labels=[label_area(w) for w in wires if w["label"]]
    for i,m in enumerate(marks):
        if m["zone"] not in zones:
            continue
        info=qualify(plan,marks,wires,i)
        if info is None:
            continue
        j,w,pt,anchor,targets,blockers,other,foreign,old_hits=info
        neighborhood=(pt[0]-115,pt[1]-115,pt[0]+115,pt[1]+115)
        foreign=[(a,b,n) for a,b,n in foreign if intersects(bounds(a,b),neighborhood)]
        marker_areas=[flag_caption(v) for k,v in enumerate(marks) if k!=i]
        marker_areas.extend(bounds(a,b) for k,v in enumerate(marks) if k!=i for a,b in flag_glyph(v))
        foreign_boxes=[bounds(a,b) for a,b,_ in foreign]
        same=[(a,b) for a,b,n in other if n==m["net"] and intersects(bounds(a,b),neighborhood)]
        fixed=[r for r in [*bodies,*labels,*marker_areas,*foreign_boxes] if intersects(r,neighborhood)]
        winner=None
        from itertools import product
        # Prefer the existing orientation. Horizontal conventional symbols
        # are only fallback when the adjacent pin bank blocks the upright flag.
        orientations=(m["rotation"],(m["rotation"]+90)%360,(m["rotation"]+270)%360)
        for angle,start in product(orientations,targets):
            c,d=flag_glyph(dict(m,rotation=angle))[0]
            gx,gy=((d[0]>c[0])-(d[0]<c[0]),(d[1]>c[1])-(d[1]<c[1]))
            if start in blockers and start!=anchor:
                continue
            for shift in (0,-5,5,-10,10,-15,15,-20,20,-25,25,-30,30,-35,35):
                knee=(start[0]-gy*shift,start[1]+gx*shift)
                for length in (0,5,10,15,20,25,30,35,40):
                    if length==0 and (shift or start in blockers or not any(on(start,a,b) for a,b in same)):
                        continue
                    tip=(knee[0]+gx*length,knee[1]+gy*length)
                    points=[start] if length==0 else ([start,knee,tip] if knee!=start else [start,tip])
                    moved=dict(m,x=tip[0],y=tip[1],rotation=angle)
                    if dist(pt,tip)>70 or stroke_contacts(moved,foreign):
                        continue
                    # New graphic/caption must not run over other existing
                    # conductors (including its own upstream trunk).
                    guard=[bounds(a,b) for a,b in flag_glyph(moved)]+[flag_caption(moved)]
                    if any(intersects(g,q,1) for g in guard for q in fixed):
                        continue
                    if any(intersects(g,bounds(a,b),1) and not (
                            not length and k==0 and on(start,a,b)
                            and not any(on(q,a,b) for q in [flag_glyph(moved)[0][1], (tip[0]+gx,tip[1]+gy)])
                           ) for k,g in enumerate(guard) for a,b in same):
                        continue
                    legal=True
                    for a,b in zip(points,points[1:]):
                        bb=bounds(a,b)
                        if any(intersects(bb,r,1) for r in fixed):
                            legal=False
                            break
                        if any(q!=start and on(q,a,b) for q in blockers):
                            legal=False
                            break
                        # Exactly one intended contact. Vertical/horizontal lines
                        # make bounding-box intersection exact.
                        for c,d in same:
                            if not intersects(bb,bounds(c,d)):
                                continue
                            if (start!=a or not on(start,c,d) or on(b,c,d)
                                or any(q!=start and on(q,a,b) for q in (c,d))):
                                legal=False
                                break
                        if not legal:
                            break
                    if not legal:
                        continue
                    score=(len(envelope_contacts(moved,foreign)),int(angle!=m["rotation"]),max(0,len(points)-2),
                           sum(dist(a,b) for a,b in zip(points,points[1:]))+dist(pt,tip)*0.5,
                           dist(anchor,start),dist(pt,tip))
                    if winner is None or score<winner[0]:
                        winner=(score,points,moved)
        if winner:
            _,points,moved=winner
            if len(points)==1:
                del wires[j]
            else:
                wires[j]=dict(w,points=points)
            marks[i]=moved
            details.append(dict(net=m["net"], before=pt, after=points[-1], anchor=points[0],
                                eliminated=sorted(old_hits)))
    return dict(plan,wires=wires,marks=marks),details
