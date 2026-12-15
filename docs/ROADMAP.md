# mdview roadmap

**Direction:** One Struct* frontend, optional Python services and per-structure scientific bindings. Phases describe intended outcomes. Progress is tracked in `CHECKPOINTS.md`.

## Phase 1 — Scientific backend baseline

Retain the existing CLI, browser launcher, daemon, source abstraction, binary coordinate packets and regression tests. Address remaining source-replacement and concurrency work before enabling managed v6 playback. Do not expand the v5 frontend.

## Phase 2 — Independent Struct* viewer

### 2A. Reproducible upstream build

Pin a Mol* Git revision under `upstream/molstar`. Read the toolchain requirements and build instructions from that revision. Configure Pixi accordingly, preserve the upstream lockfile and document the verified build in `UPSTREAM.md`. Do not edit upstream source to make the build pass.

**Exit:** A fresh checkout can reproduce the selected upstream viewer build. A second developer can identify the exact revision and tool versions without relying on a global installation.

### 2B. Standalone viewer in mdview

Replace the existing frontend entry point with the smallest viable Struct* host. Preserve the default user experience and include the upstream command-language extension. Exercise file loading, native trajectories, the console, sessions and export with no daemon running.

**Exit:** The viewer starts from the mdview repository without Python, and the compatibility matrix has recorded results. Blocking gaps are resolved or explicitly accepted with a documented alternative.

### 2C. Minimal mdview extension

Register one command, `mdview.status`, and a small connection indicator. Make disconnected status meaningful before adding network access. Then support an explicit daemon connection, status retrieval, disconnection, reconnection and disposal.

**Exit:** Native structures remain usable throughout a connect–disconnect–reconnect cycle. No duplicate handlers or stale bindings remain after disposal.

## Phase 3 — Managed trajectories

Prototype one asynchronous frame request before redesigning the full streaming protocol. Decide who controls playback based on that experiment. Separate frame retrieval from displayed-frame changes. Add source identifiers, generations, transform revisions, bounded caches and transactional replacement. Specify the wire contract in `PROTOCOL.md` before changing packet layouts.

**Exit:** A native reference and a managed trajectory coexist. Seeking, replaying cached frames, returning to frame zero and changing transforms display the intended coordinates. Reloads and late responses cannot modify the wrong structure. Record timing and memory measurements on the representative 13,375-atom, 1,799-frame dataset.

## Phase 4 — External control and scripting

Build a request/response transport for a small set of viewer operations. Add explicit viewer and structure targets, timeouts, command results and clear errors. Expose the same operations through the CLI and `mdview.connect()`. Forward supported PyMOL/VMD scripts to the upstream interpreter. Add event subscriptions after command delivery is reliable.

**Exit:** The CLI and Python client can target the same structure, observe the same result and report an unambiguous error when the target disappears.

## Phase 5 — Scientific analysis bridge

Attach a selected native structure as a snapshot. Validate mapping and coordinate space before accepting analysis results. Start with one scalar array and one pair overlay. Add click callbacks, residue mapping, analysis-library adapters and extension persistence as separate increments.

**Exit:** A known atom or residue selected in Python maps back to the intended displayed element, including after a supported subset selection. Stale results are rejected.

## Phase 6 — Linked analytical views

Use upstream panel and sequence-track contributions where practical. Add a time trace, then a contact matrix. Keep views hidden until data is available. Consider detachable windows only after docked interactions work reliably.

**Exit:** Selecting a time point seeks the correct frame; selecting a residue highlights the correct structure without changing unrelated bindings.

## Phase 7 — Distribution and optional automation

Package a Linux launcher and standalone viewer. Evaluate a bundled Python runtime, file associations and other platforms. Consider an opt-in MCP adapter only after the stable command interface supports explicit targeting and operation-level permissions.

**Exit:** A user can launch native viewing without activating a development environment and can enable Python-backed capabilities through a documented workflow.
