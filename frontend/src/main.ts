import { createPluginUI } from "molstar/lib/mol-plugin-ui";
import { renderReact18 } from "molstar/lib/mol-plugin-ui/react18";
import { DefaultPluginUISpec } from "molstar/lib/mol-plugin-ui/spec";
import { PluginUIContext } from "molstar/lib/mol-plugin-ui/context";
import { StateObjectSelector } from "molstar/lib/mol-state";
import { PluginStateObject } from "molstar/lib/mol-plugin-state/objects";
import { StateTransforms } from "molstar/lib/mol-plugin-state/transforms";
import {
  FrameBufferSlot,
  StreamedTrajectory,
  clearFrameCache,
  setFrameRequestHandler,
  storeFrameSlot,
} from "./dynamic-coords";
import "molstar/lib/mol-plugin-ui/skin/dark.scss";

interface TopologyMeta {
  n_atoms: number;
  n_frames: number;
  dt_ps: number;
  title: string;
  cif: string;
}

const HEADER_BYTES = 52;
const MSG_TYPE_FRAME = 1;

class MdviewApp {
  private plugin!: PluginUIContext;
  private modelNode: StateObjectSelector<PluginStateObject.Molecule.Model> | null =
    null;
  private ws: WebSocket | null = null;
  private token: string;
  private nAtoms = 0;
  private pendingResolvers = new Map<
    number,
    Array<(slot: FrameBufferSlot) => void>
  >();
  private updateInFlight = false;
  private queuedFrameIdx: number | null = null;

  constructor() {
    const params = new URLSearchParams(window.location.search);
    this.token = params.get("token") ?? "";
  }

  async init(): Promise<void> {
    const container = document.getElementById("app")!;
    const spec = DefaultPluginUISpec();
    this.plugin = await createPluginUI({
      target: container,
      render: renderReact18,
      spec: {
        ...spec,
        layout: {
          initial: {
            isExpanded: false,
            showControls: false,
            controlsDisplay: "reactive",
          },
        },
      },
    });

    setFrameRequestHandler((frameIdx) => this.requestFrameFromDaemon(frameIdx));
    await this.loadTopology();
    this.connectWebSocket();
  }

  private async loadTopology(): Promise<void> {
    clearFrameCache();
    this.pendingResolvers.clear();
    await this.plugin.clear();

    const resp = await fetch(
      `/api/topology?token=${encodeURIComponent(this.token)}`,
    );
    if (!resp.ok) {
      throw new Error(`Failed to fetch topology: ${resp.status}`);
    }
    const topo: TopologyMeta = await resp.json();
    this.nAtoms = topo.n_atoms;
    document.title = `mdview — ${topo.title}`;

    const data = await this.plugin.builders.data.rawData(
      { data: topo.cif, label: topo.title },
      { state: { isGhost: true } },
    );
    const parsedTraj = await this.plugin.builders.structure.parseTrajectory(
      data,
      "mmcif",
    );
    const streamedTraj = await this.plugin
      .build()
      .to(parsedTraj)
      .apply(StreamedTrajectory, { frameCount: Math.max(1, topo.n_frames) })
      .commit();

    const model = await this.plugin.builders.structure.createModel(
      streamedTraj,
      { modelIndex: 0 },
    );
    this.modelNode = model;

    const structure =
      await this.plugin.builders.structure.createStructure(model);
    await this.plugin.builders.structure.representation.applyPreset(
      structure,
      "default",
    );
  }

  private requestFrameFromDaemon(frameIdx: number): Promise<FrameBufferSlot> {
    return new Promise((resolve) => {
      const list = this.pendingResolvers.get(frameIdx) ?? [];
      list.push(resolve);
      this.pendingResolvers.set(frameIdx, list);
      this.sendJson({ type: "seek", frame_idx: frameIdx });
    });
  }

  private connectWebSocket(): void {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}/ws?token=${encodeURIComponent(this.token)}`;
    const ws = new WebSocket(url);
    ws.binaryType = "arraybuffer";
    this.ws = ws;

    ws.onmessage = (event: MessageEvent) => {
      if (typeof event.data === "string") {
        const msg = JSON.parse(event.data) as { type: string };
        if (msg.type === "reload") {
          void this.loadTopology();
        }
        return;
      }
      if (event.data instanceof ArrayBuffer) {
        this.handleBinaryFrame(event.data);
      }
    };

    ws.onclose = () => {
      setTimeout(() => this.connectWebSocket(), 1000);
    };
  }

  private handleBinaryFrame(buf: ArrayBuffer): void {
    if (buf.byteLength < HEADER_BYTES) return;

    const view = new DataView(buf);
    const msgType = view.getUint32(0, true);
    if (msgType !== MSG_TYPE_FRAME) return;

    const frameIdx = view.getUint32(4, true);
    const timePs = view.getFloat64(8, true);
    const boxMatrix = new Float32Array(buf, 16, 9);

    const n = this.nAtoms;
    if (buf.byteLength < HEADER_BYTES + n * 12) return;

    const slot: FrameBufferSlot = {
      frameIdx,
      timePs,
      x: new Float32Array(buf, HEADER_BYTES, n),
      y: new Float32Array(buf, HEADER_BYTES + n * 4, n),
      z: new Float32Array(buf, HEADER_BYTES + n * 8, n),
      boxMatrix,
    };

    storeFrameSlot(slot);
    this.sendJson({ type: "ack", frame_idx: frameIdx });

    // If Mol*'s native slider requested this frame via getFrameAtIndex, resolve its Task
    const waiters = this.pendingResolvers.get(frameIdx);
    if (waiters && waiters.length > 0) {
      this.pendingResolvers.delete(frameIdx);
      for (const resolve of waiters) resolve(slot);
      return;
    }

    // Otherwise this frame was pushed externally (CLI / playback loop): sync ModelFromTrajectory
    void this.syncModelIndex(frameIdx);
  }

  private async syncModelIndex(frameIdx: number): Promise<void> {
    if (!this.modelNode) return;
    if (this.updateInFlight) {
      this.queuedFrameIdx = frameIdx;
      return;
    }
    this.updateInFlight = true;
    try {
      await this.plugin
        .build()
        .to(this.modelNode)
        .update(StateTransforms.Model.ModelFromTrajectory, () => ({
          modelIndex: frameIdx,
        }))
        .commit({ canUndo: false });
    } finally {
      this.updateInFlight = false;
      if (this.queuedFrameIdx !== null) {
        const nextIdx = this.queuedFrameIdx;
        this.queuedFrameIdx = null;
        void this.syncModelIndex(nextIdx);
      }
    }
  }

  private sendJson(payload: Record<string, unknown>): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload));
    }
  }
}

void new MdviewApp().init();
