from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import MDAnalysis as mda
import numpy as np


def _format_mmcif(
    title: str,
    elements: list[str],
    names: list[str],
    resnames: list[str],
    auth_resids: np.ndarray,
    label_seq_ids: np.ndarray,
    asym_ids: list[str],
    positions: np.ndarray,
    bonds: np.ndarray | None = None,
) -> str:
    """Serialize structure coordinates, metadata, and explicit covalent bonds to mmCIF."""
    n = len(names)
    safe_title = title.replace(" ", "_") or "structure"

    lines = [
        f"data_{safe_title}",
        "loop_",
        "_atom_site.group_PDB",
        "_atom_site.id",
        "_atom_site.type_symbol",
        "_atom_site.label_atom_id",
        "_atom_site.label_comp_id",
        "_atom_site.label_asym_id",
        "_atom_site.label_seq_id",
        "_atom_site.auth_seq_id",
        "_atom_site.Cartn_x",
        "_atom_site.Cartn_y",
        "_atom_site.Cartn_z",
        "_atom_site.occupancy",
        "_atom_site.B_iso_or_equiv",
    ]
    append = lines.append
    for i in range(n):
        x, y, z = positions[i]
        append(
            f"ATOM {i + 1} {elements[i]} {names[i]} {resnames[i]} "
            f"{asym_ids[i]} {int(label_seq_ids[i])} {int(auth_resids[i])} "
            f"{x:.3f} {y:.3f} {z:.3f} 1.00 0.00"
        )

    if bonds is not None and len(bonds) > 0:
        lines.extend(
            [
                "#",
                "loop_",
                "_struct_conn.id",
                "_struct_conn.conn_type_id",
                "_struct_conn.ptnr1_label_asym_id",
                "_struct_conn.ptnr1_label_seq_id",
                "_struct_conn.ptnr1_label_atom_id",
                "_struct_conn.ptnr2_label_asym_id",
                "_struct_conn.ptnr2_label_seq_id",
                "_struct_conn.ptnr2_label_atom_id",
            ]
        )
        for idx, (a, b) in enumerate(bonds, start=1):
            ia, ib = int(a), int(b)
            append(
                f"covale{idx} covale "
                f"{asym_ids[ia]} {int(label_seq_ids[ia])} {names[ia]} "
                f"{asym_ids[ib]} {int(label_seq_ids[ib])} {names[ib]}"
            )

    return "\n".join(lines) + "\n"


def _kabsch_align(
    positions: np.ndarray,
    sel_indices: np.ndarray,
    ref_centered: np.ndarray,
    ref_center: np.ndarray,
) -> np.ndarray:
    """Superpose `positions` onto centered reference coordinates via SVD."""
    mobile = positions[sel_indices].astype(np.float64)
    mob_center = mobile.mean(axis=0)
    mob_centered = mobile - mob_center

    cov = mob_centered.T @ ref_centered
    u, _, vt = np.linalg.svd(cov)
    det = np.linalg.det(vt.T @ u.T)
    diag = np.diag([1.0, 1.0, -1.0 if det < 0.0 else 1.0])
    rot = vt.T @ diag @ u.T

    aligned = (positions.astype(np.float64) - mob_center) @ rot.T + ref_center
    return aligned.astype(np.float32)


class StructureSource(ABC):
    title: str
    selection: str
    unwrap: bool = False
    align_selection: str | None = None

    @property
    @abstractmethod
    def n_atoms(self) -> int: ...

    @property
    @abstractmethod
    def n_frames(self) -> int: ...

    @property
    @abstractmethod
    def dt_ps(self) -> float: ...

    @property
    @abstractmethod
    def n_bonds(self) -> int: ...

    @abstractmethod
    def to_mmcif(self) -> str: ...

    @abstractmethod
    def get_frame(self, frame_idx: int) -> tuple[float, np.ndarray, np.ndarray]:
        """Return `(time_ps, box_3x3_f32, positions_Nx3_f32)`."""

    @abstractmethod
    def set_unwrap(self, enabled: bool) -> None: ...

    @abstractmethod
    def set_align(self, selection: str | None) -> None: ...

