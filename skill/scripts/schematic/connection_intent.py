"""Explicit connectivity intent: wire islands, alias edges, and paired sheet ports."""
from collections import Counter, defaultdict

from audit import islands
from layout import on


def _need(test, why):
    if not test:
        raise ValueError(why)


def trace_drawing(wires, terminals, aliases=(), ports=(), labels=()):
    """Raw-source adapter: terminals are (id, sheet, xy|None, state), wires (sheet,a,b).
    State is 'net', '!NC', or '!OPEN'. Port boundaries use explicit peer keys and
    roles. Visible labels are evidence for readers, not union keys.
    """
    per_sheet = defaultdict(list)
    for sheet, a, b in wires:
        a, b = tuple(a), tuple(b)
        _need(a != b and (a[0] == b[0] or a[1] == b[1]), 'non-orthogonal wire')
        per_sheet[sheet].append((a, b))
    geometry, crossings = {}, []
    for sheet, lines in per_sheet.items():
        roots, xx = islands(lines)
        geometry[sheet] = list(zip(roots, lines))
        crossings.extend((sheet, i, j) for i, j in xx)

    def anchor(sheet, xy):
        xy = tuple(xy)
        hit = {(sheet, r) for r, (a, b) in geometry.get(sheet, ()) if on(xy, a, b)}
        _need(len(hit) == 1, f'anchor not on exactly one island: {sheet} {xy}')
        return next(iter(hit))

    physical, states = {}, {}
    for key, sheet, xy, state in terminals:
        _need(key not in states and state in ('net', '!NC', '!OPEN'), f'invalid terminal {key}')
        states[key] = state
        if state == 'net':
            physical[key] = anchor(sheet, xy)
        elif xy is not None:
            _need(not any(on(tuple(xy), a, b) for _, (a, b) in geometry.get(sheet, ())),
                  f'unexpected wire on {state} terminal {key}')
    alias_links = [(anchor(sheet, a), anchor(sheet, b)) for sheet, a, b in aliases]
    # Attachment and explicit port link key are separate from the label.
    attached = [(link, sheet, anchor(sheet, xy), direction) for link, sheet, xy, direction in ports]
    visible = [(name, anchor(sheet, xy)) for sheet, xy, name in labels]
    links = port_pairs(attached)
    parent = {}

    def root(x):
        while x in parent:
            x = parent[x]
        return x

    for a, b in alias_links + links:
        a, b = root(a), root(b)
        if a != b:
            parent[b] = a
    logical = defaultdict(list)
    for key, item in physical.items():
        logical[root(item)].append(key)
    return dict(physical=physical, nets=sorted(sorted(ls) for ls in logical.values()),
                states=states, crossings=crossings, visible=visible)


def port_pairs(rows):
    groups = defaultdict(list)
    for link, sheet, anchor, direction in rows:
        _need(all(isinstance(v, str) and v.strip() for v in (link, sheet)),
              'port requires sheet and explicit link id')
        _need(direction in ('in', 'out', 'bi'), f'invalid port direction {link}')
        groups[link].append((sheet, anchor, direction))
    pairs = []
    for link, ends in groups.items():
        _need(len(ends) >= 2 and len({e[0] for e in ends}) == len(ends),
              f'port requires distinct sheets and an explicit peer: {link}')
        direction = Counter(e[2] for e in ends)
        _need(direction == {'bi': len(ends)} or direction == {'out': 1, 'in': len(ends)-1},
              f'incompatible port directions: {link}')
        pairs.extend((ends[0][1], e[1]) for e in ends[1:])
    return pairs


def compile_intent(doc, pins, owners):
    """Translate authored constraints. pins remains the canonical physical netlist."""
    _need(isinstance(doc, dict) and set(doc) <= {'sheet', 'local', 'aliases', 'ports'},
          'connectionIntent must contain only sheet/local/aliases/ports')
    sheet = doc.get('sheet')
    _need(isinstance(sheet, str) and sheet.strip(), 'connectionIntent.sheet is required')
    for k in ('local', 'aliases', 'ports'):
        _need(isinstance(doc.get(k, []), list), f'connectionIntent.{k} must be a list')

    def same_net(group):
        _need(all(isinstance(k, str) and k in pins and pins[k] not in ('!NC', '!OPEN') for k in group),
              f'unknown or open terminal: {group}')
        result = {pins[k] for k in group}
        _need(len(result) == 1, f'intent would join different nets: {group}')
        return next(iter(result))

    local, alias, ports, seen = [], [], [], set()
    for group in doc.get('local', []):
        _need(isinstance(group, list) and len(group) >= 2, 'local path requires at least two terminals')
        net = same_net(group)
        _need(len(set(group)) == len(group), f'duplicate local terminal: {group}')
        local.append(dict(net=net, pins=[owners[k] for k in group]))
    for row in doc.get('aliases', []):
        _need(isinstance(row, dict) and set(row) == {'pins', 'labels'}, 'bad same-sheet alias')
        group, labels = row['pins'], row['labels']
        _need(isinstance(group, list) and len(group) == 2, 'alias requires two endpoints')
        net = same_net(group)
        _need(isinstance(labels, list) and len(labels) == 2
              and all(isinstance(v, str) and v.strip() for v in labels)
              and len(set(labels)) == 2 and len(set(group)) == 2, 'alias requires two distinct labels and terminals')
        _need(net in labels, 'alias must include the canonical net name')
        _need(all(v not in pins.values() or v == net for v in labels), 'alias shadows a different canonical net')
        _need(not set(labels) & seen, 'alias label reused on this sheet')
        seen.update(labels)
        alias.append(dict(net=net, pins=[owners[k] for k in group], labels=labels))
    for row in doc.get('ports', []):
        _need(isinstance(row, dict) and set(row) == {'id', 'pin', 'direction', 'peers'}, 'bad scoped port')
        pin, link, direction = row['pin'], row['id'], row['direction']
        net = same_net([pin])
        _need(not net.startswith('$'), 'cross-page signal requires a canonical named net')
        _need(isinstance(row['peers'], list) and row['peers'], 'missing documented port peers')
        ends = [(link, sheet, owners[pin], direction)]
        for p in row['peers']:
            _need(isinstance(p, dict) and set(p) == {'sheet', 'port', 'direction'}, 'bad documented port peer')
            _need(isinstance(p['port'], str) and p['port'].strip(), 'peer port ID is required')
            ends.append((link, p['sheet'], p['port'], p['direction']))
        port_pairs(ends)
        _need(not any(link == p['id'] or net == p['net'] for p in ports), 'duplicate local port id or net')
        ports.append(dict(id=link, net=net, pin=owners[pin], direction=direction, peers=row['peers']))
    return dict(sheet=sheet, local=local, aliases=alias, ports=ports)


def local_failures(spec, physical):
    return [['intent-local-disconnected', row['net'], row['pins']]
            for row in spec['intent'].get('connectionIntent', {}).get('local', ())
            if not set.intersection(*(physical.get(k, set()) for k in row['pins']))]
