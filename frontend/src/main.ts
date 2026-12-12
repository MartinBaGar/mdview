import { createPluginUI } from "molstar/lib/mol-plugin-ui";
import { renderReact18 } from "molstar/lib/mol-plugin-ui/react18";
import { DefaultPluginUISpec } from "molstar/lib/mol-plugin-ui/spec";
import { PluginUIContext } from "molstar/lib/mol-plugin-ui/context";
import { StateObjectSelector } from "molstar/lib/mol-state";
import { PluginStateObject } from "molstar/lib/mol-plugin-state/objects";
import { UpdateModelCoordinates, setLatestFrameSlot } from "./dynamic-coords";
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
  private coordsNode: StateObjectSelector<PluginStateObject.Molecule.Model> | null =
    null;
  private ws: WebSocket | null = null;
  private token: string;
  private nAtoms = 0;
  private nFrames = 1;
  private isPlaying = false;
  private seq = 0;
  private updateInFlight = false;
  private pendingBuffer: ArrayBuffer | null = null;

  private playBtn = document.getElementById("md-play-btn") as HTMLButtonElement;
  private scrubber = document.getElementById("md-scrubber") as HTMLInputElement;
  private metaLabel = document.getElementById("md-meta") as HTMLSpanElement;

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

    this.bindHud();
    await this.loadTopology();
    this.connectWebSocket();
  }

  private bindHud(): void {
    this.playBtn.addEventListener("click", () => {
      this.isPlaying = !this.isPlaying;
      this.playBtn.textContent = this.isPlaying ? "Pause" : "Play";
      this.sendJson({ type: this.isPlaying ? "play" : "pause", fps: 30 });
    });

    this.scrubber.addEventListener("input", () => {
      const frameIdx = Number(this.scrubber.value);
      this.sendJson({ type: "seek", frame_idx: frameIdx });
    });
  }

  private async loadTopology(): Promise<void> {
    setLatestFrameSlot(null);
    await this.plugin.clear();

    const resp = await fetch(
      `/api/topology?token=${encodeURIComponent(this.token)}`,
    );
    if (!resp.ok) {
      throw new Error(`Failed to fetch topology: ${resp.status}`);
    }
    const topo: TopologyMeta = await resp.json();
    this.nAtoms = topo.n_atoms;
    this.nFrames = Math.max(1, topo.n_frames);
    document.title = `mdview — ${topo.title}`;

    this.scrubber.max = String(Math.max(0, this.nFrames - 1));
    this.scrubber.value = "0";
    this.scrubber.disabled = this.nFrames <= 1;
    this.playBtn.disabled = this.nFrames <= 1;
    this.updateHudText(0, 0);

    const data = await this.plugin.builders.data.rawData(
      { data: topo.cif, label: topo.title },
      { state: { isGhost: true } },
    );
    const trajectory = await this.plugin.builders.structure.parseTrajectory(
      data,
      "mmcif",
    );
    const baseModel = await this.plugin.builders.structure.createModel(
      trajectory,
      { modelIndex: 0 },
    );

    const dynamicModel = await this.plugin
      .build()
      .to(baseModel)
      .apply(UpdateModelCoordinates, { seq: 0, frameIdx: 0, timePs: 0 })
      .commit();

    this.coordsNode = dynamicModel;

    const structure =
      await this.plugin.builders.structure.createStructure(dynamicModel);
    await this.plugin.builders.structure.representation.applyPreset(
      structure,
      "default",
    );
  }

  private connectWebSocket(): void {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}/ws?token=${encodeURIComponent(this.token)}`;
    const ws = new WebSocket(url);
    ws.binaryType = "arraybuffer";
    this.ws = ws;

    ws.onmessage = (event: MessageEvent) => {
      if (typeof event.data === "string") {
        this.handleControlMessage(JSON.parse(event.data));
        return;
      }
      if (event.data instanceof ArrayBuffer) {
        this.enqueueBinaryFrame(event.data);
      }
    };

    ws.onclose = () => {
      setTimeout(() => this.connectWebSocket(), 1000);
    };
  }

  private handleControlMessage(msg: { type: string; playing?: boolean }): void {
    if (msg.type === "reload") {
      this.isPlaying = false;
      this.playBtn.textContent = "Play";
      void this.loadTopology();
    } else if (msg.type === "state" && typeof msg.playing === "boolean") {
      this.isPlaying = msg.playing;
      this.playBtn.textContent = this.isPlaying ? "Pause" : "Play";
    }
  }

  private enqueueBinaryFrame(buf: ArrayBuffer): void {
    if (this.updateInFlight) {
      // Coalesce intermediate frames if GPU upload is still running
      this.pendingBuffer = buf;
      return;
    }
    void this.applyBinaryFrame(buf);
  }

  private async applyBinaryFrame(buf: ArrayBuffer): Promise<void> {
    if (!this.coordsNode || buf.byteLength < HEADER_BYTES) return;

    const view = new DataView(buf);
    const msgType = view.getUint32(0, true);
    if (msgType !== MSG_TYPE_FRAME) return;

    const frameIdx = view.getUint32(4, true);
    const timePs = view.getFloat64(8, true);
    const boxMatrix = new Float32Array(buf, 16, 9);

    const n = this.nAtoms;
    const expectedBytes = HEADER_BYTES + n * 12;
    if (buf.byteLength < expectedBytes) return;

    // Zero-copy Structure-of-Arrays (SoA) views directly into incoming ArrayBuffer
    const x = new Float32Array(buf, HEADER_BYTES, n);
    const y = new Float32Array(buf, HEADER_BYTES + n * 4, n);
    const z = new Float32Array(buf, HEADER_BYTES + n * 8, n);

    this.updateInFlight = true;
    try {
      this.seq += 1;
      setLatestFrameSlot({ frameIdx, timePs, x, y, z, boxMatrix });
      await this.plugin
        .build()
        .to(this.coordsNode)
        .update(UpdateModelCoordinates, () => ({
          seq: this.seq,
          frameIdx,
          timePs,
        }))
        .commit({ canUndo: false });

      this.scrubber.value = String(frameIdx);
      this.updateHudText(frameIdx, timePs);
      this.sendJson({ type: "ack", frame_idx: frameIdx });
    } finally {
      this.updateInFlight = false;
      if (this.pendingBuffer) {
        const next = this.pendingBuffer;
        this.pendingBuffer = null;
        void this.applyBinaryFrame(next);
      }
    }
  }

  private updateHudText(frameIdx: number, timePs: number): void {
    this.metaLabel.textContent = `Frame ${frameIdx + 1} / ${this.nFrames} · ${timePs.toFixed(1)} ps`;
  }

  private sendJson(payload: Record<string, unknown>): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload));
    }
  }
}

void new MdviewApp().init();
