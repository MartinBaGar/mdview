export class MdviewConnection {
  constructor() {
    this.baseUrl = null;
    this.token = null;
    this.statusValue = {
      connection: "disconnected",
      managedSources: 0,
    };
  }

  configureFromLocation() {
    const params = new URLSearchParams(window.location.search);
    const token = params.get("token");
    if (!token) return false;

    this.baseUrl = window.location.origin;
    this.token = token;
    return true;
  }

  async refresh() {
    if (!this.baseUrl || !this.token) {
      this.statusValue = {
        connection: "disconnected",
        managedSources: 0,
      };
      return this.statusValue;
    }

    const response = await fetch(
      `${this.baseUrl}/api/status?token=${encodeURIComponent(this.token)}`,
      { cache: "no-store" },
    );

    if (!response.ok) {
      this.statusValue = {
        connection: "error",
        managedSources: 0,
      };
      throw new Error(`mdview status request failed: ${response.status}`);
    }

    const daemon = await response.json();
    this.statusValue = {
      connection: "connected",
      managedSources: daemon.loaded ? 1 : 0,
      daemon,
    };
    return this.statusValue;
  }

  disconnect() {
    this.baseUrl = null;
    this.token = null;
    this.statusValue = {
      connection: "disconnected",
      managedSources: 0,
    };
  }

  status() {
    return this.statusValue;
  }
}
