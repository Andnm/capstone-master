// Runtime validation of API responses against the generated schema
import { SCHEMA } from "./validate-schema";

export type Endpoint = "config" | "hotels" | "forecast" | "hotelier" | "model-info" | "preview/info" | "preview/forecast" | "preview/hotelier";

type Base = { nullable: boolean; optional?: boolean };
export type Shape =
  | (Base & { kind: "string" | "number" | "boolean" })
  | (Base & { kind: "enum"; values: (string | number | boolean)[] })
  | (Base & { kind: "array"; item: Shape })
  | (Base & { kind: "record"; value: Shape })
  | (Base & { kind: "object"; props: Record<string, Shape> });

export const LENGTHS: Record<string, number> = {
  "horizons[].evidence.validationLiftPct": 3,
  "horizons[].evidence.testLiftPct": 3,
  "horizons[].routing[].ci95": 2,
  "horizons[].validation.ci95Pct": 2,
  "horizons[].test.ci95Pct": 2,
  "decision.meanSavingCi95Vnd": 2,
  "decision.differenceCi95Vnd": 2,
  "h14Comparison.fixedCi95Pct": 2,
  "h14Comparison.xgbCi95Pct": 2,
  "h14Comparison.differenceCi95Vnd": 2,
};

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

function check(shape: Shape, value: unknown, path: string): boolean {
  if (value === null) return shape.nullable;
  switch (shape.kind) {
    case "string": return typeof value === "string";
    case "number": return typeof value === "number" && Number.isFinite(value);
    case "boolean": return typeof value === "boolean";
    case "enum": return shape.values.includes(value as string | number | boolean);
    case "array": {
      if (!Array.isArray(value)) return false;
      const fixed = LENGTHS[path];
      if (fixed !== undefined && value.length !== fixed) return false;
      return value.every((item) => check(shape.item, item, `${path}[]`));
    }
    case "record": return isObj(value) && Object.values(value).every((item) => check(shape.value, item, `${path}{}`));
    case "object": {
      if (!isObj(value)) return false;
      for (const [key, prop] of Object.entries(shape.props)) {
        if (!(key in value) || value[key] === undefined) {
          if (prop.optional) continue;
          return false;
        }
        if (!check(prop, value[key], path === "" ? key : `${path}.${key}`)) return false;
      }
      return true;
    }
  }
}

export function validateBody(endpoint: Endpoint, body: unknown): boolean {
  return isObj(body) && check(SCHEMA[endpoint], body, "");
}
