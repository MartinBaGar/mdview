# mdview development checkpoints

**Baseline recorded:** 2026-12-15  
**Current milestone:** 2A — Pin and build Struct*  
**Frontend policy:** v6 only. Existing v5 files are pending replacement, not a maintained fallback.

Status labels: **Passed** means observed in a recorded run; **Implemented** means present in the supplied code; **Pending** means not yet verified or completed; **Blocked** requires a recorded reason.

## 1. Existing baseline

| Check                                      | Status  | Evidence                                                                |
| ------------------------------------------ | ------- | ----------------------------------------------------------------------- |
| Protocol tests                             | Passed  | 6 tests reported passing                                                |
| State and cache tests                      | Passed  | 16 tests reported passing                                               |
| Source tests                               | Passed  | 12 tests reported passing                                               |
| Python regression suite                    | Passed  | 34 total, reported by developer                                         |
| Headless daemon startup and CLI status     | Passed  | GRO/XTC selection: 13,375 atoms, 1,799 frames                           |
| Oversized frame request                    | Passed  | Index 999999 resolved to 1798                                           |
| Playback input validation                  | Passed  | 0 FPS rejected; 30 FPS accepted                                         |
| PBC and alignment commands                 | Passed  | Status reflected the requested settings; not a numerical accuracy check |
| Shutdown cleanup                           | Passed  | Socket and metadata absent after quit                                   |
| Transactional reload under active playback | Pending | Requires failure and concurrency tests                                  |
| Struct* integration                        | Pending | No pinned revision or build result recorded                             |

Run the existing Python suite from the repository root:

```bash
pixi run python -m unittest discover -s src/mdview/tests -v
```

These tests establish a backend baseline. They do not establish browser compatibility, correct native animation or v6 support.

## 2A. Pin and build upstream

### 2A.1 — Record a candidate revision

Use a normal project commit to preserve current work. No v5 release, tag or maintenance branch is required. Review the working tree before adding a submodule. The following assumes `upstream/molstar` is not already registered or populated.

```bash
git status --short
git submodule add https://github.com/molstar/molstar.git upstream/molstar
git -C upstream/molstar rev-parse HEAD
git -C upstream/molstar log -1 --format='%h %cs %s'
git -C upstream/molstar status --short
git diff --cached --submodule=short -- .gitmodules upstream/molstar
```

The initial checkout is a **candidate**, not a verified build. Inspect its root `package.json`, workspace configuration, lockfile, build instructions and viewer package. Confirm that the intended Struct* viewer and command-language extension exist at this revision. If another revision is needed, select it deliberately and stage the updated submodule pointer.

After reviewing the candidate, commit `.gitmodules` and the submodule pointer in the parent repository. The parent commit records the exact upstream revision. Do not use a moving branch name as the reproducibility record.

### 2A.2 — Verify the toolchain and build

- [ ] Record the full upstream commit SHA and commit date.
- [ ] Record Node and package-manager requirements from the pinned manifests.
- [ ] Record the actual versions selected by Pixi and commit the updated Pixi lockfile.
- [ ] Identify the upstream viewer build target and its documented dependency-install procedure.
- [ ] Install with the upstream lockfile unchanged and build the viewer.
- [ ] Confirm the upstream checkout remains clean after the build.
- [ ] Document exact working commands, output location and any limitations in `docs/UPSTREAM.md`.
- [ ] Reproduce the build from a clean checkout with submodules initialized.
- [ ] Re-run the Python regression suite after changing the environment.

**Do not replace the existing frontend dependency files until the upstream build and embedding route are understood.** This avoids losing a working build configuration before its replacement is known; it does not imply continued v5 support.

## 2B. Standalone viewer acceptance matrix

Run with the mdview daemon stopped. Record the pinned SHA, browser version, input fixture, expected result and observed result for each check. Use local, redistributable fixtures where possible.

| Capability           | Acceptance check                                                                                  | Result  |
| -------------------- | ------------------------------------------------------------------------------------------------- | ------- |
| Independent startup  | Viewer opens without Python, token, topology request or reconnect loop                            | Pending |
| Local structures     | PDB and mmCIF load through the native interface                                                   | Pending |
| Drag and drop        | A second local structure can be added without losing the first                                    | Pending |
| Native trajectory    | Load a supported topology/trajectory pair; verify visible movement, seek and return to frame zero | Pending |
| PyMOL console        | A supported command visibly changes the scene                                                     | Pending |
| VMD console          | A supported command targets the intended molecule                                                 | Pending |
| History              | Undo and redo a supported visualization change                                                    | Pending |
| Legacy MOLJ          | Restore a representative scene and list any missing state                                         | Pending |
| Legacy MOLX          | Restore an archive and check included assets and representations                                  | Pending |
| Native session       | Save, close and reopen a multi-structure scene                                                    | Pending |
| Export               | Export a selected structure and compare atom count and coordinates                                | Pending |
| Offline operation    | Local viewing remains usable without external network access                                      | Pending |
| Chromium and Firefox | Record startup, WebGL rendering and console behavior separately                                   | Pending |

Legacy session compatibility is a priority. Opening a file without an error is insufficient: compare the restored scene with the expected structures, representations, camera and assets.

## 2C. First extension acceptance checks

- [ ] `mdview.status` reports disconnected without requiring a daemon.
- [ ] Explicit connection reports accurate source and frame counts.
- [ ] Disconnecting does not remove a native structure or reset the camera.
- [ ] Reconnecting does not duplicate subscriptions or UI elements.
- [ ] Disposing the extension releases connections and event listeners.

## Deferred backend regression cases

- A failed topology export leaves the previous working source, topology and cache intact.
- A replacement during an in-flight read cannot publish stale coordinates into the new binding.
- Prefetching a frame does not change the displayed frame.
- A slow client cannot cause unbounded frame accumulation or stall every other client.
- Transform changes invalidate old cached frames and pending responses.
- Disconnect and shutdown release pending requests and client bookkeeping.

## Evidence to record at each checkpoint

```text
Checkpoint:
Parent repository commit:
Upstream commit:
Toolchain and browser versions:
Tests or fixtures used:
Observed results:
Known limitations:
Decision and next checkpoint:
```
