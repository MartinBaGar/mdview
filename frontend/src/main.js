async function mountMdview(plugin) {
  // Load separately: a broken optional extension must not prevent viewing.
  const { createMdviewPlugin } = await import("./extension/plugin.js");
  const extension = createMdviewPlugin();
  const unmount = await plugin.extensions.mount(extension);
  const status = () => plugin.commands.run("mdview.status", {});

  extension.connection.configureFromLocation();
  if (extension.connection.baseUrl) {
    try {
      await extension.connection.refresh();
    } catch (error) {
      console.warn("[mdview] Daemon connection unavailable", error);
    }
  }
  try {
    const result = await status();
    window.mdview = {
      status,
      connection: extension.connection,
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
