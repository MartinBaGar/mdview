# mdview architecture

**Decision:** Target Mol* v6 and Struct* exclusively. Keep the existing Python backend and its tests. Do not maintain a second frontend for v5.

**Status:** Target design, not a description of a completed migration. See `CHECKPOINTS.md` for verified behavior.

## Product boundary

mdview is a local-first molecular viewer with optional Python computation. A user can open the viewer, load local files, work in the console and save a scene without starting the mdview daemon. A researcher can connect Python to one structure without handing it control of the rest of the scene.

The first release target is Linux. The viewer must run independently of Python; this does not require opening the application directly from a `file://` URL. A static web server is sufficient during development.

## Components and ownership

| Component                 | Owns                                                                                                          | Does not own                                          |
| ------------------------- | ------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------- |
| Struct*                   | Native files, scene, representations, camera, selections, viewer commands, visualization history and sessions | Python processes or simulation files opened by Python |
| mdview frontend extension | Structure bindings, command adaptation, coordinate delivery, analysis views and connection status             | A second scene graph or scripting interpreter         |
| Python daemon             | Managed data sources, frame reads, scientific transformations, numerical results and bounded caches           | Native viewer files, camera or visualization history  |
| Launcher                  | Starting or finding a local service, opening a browser and managing local runtime files                       | Scientific data or viewer state                       |
| CLI and Python client     | User-facing commands and results                                                                              | Independent implementations of viewer operations      |

Use the default Struct* viewer wherever possible. Keep the extension's non-visual logic separate from its UI contributions. Prefer supported upstream interfaces. If an integration requires private internals, document the missing interface and isolate the workaround before adopting it.

## Per-structure bindings

A scene does not have a global native or managed mode. Each structure has zero or one active scientific binding in the first implementation.

| Binding  | Source of coordinates                                     | Behavior when Python disconnects                                                                             |
| -------- | --------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| None     | Native viewer                                             | No change                                                                                                    |
| Snapshot | Native viewer; Python receives a copy at a specific frame | Keep the scene and identify results as belonging to the captured snapshot                                    |
| Managed  | Original simulation files read by Python                  | Retain the last valid displayed frame where possible, mark the source offline and disable new frame requests |

For example, a native reference structure and a managed trajectory can share a scene. Reloading the trajectory must not remove the reference, reset the camera by default or clear unrelated annotations.

A binding records a viewer structure reference, a stable source identifier, a source generation, binding kind, atom and residue mappings, frame count, available operations and connection state. A snapshot additionally records the captured frame and coordinate space. Viewer references are runtime identifiers, not portable source identities.

### Identity and replacement rules

1. Prepare and validate a replacement source before publishing it. A failed replacement leaves the previous source usable.
2. Advance the source generation when the topology, selected atom set or ordering changes. Track changes to coordinate transformations separately so cached positions cannot survive a transform change.
3. Match replies to the intended source, generation, transform revision and request. Discard outdated results before changing the scene.
4. Check atom correspondence, not just atom counts. A selection, assembly or symmetry copy can change the relationship between displayed elements and source atoms. Reject ambiguous mappings until explicitly supported.
5. Removing a structure releases its binding, outstanding requests and subscriptions. Never clear the entire viewer to replace one managed source.

## Trajectory control

The target is one playback clock per trajectory. Prefer native Struct* playback if the pinned revision supports requesting and resolving externally supplied frames. This is a prototype requirement, not an assumed API.

```text
Viewer requests frame → extension checks cache → daemon reads on miss
                     → extension validates reply → viewer displays frame
```

Reading or prefetching a frame must not change the displayed frame. Distinguish the requested index from the last successfully displayed index. A CLI frame change should target the same controller as the UI. If the native provider experiment fails, retain daemon-driven playback for managed sources and document the limitation. Never run two clocks for the same source.

Python owns scientific PBC and alignment transforms for managed coordinates. Do not apply a second equivalent transform in the viewer. Keep native display operations available for unrelated structures.

## Commands and sessions

Route visualization requests from the CLI, Python client and UI to the same viewer operations. Reuse the upstream PyMOL/VMD interpreter where available. Do not reimplement those languages or expose arbitrary JavaScript as the public API. Commands that require a viewer must report when no viewer is connected. With multiple possible targets, require an explicit choice rather than broadcasting a mutation.

Keep native session opening and saving in Struct*. Test legacy `.molj` and `.molx` imports against representative files; record conversion losses. Investigate extension persistence before introducing a separate project format. Never persist live session credentials. Reopening a saved scene must not silently launch scripts or access missing simulation files.

## Local operation

Native viewing must not probe for a daemon by default. A launcher may establish an explicit connection for a managed launch. A standalone browser cannot be assumed to start a local Python process. Provide a clear disconnected state and an explicit connection workflow.

Keep local services loopback-only, validate browser origins and authenticate connections. Treat offline viewing as a testable requirement, not a consequence of using localhost. The existing `--offline` flag is opt-in; making offline behavior the default is a separate change.

## Non-goals

- Maintaining the v5 frontend or a v5 compatibility layer.
- Forking the viewer to reproduce its UI, console or history.
- Translating a complete visualization session into an MDAnalysis Universe.
- Requiring Python for native file loading, console use or session restoration.
