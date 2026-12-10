"use client";
/**
 * A published form, rendered (S06 §3.2/§3.5).
 *
 * The schema travels with the Way (`procedures.human_forms`), so the person answering does not have to read Markdown
 * to know what is being asked, and the server can validate the same document it renders. This component is the one
 * renderer: the review console submits the object to `/v1/review/jobs/{id}/answer`, and the room panel — whose route
 * takes text — uses `summarize()` for the same answers.
 *
 * Deliberately small: `string` (a textarea when it is long), `number`/`integer`, `boolean`, and `enum`. A schema that
 * uses anything else renders a text field rather than guessing, and `{}` (no schema) means the caller should show a
 * plain box instead — `hasFields()` is what they check.
 */
import { useState } from "react";

type Property = {
  type?: string | string[];
  title?: string;
  description?: string;
  enum?: unknown[];
  format?: string;
  maxLength?: number;
  default?: unknown;
};

export type FormSchema = {
  type?: string;
  required?: string[];
  properties?: Record<string, Property>;
};

function properties(schema?: FormSchema | null): [string, Property][] {
  const props = schema?.properties;
  if (!props || typeof props !== "object") return [];
  return Object.entries(props).filter(([, value]) => value && typeof value === "object");
}

/** True when this schema asks anything at all. A step with `{}` gets the plain text box instead. */
export function hasFields(schema?: FormSchema | null): boolean {
  return properties(schema).length > 0;
}

function labelOf(name: string, prop: Property): string {
  if (prop.title) return prop.title;
  const spaced = name.replace(/[_-]+/g, " ").trim();
  return spaced ? spaced[0].toUpperCase() + spaced.slice(1) : name;
}

function typeOf(prop: Property): string {
  const declared = Array.isArray(prop.type) ? prop.type.find((t) => t !== "null") : prop.type;
  if (declared) return declared;
  if (prop.enum?.length) return "enum";
  return "string";
}

function initial(schema?: FormSchema | null): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [name, prop] of properties(schema)) {
    if (prop.default !== undefined) out[name] = prop.default;
  }
  return out;
}

/**
 * The answers as text, for a route that only accepts a note. A one-field form sends that field's value verbatim —
 * the common case is "what did you decide?", where the value *is* the answer.
 */
export function summarize(payload: Record<string, unknown>, schema?: FormSchema | null): string {
  const fields = properties(schema);
  if (fields.length === 1) {
    const [name] = fields[0];
    const value = payload[name];
    if (typeof value === "string") return value;
    if (value !== undefined && value !== null) return String(value);
  }
  return fields
    .filter(([name]) => payload[name] !== undefined && payload[name] !== "")
    .map(([name, prop]) => `${labelOf(name, prop)}: ${String(payload[name])}`)
    .join("\n");
}

export default function HumanForm({ schema, busy, error, submitLabel = "Submit", onSubmit }: {
  schema?: FormSchema | null;
  busy?: boolean;
  error?: string | null;
  submitLabel?: string;
  onSubmit: (payload: Record<string, unknown>, note: string) => void;
}) {
  const fields = properties(schema);
  const required = new Set(schema?.required || []);
  const [values, setValues] = useState<Record<string, unknown>>(() => initial(schema));
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  const set = (name: string, value: unknown) => {
    setValues((live) => ({ ...live, [name]: value }));
    setProblem(null);
  };

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const missing = [...required].filter((name) => {
      const value = values[name];
      return value === undefined || value === null || (typeof value === "string" && !value.trim());
    });
    if (missing.length) {
      setProblem(`Answer ${missing.map((name) => labelOf(name, schema?.properties?.[name] || {})).join(", ")}.`);
      return;
    }
    onSubmit(values, note.trim());
  };

  return (
    <form className="rv-form" onSubmit={submit}>
      {fields.map(([name, prop]) => {
        const kind = typeOf(prop);
        const value = values[name];
        const id = `rv-field-${name}`;
        const common = { id, name, required: required.has(name), "aria-describedby": prop.description ? `${id}-why` : undefined };
        return (
          <div className="rv-field" key={name}>
            <label htmlFor={id}>
              {labelOf(name, prop)}
              {required.has(name) && <span className="rv-required" aria-hidden="true"> *</span>}
            </label>
            {prop.description && <p className="rv-field-why" id={`${id}-why`}>{prop.description}</p>}
            {kind === "boolean" ? (
              <label className="rv-check">
                <input
                  type="checkbox"
                  checked={Boolean(value)}
                  onChange={(event) => set(name, event.target.checked)}
                />
                <span>{prop.description || labelOf(name, prop)}</span>
              </label>
            ) : kind === "enum" || prop.enum?.length ? (
              <select {...common} value={typeof value === "string" ? value : ""} onChange={(event) => set(name, event.target.value)}>
                <option value="">Choose…</option>
                {(prop.enum || []).map((option) => (
                  <option key={String(option)} value={String(option)}>{String(option)}</option>
                ))}
              </select>
            ) : kind === "number" || kind === "integer" ? (
              <input
                {...common}
                type="number"
                step={kind === "integer" ? 1 : "any"}
                value={typeof value === "number" || typeof value === "string" ? String(value) : ""}
                onChange={(event) => set(name, event.target.value === "" ? undefined : Number(event.target.value))}
              />
            ) : prop.format === "textarea" || (prop.maxLength ?? 0) > 200 ? (
              <textarea {...common} rows={4} value={typeof value === "string" ? value : ""}
                onChange={(event) => set(name, event.target.value)} />
            ) : (
              <input {...common} type="text" value={typeof value === "string" ? value : ""}
                onChange={(event) => set(name, event.target.value)} />
            )}
          </div>
        );
      })}

      <div className="rv-field">
        <label htmlFor="rv-note">Note for the buyer <span className="rv-optional">optional</span></label>
        <textarea id="rv-note" rows={2} value={note} onChange={(event) => setNote(event.target.value)} />
      </div>

      {(problem || error) && <p className="rv-form-error" role="alert">{problem || error}</p>}

      <button type="submit" className="rv-primary" disabled={busy}>
        {busy ? "Sending…" : submitLabel}
      </button>
    </form>
  );
}
