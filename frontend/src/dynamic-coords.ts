import { PluginStateObject } from "molstar/lib/mol-plugin-state/objects";
import { StateTransformer } from "molstar/lib/mol-state";
import { ParamDefinition as PD } from "molstar/lib/mol-util/param-definition";
import { Task } from "molstar/lib/mol-task";
import { Model } from "molstar/lib/mol-model/structure";
import { ModelSymmetry } from "molstar/lib/mol-model-formats/structure/property/symmetry";
import { SecondaryStructureProvider } from "molstar/lib/mol-model-props/computed/secondary-structure";
import { IndexPairBonds } from "molstar/lib/mol-model-formats/structure/property/bonds/index-pair";
import { Spacegroup, SpacegroupCell } from "molstar/lib/mol-math/geometry";
import { Vec3 } from "molstar/lib/mol-math/linear-algebra";
import { UUID } from "molstar/lib/mol-util";

export interface FrameBufferSlot {
  frameIdx: number;
  timePs: number;
  x: Float32Array;
  y: Float32Array;
  z: Float32Array;
  boxMatrix?: Float32Array;
}

/**
 * Out-of-band slot holding the latest zero-copy Float32Array views.
 * Avoids deep equality checks on multi-megabyte typed arrays in StateTree params.
 */
let latestFrameSlot: FrameBufferSlot | null = null;

export function setLatestFrameSlot(slot: FrameBufferSlot | null): void {
  latestFrameSlot = slot;
}

function cellFromBoxMatrix(m: Float32Array): SpacegroupCell | null {
  const ax = m[0],
    ay = m[1],
    az = m[2];
  const bx = m[3],
    by = m[4],
    bz = m[5];
  const cx = m[6],
    cy = m[7],
    cz = m[8];

  const a = Math.hypot(ax, ay, az);
  const b = Math.hypot(bx, by, bz);
  const c = Math.hypot(cx, cy, cz);
  if (a < 1e-4 || b < 1e-4 || c < 1e-4) return null;

  const cosAlpha = Math.min(
    1,
    Math.max(-1, (bx * cx + by * cy + bz * cz) / (b * c)),
  );
  const cosBeta = Math.min(
    1,
    Math.max(-1, (ax * cx + ay * cy + az * cz) / (a * c)),
  );
  const cosGamma = Math.min(
    1,
    Math.max(-1, (ax * bx + ay * by + az * bz) / (a * b)),
  );

  return SpacegroupCell.create(
    "P 1",
    Vec3.create(a, b, c),
    Vec3.create(Math.acos(cosAlpha), Math.acos(cosBeta), Math.acos(cosGamma)),
  );
}

function applyFrameToModel(baseModel: Model, slot: FrameBufferSlot): Model {
  const atomCount = baseModel.atomicConformation.x.length;
  if (slot.x.length !== atomCount) {
    console.warn(
      `[mdview] Coordinate count mismatch: expected ${atomCount}, got ${slot.x.length}`,
    );
    return baseModel;
  }

  const nextConformation = {
    ...baseModel.atomicConformation,
    id: UUID.create22(),
    x: slot.x,
    y: slot.y,
    z: slot.z,
  };

  // Preserve cached secondary structure and explicit bond topology across frames
  // so Mol* skips DSSP and covalent bond perception during playback.
  const preservedStatic: Record<string, unknown> = {};
  const ssKey = SecondaryStructureProvider.descriptor.name;
  const bondKey = IndexPairBonds.Provider.descriptor.name;
  if (baseModel._staticPropertyData[ssKey] !== undefined) {
    preservedStatic[ssKey] = baseModel._staticPropertyData[ssKey];
  }
  if (baseModel._staticPropertyData[bondKey] !== undefined) {
    preservedStatic[bondKey] = baseModel._staticPropertyData[bondKey];
  }

  const nextModel: Model = {
    ...baseModel,
    modelNum: slot.frameIdx + 1,
    atomicConformation: nextConformation,
    _staticPropertyData: preservedStatic,
    _dynamicPropertyData: {},
  };

  if (slot.boxMatrix && slot.boxMatrix.length === 9) {
    const cell = cellFromBoxMatrix(slot.boxMatrix);
    if (cell) {
      ModelSymmetry.Provider.set(nextModel, {
        spacegroup: Spacegroup.create(cell),
        ncsOperators: undefined,
        assemblies: [],
        isNonStandardCrystalFrame: false,
      });
    }
  }

  return nextModel;
}

const MdviewTransform = StateTransformer.builderFactory("mdview");

export const UpdateModelCoordinates = MdviewTransform({
  name: "update-model-coordinates",
  display: { name: "MD Trajectory Coordinates" },
  from: PluginStateObject.Molecule.Model,
  to: PluginStateObject.Molecule.Model,
  params: {
    seq: PD.Numeric(0),
    frameIdx: PD.Numeric(0),
    timePs: PD.Numeric(0),
  },
})({
  apply({ a, params }) {
    return Task.create("Update MD Coordinates", async () => {
      const model = latestFrameSlot
        ? applyFrameToModel(a.data, latestFrameSlot)
        : a.data;
      return new PluginStateObject.Molecule.Model(model, {
        label: a.label,
        description: `Frame ${params.frameIdx} (${params.timePs.toFixed(1)} ps)`,
      });
    });
  },
  update({ a, b, newParams }) {
    return Task.create("Update MD Coordinates", async () => {
      if (!latestFrameSlot) return StateTransformer.UpdateResult.Unchanged;
      b.data = applyFrameToModel(a.data, latestFrameSlot);
      b.description = `Frame ${newParams.frameIdx} (${newParams.timePs.toFixed(1)} ps)`;
      return StateTransformer.UpdateResult.Updated;
    });
  },
});
