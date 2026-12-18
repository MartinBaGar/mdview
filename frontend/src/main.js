function createAttachCurrent(plugin, connection) {
  let pending = null;

  async function attach() {
    if (!connection.baseUrl || !connection.token) {
      return {
        ok: false,
        code: "disconnected",
        message: "Connect to mdview first.",
      };
    }

    let stage = "Export";
    try {
      const exported = await plugin.commands.run("export.models", {
        format: "mmcif",
        selection: false,
      });
      if (exported?.ok === false) return exported;
      const file = exported?.value;
      if (!file?.bytes?.byteLength) {
        throw new Error("The viewer did not return a non-empty mmCIF file.");
      }

      // The export has finished. Upload directly, outside the command runner.
      // connection.attachCurrent also refreshes daemon status after upload.
      stage = "Upload or status refresh";
      const attached = await connection.attachCurrent(file);
      if (!attached?.source_id) {
        throw new Error("The daemon response did not contain a source_id.");
      }
      return {
        ok: true,
        value: attached,
        result: { changed: false, data: attached },
        message: `Attached ${attached.filename || file.name || "current structure"}`,
      };
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      return { ok: false, code: "failed", message: `${stage}: ${detail}` };
    }
  }

  return function attachCurrent() {
    // Concurrent clicks share one export/upload. Never retry a POST automatically.
    if (!pending) {
      pending = attach().finally(() => {
        pending = null;
      });
    }
    return pending;
  };
}

async function mountMdview(plugin) {
  // Load separately: a broken optional extension must not prevent viewing.
  const { createMdviewPlugin } = await import("./extension/plugin.js");
  const extension = createMdviewPlugin(plugin);
  const unmount = await plugin.extensions.mount(extension);
  const connection = extension.connection;
  const status = () => plugin.commands.run("mdview.status", {});

  try {
    connection.configureFromLocation();
    if (connection.baseUrl) {
      try {
        await connection.refresh();
      } catch (error) {
        console.warn("[mdview] Daemon connection unavailable", error);
      }
    }
    const result = await status();
    window.mdview = {
      status,
      connection,
      attachCurrent: createAttachCurrent(plugin, connection),
      async unmount() {
        await unmount();
        delete window.mdview;
      },
    };
    console.info("[mdview] Extension ready", result.value);
  } catch (error) {
    await unmount();
    throw error;
  }
}

async function start() {
  let app;
  try {
    const root = document.getElementById("app");
    if (!root) throw new Error("Missing #app container");
    const { composeApp } = await import("./struct-viewer.js");
    // Never pass mdview connection parameters to the native URL loader.
    app = await composeApp(root, "");
    window.molstar = { plugin: app.plugin, viewer: app.viewer };
  } finally {
    document.dispatchEvent(new Event("struct-viewer:ready"));
  }

  await app.loaded;
  try {
    await mountMdview(app.plugin);
  } catch (error) {
    console.error(
      "[mdview] Extension unavailable; native viewer still active.",
      error,
    );
  }
}

start().catch((error) => {
  console.error("[mdview] Viewer startup failed", error);
  const notice = document.createElement("pre");
  notice.setAttribute("role", "alert");
  notice.textContent = `mdview could not start: ${error instanceof Error ? error.message : String(error)}`;
  document.body.append(notice);
});
