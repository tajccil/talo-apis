// Turn the backend's live OpenAPI spec (GET /api/openapi.json) into the
// EndpointGroup[] shape the API Explorer already renders. This is what makes the
// Explorer AUTO-DISCOVER every registered route: the backend derives the spec
// from app.url_map at request time, so a newly-added blueprint appears here with
// no manual catalog edit. The static API_CATALOG remains only as an offline
// fallback (see ApiExplorer) if the spec can't be fetched.

import { Endpoint, EndpointGroup, HttpMethod, QueryParam } from "./apiCatalog";

const HTTP_METHODS: HttpMethod[] = ["GET", "POST", "PUT", "PATCH", "DELETE"];

interface OpenApiParam {
  name: string;
  in: "path" | "query" | string;
  description?: string;
  schema?: { example?: unknown; enum?: unknown[]; type?: string };
}
interface OpenApiOperation {
  summary?: string;
  tags?: string[];
  security?: unknown[];
  parameters?: OpenApiParam[];
  requestBody?: { content?: Record<string, { schema?: OpenApiSchema }> };
}
interface OpenApiSchema {
  type?: string;
  format?: string;
  properties?: Record<string, OpenApiSchema>;
  required?: string[];
  items?: OpenApiSchema;
  example?: unknown;
  enum?: unknown[];
}
export interface OpenApiSpec {
  paths: Record<string, Record<string, OpenApiOperation>>;
  tags?: { name: string; description?: string }[];
}

// OpenAPI writes path params as {name}; the Explorer UI reads :name.
function toColonPath(path: string): string {
  return path.replace(/\{([^}]+)\}/g, ":$1");
}

function paramNote(p: OpenApiParam): QueryParam {
  const enumVals = p.schema?.enum;
  return {
    name: p.name,
    placeholder: p.schema?.example != null ? String(p.schema.example)
      : Array.isArray(enumVals) && enumVals.length ? String(enumVals[0]) : p.name,
    note: p.description || (Array.isArray(enumVals) ? `one of: ${enumVals.join(", ")}` : undefined),
  };
}

// A representative value for a schema, used to prefill the JSON body editor.
function exampleFor(schema: OpenApiSchema | undefined): unknown {
  if (!schema) return null;
  if (schema.example !== undefined) return schema.example;
  if (Array.isArray(schema.enum) && schema.enum.length) return schema.enum[0];
  switch (schema.type) {
    case "string": return schema.format === "date" ? "2026-01-01" : "";
    case "integer":
    case "number": return 0;
    case "boolean": return false;
    case "array": return [];
    case "object": {
      const out: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(schema.properties || {})) out[k] = exampleFor(v);
      return out;
    }
    default: return null;
  }
}

function jsonBody(op: OpenApiOperation): { bodyExample?: string; multipart?: Endpoint["multipart"] } {
  const content = op.requestBody?.content;
  if (!content) return {};
  if (content["multipart/form-data"]) {
    const props = content["multipart/form-data"].schema?.properties || {};
    let fileField = "file";
    const extraFields: QueryParam[] = [];
    for (const [k, v] of Object.entries(props)) {
      if (v.format === "binary") fileField = k;
      else extraFields.push({ name: k });
    }
    return { multipart: { fileField, extraFields: extraFields.length ? extraFields : undefined } };
  }
  const jsonSchema = content["application/json"]?.schema;
  if (!jsonSchema) return {};
  return { bodyExample: JSON.stringify(exampleFor(jsonSchema), null, 2) };
}

export function specToGroups(spec: OpenApiSpec): EndpointGroup[] {
  const tagBlurb = new Map<string, string>();
  for (const t of spec.tags || []) tagBlurb.set(t.name, t.description || "");

  const byTag = new Map<string, Endpoint[]>();
  for (const [rawPath, methods] of Object.entries(spec.paths || {})) {
    for (const [rawMethod, op] of Object.entries(methods)) {
      const method = rawMethod.toUpperCase() as HttpMethod;
      if (!HTTP_METHODS.includes(method)) continue;
      const params = op.parameters || [];
      const { bodyExample, multipart } = jsonBody(op);
      const ep: Endpoint = {
        method,
        path: toColonPath(rawPath),
        summary: op.summary || "",
        auth: Array.isArray(op.security) && op.security.length > 0,
        pathParams: params.filter((p) => p.in === "path").map(paramNote),
        query: params.filter((p) => p.in === "query").map(paramNote),
        bodyExample,
        multipart,
      };
      const tag = op.tags?.[0] || "other";
      (byTag.get(tag) || byTag.set(tag, []).get(tag)!).push(ep);
    }
  }

  return [...byTag.entries()]
    .map(([name, endpoints]) => ({
      name,
      blurb: tagBlurb.get(name) || "",
      endpoints: endpoints.sort((a, b) =>
        a.path === b.path ? a.method.localeCompare(b.method) : a.path.localeCompare(b.path)),
    }))
    .sort((a, b) => a.name.localeCompare(b.name));
}

/** Fetch the live spec and transform it; returns null if it can't be loaded. */
export async function loadLiveCatalog(): Promise<EndpointGroup[] | null> {
  try {
    const res = await fetch("/api/openapi.json", { credentials: "include" });
    if (!res.ok) return null;
    const spec = (await res.json()) as OpenApiSpec;
    const groups = specToGroups(spec);
    return groups.length ? groups : null;
  } catch {
    return null;
  }
}
