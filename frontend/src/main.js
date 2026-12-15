// Browser entry point. The build stages this beside the upstream ES module.
async function start() {
  const root = document.getElementById("app");
  if (!root) throw new Error("Missing #app container");

  const { composeApp } = await import("./struct-viewer.js");
  // Start with a local, empty scene. Do not forward arbitrary query parameters
  // (especially a future mdview connection token) to the viewer URL loader.
  const { plugin, viewer, loaded } = await composeApp(root, "");

  // Same developer-console access as the upstream application.
  window.molstar = { plugin, viewer };
  document.dispatchEvent(new Event("struct-viewer:ready"));

  console.info("[mdview] Struct* initialized", {
    commands: typeof plugin.commands?.run === "function",
    runtimeMount: typeof plugin.extensions?.mount === "function",
  });

  await loaded;
}

start().catch((error) => {
  console.error("[mdview] Viewer startup failed", error);
  const notice = document.createElement("pre");
  notice.setAttribute("role", "alert");
  notice.textContent = `mdview could not start: ${error instanceof Error ? error.message : String(error)}`;
  document.body.append(notice);
});
