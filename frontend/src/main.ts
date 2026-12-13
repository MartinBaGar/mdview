import { createPluginUI } from "molstar/lib/mol-plugin-ui";
import { renderReact18 } from "molstar/lib/mol-plugin-ui/react18";
import { DefaultPluginUISpec } from "molstar/lib/mol-plugin-ui/spec";
import { PluginUIContext } from "molstar/lib/mol-plugin-ui/context";
import { StateObjectSelector } from "molstar/lib/mol-state";
import { PluginStateObject } from "molstar/lib/mol-plugin-state/objects";
import { StateTransforms } from "molstar/lib/mol-plugin-state/transforms";
import { Frame } from "molstar/lib/mol-model/structure/coordinates/coordinates";
import {
  StreamedTrajectory,
  clearFrameCache,
  setFrameRequestHandler,
  toCoordinateFrame,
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
const RECONNECT_DELAY_MS = 1000;

class MdviewApp {
  private plugin!: PluginUIContext;

  private coordsDecoratorNode: StateObjectSelector<PluginStateObject.Molecule.Model> | null =
    null;

  private ws: WebSocket | null = null;
  private reconnectTimer: number | null = null;
  private loadingTopology = false;
  private topologyGeneration = 0;

  private readonly token: string;
  private nAtoms = 0;
  private nFrames = 1;

  private updateInFlight = false;
  private queuedUpdate: { frameIdx: number; frame: Frame } | null = null;
  private uiRequestedFrameIdx: number | null = null;
  private lastAppliedFrameIdx = -1;

  constructor() {
    const params = new URLSearchParams(window.location.search);
    this.token = params.get("token") ?? "";
  }

  async init(): Promise<void> {
    const container = document.getElementById("app");
    if (!container) {
      throw new Error("Missing #app element");
    }

    const spec = DefaultPluginUISpec();
    this.plugin = await createPluginUI({
      target: container,
      render: renderReact18,
      spec: {
        ...spec,
        layout: {
          initial: {
            isExpanded: false,
            // Keep the Mol* viewport clean, but trajectory controls remain
            // available through Mol*'s normal controls when enabled by Mol*.
            showControls: false,
            controlsDisplay: "reactive",
          },
        },
      },
    });

    setFrameRequestHandler((frameIdx) => {
      const clamped = this.clampFrameIndex(frameIdx);
      this.uiRequestedFrameIdx = clamped;
      this.sendJson({ type: "seek", frame_idx: clamped });
    });

    await this.loadTopology();
    this.connectWebSocket();
  }

  private clampFrameIndex(frameIdx: number): number {
    if (!Number.isFinite(frameIdx)) return 0;
    return Math.max(0, Math.min(Math.trunc(frameIdx), this.nFrames - 1));
  }

  private async loadTopology(): Promise<void> {
    if (this.loadingTopology) return;
    this.loadingTopology = true;
    const generation = ++this.topologyGeneration;

    try {
      clearFrameCache();
      this.coordsDecoratorNode = null;
      this.queuedUpdate = null;
      this.uiRequestedFrameIdx = null;
      this.updateInFlight = false;
      this.lastAppliedFrameIdx = -1;

      await this.plugin.clear();

      const response = await fetch(
        `/api/topology?token=${encodeURIComponent(this.token)}`,
        { cache: "no-store" },
      );
      if (!response.ok) {
        throw new Error(`Failed to fetch topology: ${response.status}`);
      }

      const topo = (await response.json()) as TopologyMeta;
      if (generation !== this.topologyGeneration) return;

      this.nAtoms = topo.n_atoms;
      this.nFrames = Math.max(1, topo.n_frames);
      document.title = `mdview — ${topo.title}`;

      const data = await this.plugin.builders.data.rawData(
        { data: topo.cif, label: topo.title },
        { state: { isGhost: true } },
      );

      const parsedTrajectory =
        await this.plugin.builders.structure.parseTrajectory(data, "mmcif");

      if (this.nFrames <= 1) {
        await this.plugin.builders.structure.hierarchy.applyPreset(
          parsedTrajectory,
          "default",
        );
        return;
      }

      // Give Mol* a trajectory whose frameCount is known immediately. The
      // actual coordinates are supplied later by ModelWithCoordinates from the
      // WebSocket stream.
      const streamedTrajectory = await this.plugin
        .build()
        .to(parsedTrajectory)
        .apply(StreamedTrajectory, { frameCount: this.nFrames })
        .commit();

      const preset = await this.plugin.builders.structure.hierarchy.applyPreset(
        streamedTrajectory,
        "default",
      );

      if (!preset?.model) {
        throw new Error("Mol* did not create a model for the trajectory");
      }

      // Insert the coordinate decorator between the model and its structure
      // descendants. Updating this node replaces the coordinates used by all
      // dependent representations without rebuilding the whole hierarchy.
      this.coordsDecoratorNode = await this.plugin
        .build()
        .to(preset.model)
        .insert(StateTransforms.Model.ModelWithCoordinates, {
          frameIndex: 0,
          frameCount: this.nFrames,
          atomicCoordinateFrame: undefined,
        })
        .commit();
    } finally {
      this.loadingTopology = false;
    }
  }

  private connectWebSocket(): void {
    if (
      this.ws &&
      (this.ws.readyState === WebSocket.OPEN ||
        this.ws.readyState === WebSocket.CONNECTING)
    ) {
      return;
    }

    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${protocol}//${window.location.host}/ws?token=${encodeURIComponent(this.token)}`;
    const ws = new WebSocket(url);
    ws.binaryType = "arraybuffer";
    this.ws = ws;

    ws.onopen = () => {
      console.info("[mdview] WebSocket connected");
    };

    ws.onmessage = (event: MessageEvent<string | ArrayBuffer>) => {
      if (typeof event.data === "string") {
        this.handleJsonMessage(event.data);
      } else if (event.data instanceof ArrayBuffer) {
        this.handleBinaryFrame(event.data);
      }
    };

    ws.onerror = (event) => {
      console.error("[mdview] WebSocket error", event);
    };

    ws.onclose = (event) => {
      console.warn(
        `[mdview] WebSocket closed: code=${event.code} reason=${event.reason || "none"}`,
      );
      if (this.ws === ws) this.ws = null;
      this.scheduleReconnect();
    };
  }

  private scheduleReconnect(): void {
    if (this.reconnectTimer !== null) return;

    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = null;
      this.connectWebSocket();
    }, RECONNECT_DELAY_MS);
  }

  private handleJsonMessage(raw: string): void {
    let message: { type?: string };
    try {
      message = JSON.parse(raw) as { type?: string };
    } catch (error) {
      console.error("[mdview] Invalid WebSocket JSON message", error);
      return;
    }

    switch (message.type) {
      case "reload":
        void this.loadTopology().catch((error) => {
          console.error("[mdview] Failed to reload topology", error);
        });
        break;
      case "clear_cache":
        clearFrameCache();
        break;
      case "state":
        // State is currently controlled by the daemon/Mol* UI. No local action
        // is required here, but accepting the message keeps the protocol open
        // for future play/pause indicators.
        break;
    }
  }

  private handleBinaryFrame(buf: ArrayBuffer): void {
    if (buf.byteLength < HEADER_BYTES) {
      console.warn("[mdview] Ignoring undersized frame packet");
      return;
    }

    const view = new DataView(buf);
    const messageType = view.getUint32(0, true);
    if (messageType !== MSG_TYPE_FRAME) return;

    const frameIdx = view.getUint32(4, true);
    const timePs = view.getFloat64(8, true);
    const boxMatrix = new Float32Array(buf, 16, 9);

    const n = this.nAtoms;
    const expectedBytes = HEADER_BYTES + n * 3 * Float32Array.BYTES_PER_ELEMENT;
    if (buf.byteLength < expectedBytes) {
      console.warn(
        `[mdview] Ignoring truncated frame packet: got ${buf.byteLength}, expected at least ${expectedBytes}`,
      );
      return;
    }

    const frame = toCoordinateFrame({
      frameIdx,
      timePs,
      x: new Float32Array(buf, HEADER_BYTES, n),
      y: new Float32Array(buf, HEADER_BYTES + n * 4, n),
      z: new Float32Array(buf, HEADER_BYTES + n * 8, n),
      boxMatrix,
    });

    this.sendJson({ type: "ack", frame_idx: frameIdx });

    if (this.nFrames <= 1) return;

    const requested = this.uiRequestedFrameIdx;
    if (requested !== null && frameIdx !== requested) {
      // During an explicit seek, do not let an older playback packet overwrite
      // the requested frame.
      return;
    }

    if (requested === frameIdx) {
      this.uiRequestedFrameIdx = null;
    }

    void this.applyFrameToStateTree(frameIdx, frame);
  }

  private async applyFrameToStateTree(
    frameIdx: number,
    frame: Frame,
  ): Promise<void> {
    const decorator = this.coordsDecoratorNode;
    if (!decorator) return;

    if (frameIdx === this.lastAppliedFrameIdx && !this.updateInFlight) {
      return;
    }

    if (this.updateInFlight) {
      // Keep only the newest frame. This prevents Mol* state updates from
      // queueing faster than they can be committed.
      this.queuedUpdate = { frameIdx, frame };
      return;
    }

    this.updateInFlight = true;

    try {
      const update = this.plugin.build();
      update
        .to(decorator)
        .update(StateTransforms.Model.ModelWithCoordinates, () => ({
          frameIndex: frameIdx,
          frameCount: this.nFrames,
          atomicCoordinateFrame: frame,
        }));

      await update.commit({ canUndo: false });
      this.lastAppliedFrameIdx = frameIdx;
    } catch (error) {
      console.error(`[mdview] Failed to apply frame ${frameIdx}`, error);
    } finally {
      this.updateInFlight = false;

      if (this.queuedUpdate !== null) {
        const next = this.queuedUpdate;
        this.queuedUpdate = null;
        void this.applyFrameToStateTree(next.frameIdx, next.frame);
      }
    }
  }

  private sendJson(payload: Record<string, unknown>): void {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload));
    }
  }
}

void new MdviewApp().init().catch((error) => {
  console.error("[mdview] Initialization failed", error);
});