def _unwrap_by_residue_mic(
    positions: np.ndarray,
    resindices: np.ndarray,
    box_3x3: np.ndarray,
) -> np.ndarray:
    """Unwrap atoms per residue via minimum-image convention when topology has no bonds."""
    if len(positions) == 0:
        return positions
    _, first_idx = np.unique(resindices, return_index=True)
    # Map each atom to the first atom of its residue
    res_order = np.searchsorted(np.unique(resindices), resindices)
    anchors = positions[first_idx[res_order]]

    inv_box = np.linalg.inv(box_3x3.astype(np.float64))
    delta = positions.astype(np.float64) - anchors.astype(np.float64)
    frac = delta @ inv_box
    frac -= np.round(frac)
    unwrapped = anchors.astype(np.float64) + frac @ box_3x3.astype(np.float64)
    return unwrapped.astype(np.float32)    

class MDAnalysisSource(StructureSource):
    def __init__(self, top_path: str, traj_path: str | None = None, selection: str = "all") -> None:
        top = str(Path(top_path).resolve())
        if traj_path:
            traj = str(Path(traj_path).resolve())
            self.universe = mda.Universe(top, traj)
            self.title = f"{Path(top).name} + {Path(traj).name}"
        else:
            self.universe = mda.Universe(top)
            self.title = Path(top).name

        self.selection = selection or "all"
        self.atoms = (
            self.universe.select_atoms(self.selection)
            if self.selection != "all"
            else self.universe.atoms
        )
        if len(self.atoms) == 0:
            raise ValueError(f"Selection '{self.selection}' matched 0 atoms.")

        self._stem = Path(top).stem
        self._local_bonds = self._extract_local_bonds()
        self._has_topology_bonds = len(self._local_bonds) > 0
        self._align_local_idx: np.ndarray | None = None
        self._ref_centered: np.ndarray | None = None
        self._ref_center: np.ndarray | None = None

    @property
    def n_atoms(self) -> int:
        return len(self.atoms)

    @property
    def n_frames(self) -> int:
        return len(self.universe.trajectory)

    @property
    def dt_ps(self) -> float:
        return float(getattr(self.universe.trajectory, "dt", 1.0))

    @property
    def n_bonds(self) -> int:
        return len(self._local_bonds)

    def _extract_local_bonds(self) -> np.ndarray:
        try:
            bonds = self.atoms.bonds
            if len(bonds) == 0:
                return np.empty((0, 2), dtype=np.int32)
            raw_pairs = np.asarray(bonds.indices, dtype=np.int32)
        except Exception:
            return np.empty((0, 2), dtype=np.int32)

        global_to_local = np.full(len(self.universe.atoms), -1, dtype=np.int32)
        global_to_local[self.atoms.indices] = np.arange(len(self.atoms), dtype=np.int32)

        local_a = global_to_local[raw_pairs[:, 0]]
        local_b = global_to_local[raw_pairs[:, 1]]
        valid = (local_a >= 0) & (local_b >= 0) & (local_a != local_b)
        return np.column_stack((local_a[valid], local_b[valid]))

    def _read_raw_frame(self, frame_idx: int) -> tuple[float, np.ndarray, np.ndarray]:
        idx = max(0, min(frame_idx, self.n_frames - 1))
        ts = self.universe.trajectory[idx]
        time_ps = float(getattr(ts, "time", idx * self.dt_ps))

        if ts.triclinic_dimensions is not None:
            box = np.asarray(ts.triclinic_dimensions, dtype=np.float32)
        else:
            box = np.zeros((3, 3), dtype=np.float32)

        if self.unwrap and ts.triclinic_dimensions is not None:
            if self._has_topology_bonds:
                self.atoms.unwrap(compound="fragments")
                pos = np.asarray(self.atoms.positions, dtype=np.float32).copy()
            else:
                raw_pos = np.asarray(self.atoms.positions, dtype=np.float32)
                pos = _unwrap_by_residue_mic(raw_pos, self.atoms.resindices, box)
        else:
            pos = np.asarray(self.atoms.positions, dtype=np.float32).copy()

        return time_ps, box, pos

    def set_unwrap(self, enabled: bool) -> None:
        self.unwrap = bool(enabled)
        if self.align_selection:
            self.set_align(self.align_selection)

    def set_align(self, selection: str | None) -> None:
        if not selection or selection.lower() == "off":
            self.align_selection = None
            self._align_local_idx = None
            self._ref_centered = None
            self._ref_center = None
            return

        sub = self.atoms.select_atoms(selection)
        if len(sub) < 3:
            raise ValueError(f"Alignment selection '{selection}' matched {len(sub)} atoms (need >= 3).")

        global_to_local = np.full(len(self.universe.atoms), -1, dtype=np.int32)
        global_to_local[self.atoms.indices] = np.arange(len(self.atoms), dtype=np.int32)
        local_idx = global_to_local[sub.indices]

        _, _, pos0 = self._read_raw_frame(0)
        ref = pos0[local_idx].astype(np.float64)
        ref_center = ref.mean(axis=0)

        self.align_selection = selection
        self._align_local_idx = local_idx
        self._ref_center = ref_center
        self._ref_centered = ref - ref_center

    def get_frame(self, frame_idx: int) -> tuple[float, np.ndarray, np.ndarray]:
        time_ps, box, pos = self._read_raw_frame(frame_idx)
        if (
            self._align_local_idx is not None
            and self._ref_centered is not None
            and self._ref_center is not None
        ):
            pos = _kabsch_align(pos, self._align_local_idx, self._ref_centered, self._ref_center)
        return time_ps, box, pos

    def to_mmcif(self) -> str:
        _, _, pos0 = self.get_frame(0)
        n = self.n_atoms

        if hasattr(self.atoms, "elements") and len(self.atoms.elements) == n:
            elements = [el.strip().upper() or "C" for el in self.atoms.elements]
        else:
            elements = [name.strip()[0].upper() if name.strip() else "C" for name in self.atoms.names]

        names = [name.strip() or "CA" for name in self.atoms.names]
        resnames = [res.strip() or "UNK" for res in self.atoms.resnames]
        auth_resids = np.asarray(self.atoms.resids, dtype=np.int64)
        # Unique monotonic label_seq_id prevents collisions when GRO resids wrap at 99,999
        label_seq_ids = np.asarray(self.atoms.resindices, dtype=np.int64) + 1
        asym_ids = [seg.strip() or "A" for seg in self.atoms.segids]

        return _format_mmcif(
            title=self._stem,
            elements=elements,
            names=names,
            resnames=resnames,
            auth_resids=auth_resids,
            label_seq_ids=label_seq_ids,
            asym_ids=asym_ids,
            positions=pos0,
            bonds=self._local_bonds,
        )


