import { MdviewConnection } from "./connection.js";

export function createMdviewPlugin() {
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
            const data = connection.status();

            return {
              changed: false,
              data,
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
      ];
    },
  };
}
