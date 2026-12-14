"""Checkpoint 1C: source behavior with small, temporary files."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from mdview.sources import MDAnalysisSource, open_structure_source


# Frame 1 is frame 0 rotated 90 degrees about Z and translated.
# The fourth atom is deliberately outside the alignment selection.
REFERENCE = np.array(
    [[1, 1, 1], [3, 1, 1], [1, 4, 1], [1, 4, 3]], dtype=np.float32
)
MOBILE = np.array(
    [[7, 3, 2], [7, 5, 2], [4, 3, 2], [4, 3, 4]], dtype=np.float32
)


def write_pdb(path: Path, frames: list[np.ndarray], *, bonds: bool = True) -> None:
    atoms = [('N', 'N', 10), ('CA', 'C', 10), ('C', 'C', 10), ('O', 'O', 20)]
    lines = []
    for number, positions in enumerate(frames, start=1):
        lines.append(f'MODEL     {number:4d}')
        lines.append('CRYST1   10.000   10.000   10.000  90.00  90.00  90.00 P 1           1')
        for serial, (atom, xyz) in enumerate(zip(atoms, positions, strict=True), 1):
            name, element, resid = atom
            x, y, z = xyz
            lines.append(
                f'ATOM  {serial:5d} {(" " + name):4s} GLY A{resid:4d}    '
                f'{x:8.3f}{y:8.3f}{z:8.3f}{1.0:6.2f}{0.0:6.2f}          {element:>2s}'
            )
        lines.append('ENDMDL')
    if bonds:
        lines.extend(['CONECT    1    2', 'CONECT    2    3', 'CONECT    3    4'])
    lines.append('END')
    path.write_text('\n'.join(lines) + '\n', encoding='ascii')


class SourceTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'fixture.pdb'
        write_pdb(self.path, [REFERENCE, MOBILE])

    def source(self, selection: str = 'all', backend: str = 'mda') -> MDAnalysisSource:
        src = open_structure_source(str(self.path), selection=selection, backend=backend)
        self.assertIsInstance(src, MDAnalysisSource)
        self.addCleanup(src.universe.trajectory.close)
        return src

    def test_auto_reads_two_frames_and_box(self) -> None:
        src = self.source(backend='auto')
        self.assertEqual((src.n_atoms, src.n_frames, src.n_bonds), (4, 2, 3))
        _, box, xyz = src.get_frame(1)
        np.testing.assert_allclose(box, np.eye(3) * 10, atol=1e-5)
        np.testing.assert_array_equal(xyz, MOBILE)
        self.assertEqual(xyz.dtype, np.float32)

    def test_frame_reads_are_independent_and_clamped(self) -> None:
        src = self.source()
        first = src.get_frame(-10)[2]
        last = src.get_frame(999)[2]
        np.testing.assert_array_equal(first, REFERENCE)
        np.testing.assert_array_equal(last, MOBILE)
        first[:] = -1
        np.testing.assert_array_equal(src.get_frame(0)[2], REFERENCE)

    def test_selection_remaps_bonds_and_preserves_order(self) -> None:
        # Original indices 0, 2, 3 become local indices 0, 1, 2.
        # Only the C–O bond survives, now between local indices 1 and 2.
        src = self.source('not name CA')
        self.assertEqual((src.n_atoms, src.n_bonds), (3, 1))
        np.testing.assert_array_equal(src.get_frame(1)[2], MOBILE[[0, 2, 3]])
        rows = [line.split() for line in src.to_mmcif().splitlines()]
        bonds = [row for row in rows if row and row[0].startswith('covale')]
        self.assertEqual(len(bonds), 1)
        self.assertEqual(bonds[0][1], 'covale')
        self.assertEqual({tuple(bonds[0][3:5]), tuple(bonds[0][6:8])},
                         {('1', 'C'), ('2', 'O')})

    def test_mmcif_uses_frame_zero_and_preserves_residue_numbers(self) -> None:
        src = self.source()
        src.get_frame(1)
        cif = src.to_mmcif()
        rows = [line.split() for line in cif.splitlines() if line.startswith('ATOM ')]
        self.assertEqual([row[3] for row in rows], ['N', 'CA', 'C', 'O'])
        self.assertEqual([row[6] for row in rows], ['1', '1', '1', '2'])
        self.assertEqual([row[7] for row in rows], ['10', '10', '10', '20'])
        xyz = np.array([row[8:11] for row in rows], dtype=np.float32)
        np.testing.assert_array_equal(xyz, REFERENCE)

    def test_alignment_moves_the_whole_structure_and_can_be_disabled(self) -> None:
        src = self.source()
        src.set_align('resid 10')
        np.testing.assert_allclose(src.get_frame(1)[2], REFERENCE, atol=1e-5)
        src.set_align('off')
        self.assertIsNone(src.align_selection)
        np.testing.assert_array_equal(src.get_frame(1)[2], MOBILE)

    def test_invalid_alignment_preserves_previous_fit(self) -> None:
        src = self.source()
        src.set_align('resid 10')
        with self.assertRaises(ValueError):
            src.set_align('name CA')
        self.assertEqual(src.align_selection, 'resid 10')
        np.testing.assert_allclose(src.get_frame(1)[2], REFERENCE, atol=1e-5)

    def test_bondless_unwrap_keeps_residues_separate(self) -> None:
        wrapped = REFERENCE.copy()
        wrapped[:, 0] = [9.5, 0.5, 1.5, 0.25]
        write_pdb(self.path, [wrapped], bonds=False)
        src = self.source()
        self.assertEqual(src.n_bonds, 0)
        src.set_unwrap(True)
        expected = wrapped.copy()
        expected[1:3, 0] += 10.0
        np.testing.assert_allclose(src.get_frame(0)[2], expected, atol=1e-5)
        src.set_unwrap(False)
        np.testing.assert_array_equal(src.get_frame(0)[2], wrapped)

    def test_bonded_unwrap_restores_short_distance_across_residues(self) -> None:
        wrapped = REFERENCE.copy()
        wrapped[:, 0] = [7.5, 8.5, 9.5, 0.5]
        write_pdb(self.path, [wrapped])
        src = self.source()
        src.set_unwrap(True)
        xyz = src.get_frame(0)[2]
        # The whole fragment may shift by one box. Compare relative positions.
        np.testing.assert_allclose(xyz[3] - xyz[2], [1, 0, 2], atol=1e-5)


class BackendRoutingTests(unittest.TestCase):
    def test_biotite_rejects_external_trajectory(self) -> None:
        with self.assertRaisesRegex(ValueError, 'require'):
            open_structure_source('sample.gro', traj_path='sample.xtc', backend='biotite')

    def test_auto_prefers_biotite_for_unselected_cif(self) -> None:
        with patch('mdview.sources.BiotiteSource') as biotite:
            src = open_structure_source('sample.cif')
            self.assertIs(src, biotite.return_value)
            biotite.assert_called_once_with('sample.cif', selection='all')

    def test_auto_falls_back_when_biotite_is_unavailable(self) -> None:
        with (
            patch('mdview.sources.BiotiteSource', side_effect=RuntimeError('not installed')),
            patch('mdview.sources.MDAnalysisSource') as mda,
        ):
            self.assertIs(open_structure_source('sample.cif'), mda.return_value)

    def test_auto_routes_selected_cif_to_mda(self) -> None:
        with patch('mdview.sources.MDAnalysisSource') as mda:
            src = open_structure_source('sample.cif', selection='name CA')
            self.assertIs(src, mda.return_value)
            mda.assert_called_once_with('sample.cif', traj_path=None, selection='name CA')


if __name__ == '__main__':
    unittest.main()
