# Scoped connectivity intent (opt-in, offline)

The normal circuit pin table remains the canonical electrical target. This
adds an optional `connectionIntent` contract to the standalone sheet
`circuit.json` analyze / solve / check path:

```json
{"sheet":"control",
 "local":[["U1.1","C1.1"]],
 "aliases":[{"pins":["U1.3","U2.1"],"labels":["IO","FLASH_CLK"]}],
 "ports":[{"id":"temperature","pin":"U1.4","direction":"in",
           "peers":[{"sheet":"power","port":"sensor-temp","direction":"out"}]}]}
```

- **Continuous local path:** list actual terminals on an already identical
  canonical net. The partitioner refuses to split the group even across
  rails or declared interfaces. Every proposed zone candidate must place
  those terminals on one geometric conductor island before length/crossing
  ranking. The assembled drawing and independent check enforce it again.
  Named stubs, latent exceptions, and auto-generated markers cannot excuse
  a split. No route search guarantees a solution; an impossible or
  unsupported geometry fails with a local diagnostic.
- **Sheet-local alias:** two visible spellings for an explicitly identified
  same-net terminal pair, not a new electrical signal, zone cut, or
  hierarchical port. One spelling is the canonical name; neither may
  shadow another canonical signal. The report retains the aliases without
  demanding unsupported native glyphs. The raw-adapter API
  `trace_drawing()` reconstructs this as a logical edge over two separate
  geometric islands. It does not union unrelated labels with the same text.
- **Cross-page ports:** local pin and direction are exact, and an explicit
  link ID and distinct peer sheet/port IDs are required. One out with one
  or more ins (or all bidirectional) is allowed. The solver uses existing
  directional port glyphs and audits the local glyph on the specified
  pin's conductor island. The standalone sheet command does not inspect
  documents on peer sheets, so peers in this contract are declarations,
  not native readback. `trace_drawing()` can independently check all
  connector anchors on supplied raw sheet geometries. Native binding of
  scoped ports and aliases is intentionally unavailable. Existing
  legacy projects and the existing board/folio flow are unchanged.

A real T endpoint or overlapping conductor can join geometrically; a
pure interior X never does so. Wire X metrics, conductor partition errors,
and power glyph/wire overlaps are separate. There is no change to the
canonical pin inventory, NC/open checks, or visual scoring weights.

Executable minimized regression:

```powershell
$env:PYTHONUTF8=1
python -B -m unittest discover -s skill/scripts/schematic -p test_connection_intent.py -v
python -B -m unittest discover -s skill/scripts/schematic
```
