#!/usr/bin/env node
// Compare the TypeScript response shapes with the backend models
import path from "node:path";
import { fileURLToPath } from "node:url";
import { shapesFor } from "./ts-shape-lib.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const typesPath = args[0] && args[0].endsWith(".ts") ? path.resolve(args.shift()) : path.resolve(here, "..", "types.ts");
process.stdout.write(JSON.stringify(shapesFor(typesPath, args)));
