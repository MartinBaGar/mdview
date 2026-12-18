export class MdviewConnection {
  constructor() {
    this.baseUrl = null;
    this.token = null;
    this.statusValue = {
      connection: "disconnected",
      managedSources: 0,
      attachments: [],
    };
  }

  configureFromLocation() {
    const params = new URLSearchParams(window.location.search);
    const token = params.get("token");

    if (!token) {
      this.baseUrl = null;
      this.token = null;
      return false;
    }

    this.baseUrl = window.location.origin;
    this.token = token;
    return true;
  }

  async refresh() {
    if (!this.baseUrl || !this.token) {
      this.statusValue = {
        connection: "disconnected",
        managedSources: 0,
        attachments: [],
      };
      return this.statusValue;
    }

    const response = await fetch(
      `${this.baseUrl}/api/status?token=${encodeURIComponent(this.token)}`,
    );
    if (!response.ok) {
      throw new Error(`Status request failed (${response.status})`);
    }

    const daemon = await response.json();
    const attachments = Array.isArray(daemon.attachments)
      ? daemon.attachments
      : [];
    const managedSources = Number.isInteger(daemon.managed_sources)
      ? daemon.managed_sources
      : (daemon.loaded ? 1 : 0) + attachments.length;

    this.statusValue = {
      connection: "connected",
      managedSources,
      attachments,
      daemon,
    };
    return this.statusValue;
  }

  async attachCurrent(file) {
    if (!this.baseUrl || !this.token) {
      throw new Error("The mdview daemon is not configured");
    }
    if (!file || !file.bytes) {
      throw new Error("The export command did not return a StructFile");
    }

    const bytes =
      file.bytes instanceof Uint8Array
        ? file.bytes
        : new Uint8Array(file.bytes);

    const response = await fetch(
      `${this.baseUrl}/api/attach?token=${encodeURIComponent(this.token)}`,
      {
        method: "POST",
        headers: {
          "Content-Type": "chemical/x-mmcif",
          "X-Mdview-Filename": file.name || "attached.mmcif",
        },
        body: bytes,
      },
    );

    let payload = null;
    try {
      payload = await response.json();
    } catch {
      // Use the HTTP status below if the daemon did not return JSON.
    }

    if (!response.ok || payload?.ok === false) {
      throw new Error(payload?.detail || `Attach failed (${response.status})`);
    }

    const result = payload?.result ?? payload;
    await this.refresh();
    return result;
  }

  disconnect() {
    this.baseUrl = null;
    this.token = null;
    this.statusValue = {
      connection: "disconnected",
      managedSources: 0,
      attachments: [],
    };
  }

  status() {
    return this.statusValue;
  }
}
