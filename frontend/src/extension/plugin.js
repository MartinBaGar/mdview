import { MdviewConnection } from "./connection.js";

export function createMdviewPlugin(hostPlugin) {
  const connection = new MdviewConnection();

  return {
    id: "mdview",
    title: "mdview",
    version: "0.1.0",
    connection,
    commands() {
      return [
        {
          id: "mdview.status",
          title: "Show mdview connection status",
          category: "mdview",
          effect: "read",
          async run() {
            return {
              changed: false,
              data: connection.status(),
            };
          },
        },
        {
          id: "mdview.disconnect",
          title: "Disconnect mdview daemon",
          category: "mdview",
          effect: "write",
          async run() {
            connection.disconnect();
            return {
              changed: true,
              data: connection.status(),
            };
          },
        },
        {
          id: "mdview.attach-current",
          title: "Attach current structure to Python",
          category: "mdview",
          effect: "output",
          async run() {
            const exported = await hostPlugin.commands.run("export.models", {
              format: "mmcif",
              selection: false,
            });

            if (!exported.ok) {
              throw new Error(
                exported.message || "Could not export the current structure",
              );
            }

            const attached = await connection.attachCurrent(exported.value);

            return {
              changed: false,
              data: attached,
              message: `Attached ${attached.filename || "current structure"}`,
            };
          },
        },
      ];
    },
  };
}