class BiotiteSource(StructureSource):
    """Fast-path source for static structures and multi-model ensembles via Biotite."""

    def __init__(self, top_path: str, selection: str = "all") -> None:
        try:
            import biotite.structure as struc
            import biotite.structure.io as strucio
        except ImportError as exc:
            raise RuntimeError(
                "Biotite is not installed in this environment. Install `biotite` or use `--backend mda`."
            ) from exc

        top = str(Path(top_path).resolve())
        loaded = strucio.load_structure(top, include_bonds=True)
        if isinstance(loaded, struc.AtomArrayStack):
            self._stack = loaded
            base = loaded[0]
        else:
            self._stack = struc.stack([loaded])
            base = loaded

        if selection and selection != "all":
            raise ValueError(
                "MDAnalysis selection strings require `--backend mda`; use `--select all` with `--backend biotite`."
            )

        self.title = Path(top).name
        self.selection = "all"
        self._stem = Path(top).stem
        self._base = base
        self._local_bonds = (
            np.asarray(base.bonds.as_array()[:, :2], dtype=np.int32)
            if base.bonds is not None
            else np.empty((0, 2), dtype=np.int32)
        )
        self._align_local_idx: np.ndarray | None = None
        self._ref_centered: np.ndarray | None = None
        self._ref_center: np.ndarray | None = None

    @property
    def n_atoms(self) -> int:
        return self._stack.array_length()

    @property
    def n_frames(self) -> int:
        return self._stack.stack_depth()

    @property
    def dt_ps(self) -> float:
        return 1.0

    @property
    def n_bonds(self) -> int:
        return len(self._local_bonds)

    def set_unwrap(self, enabled: bool) -> None:
        self.unwrap = bool(enabled)

    def set_align(self, selection: str | None) -> None:
        if not selection or selection.lower() == "off":
            self.align_selection = None
            self._align_local_idx = None
            self._ref_centered = None
            self._ref_center = None
            return

        if selection == "all":
            local_idx = np.arange(self.n_atoms, dtype=np.int32)
        elif selection in ("backbone", "ca", "name CA"):
            local_idx = np.where(self._base.atom_name == "CA")[0].astype(np.int32)
        else:
            raise ValueError("Biotite backend supports `all` or `name CA` alignment; use `--backend mda` for full selections.")

        if len(local_idx) < 3:
            raise ValueError("Alignment selection matched fewer than 3 atoms.")

        ref = np.asarray(self._stack.coord[0, local_idx], dtype=np.float64)
        ref_center = ref.mean(axis=0)
        self.align_selection = selection
        self._align_local_idx = local_idx
        self._ref_center = ref_center
        self._ref_centered = ref - ref_center

    def get_frame(self, frame_idx: int) -> tuple[float, np.ndarray, np.ndarray]:
        idx = max(0, min(frame_idx, self.n_frames - 1))
        pos = np.asarray(self._stack.coord[idx], dtype=np.float32).copy()
        box_arr = self._stack.box[idx] if self._stack.box is not None else None
        box = np.asarray(box_arr, dtype=np.float32) if box_arr is not None else np.zeros((3, 3), dtype=np.float32)

        if (
            self._align_local_idx is not None
            and self._ref_centered is not None
            and self._ref_center is not None
        ):
            pos = _kabsch_align(pos, self._align_local_idx, self._ref_centered, self._ref_center)
        return float(idx), box, pos

    def to_mmcif(self) -> str:
        _, _, pos0 = self.get_frame(0)
        elements = [el.strip().upper() or "C" for el in self._base.element]
        names = [name.strip() or "CA" for name in self._base.atom_name]
        resnames = [res.strip() or "UNK" for res in self._base.res_name]
        auth_resids = np.asarray(self._base.res_id, dtype=np.int64)
        asym_ids = [chain.strip() or "A" for chain in self._base.chain_id]

        # Monotonic label_seq_id across residue boundaries
        res_change = np.ones(self.n_atoms, dtype=np.int64)
        if self.n_atoms > 1:
            same_res = (self._base.res_id[1:] == self._base.res_id[:-1]) & (
                self._base.chain_id[1:] == self._base.chain_id[:-1]
            )
            res_change[1:] = (~same_res).astype(np.int64)
        label_seq_ids = np.cumsum(res_change)

        return _format_mmcif(
            title=self._stem,
            elements=elements,
            names=names,
            resnames=resnames,
            auth_resids=auth_resids,
            label_seq_ids=label_seq_ids,
            asym_ids=asym_ids,
            positions=pos0,
            bonds=self._local_bonds,
        )


def open_structure_source(
    top_path: str,
    traj_path: str | None = None,
    selection: str = "all",
    backend: str = "auto",
) -> StructureSource:
    if backend == "biotite":
        if traj_path:
            raise ValueError("Trajectory files (.xtc/.trr/.dcd) require `--backend mda`.")
        return BiotiteSource(top_path, selection=selection)

    if backend == "auto" and traj_path is None and selection == "all":
        suffix = Path(top_path).suffix.lower()
        if suffix in (".cif", ".bcif", ".mmcif"):
            try:
                return BiotiteSource(top_path, selection=selection)
            except RuntimeError:
                pass

    return MDAnalysisSource(top_path, traj_path=traj_path, selection=selection)
