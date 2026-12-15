#!/usr/bin/env node
const { spawn } = require("node:child_process");

// Keep the Python implementation identical across clients. Pin the backend
// independently so an installed launcher always resolves the reviewed code.
const source = "git+https://github.com/maddivikash/content-proxy.git@631b0e0311751d8edaf9a0479d96f54a23318347";
const child = spawn("uvx", ["--python", ">=3.11", "--from", source, "ctxproxy-mcp"], {
  stdio: "inherit",
});

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => child.kill(signal));
}
child.on("error", (error) => {
  console.error(error.code === "ENOENT" ? "ctxproxy-mcp requires uvx on PATH. Install uv and retry." : error.message);
  process.exitCode = 1;
});
child.on("exit", (code, signal) => {
  process.exitCode = code ?? (signal === "SIGINT" ? 130 : 1);
});
