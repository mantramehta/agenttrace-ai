import { useState } from "react";

/** Longest text put in the page per value until the user asks for all of it. */
export const CLIP_CHARS = 12_000;
/** Most top-level fields listed for one value. */
const MAX_FIELDS = 100;

const PROVIDER_RAW = "provider_raw";

/**
 * Replace every `provider_raw` value with a placeholder. These are the provider's exact response blocks, kept for
 * replay; opaque blocks such as `thinking` carry model reasoning. They are shown only after a second, separate reveal.
 */
export function maskProviderRaw(value: unknown): { value: unknown; masked: number } {
  let masked = 0;
  const walk = (node: unknown): unknown => {
    if (Array.isArray(node)) return node.map(walk);
    if (typeof node !== "object" || node === null) return node;
    const out: Record<string, unknown> = {};
    for (const [key, child] of Object.entries(node)) {
      if (key === PROVIDER_RAW && child !== null) {
        masked += 1;
        out[key] = "[hidden: provider_raw block]";
      } else {
        out[key] = walk(child);
      }
    }
    return out;
  };
  return { value: walk(value), masked };
}

/** Longest identifier-shaped string shown without a reveal (a sha256 is 64; request and response ids are shorter). */
const MAX_PLAIN_CHARS = 128;

/**
 * Whether an attribute value is plain metadata that may be shown automatically: numbers, booleans, and strings
 * shaped like identifiers (no whitespace, short). The tracer lets an attribute hold any string, and a string with
 * spaces or a long one could be prose copied from a prompt, a message or a model answer, so it is treated as
 * evidence and hidden until revealed. Lists qualify only when every element does.
 */
export function isPlainMetadata(value: unknown): boolean {
  if (typeof value === "number" || typeof value === "boolean" || value === null) return true;
  if (typeof value === "string") return value.length <= MAX_PLAIN_CHARS && !/\s/.test(value);
  return Array.isArray(value) && value.length <= 64 && value.every(isPlainMetadata);
}

/** Text as recorded, JSON pretty-printed. Never parsed as HTML: React renders it as a text node. */
function asText(value: unknown): string {
  return typeof value === "string" ? value : (JSON.stringify(value, null, 2) ?? String(value));
}

function Clipped({ value }: { value: unknown }) {
  const text = asText(value);
  const [full, setFull] = useState(false);
  const clipped = !full && text.length > CLIP_CHARS;
  return (
    <>
      <pre className="mono max-h-96 overflow-auto whitespace-pre-wrap break-words border border-line bg-sunken p-2 text-xs">
        {clipped ? text.slice(0, CLIP_CHARS) : text}
      </pre>
      {clipped ? (
        <button type="button" onClick={() => setFull(true)} className="mt-1 text-xs text-accent underline underline-offset-4">
          Clipped at {CLIP_CHARS.toLocaleString("en-US")} characters. Show all {text.length.toLocaleString("en-US")}
        </button>
      ) : null}
    </>
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A revealed value: an object is listed field by field (in recorded key order), anything else as one block. */
function EvidenceBody({ value }: { value: unknown }) {
  const [showRaw, setShowRaw] = useState(false);
  const { value: masked, masked: count } = maskProviderRaw(value);
  const shown = showRaw ? value : masked;
  const entries = isRecord(shown) ? Object.entries(shown) : null;
  return (
    <div className="mt-2 space-y-3">
      {count > 0 ? (
        <p className="text-xs text-muted">
          {showRaw
            ? "Showing provider_raw blocks: the provider's exact response payloads."
            : `${count} provider_raw block${count === 1 ? " is" : "s are"} hidden. They are the provider's exact payloads and can include model reasoning.`}{" "}
          <button type="button" onClick={() => setShowRaw((v) => !v)} className="text-accent underline underline-offset-4" aria-pressed={showRaw}>
            {showRaw ? "Hide provider_raw" : "Show provider_raw"}
          </button>
        </p>
      ) : null}
      {entries ? (
        <>
          {entries.length === 0 ? <p className="text-sm text-muted">An empty object was recorded.</p> : null}
          <dl className="space-y-3">
            {entries.slice(0, MAX_FIELDS).map(([key, child]) => (
              <div key={key}>
                <dt className="mono mb-1 text-xs font-semibold text-muted">{key}</dt>
                <dd>
                  <Clipped value={child} />
                </dd>
              </div>
            ))}
          </dl>
          {entries.length > MAX_FIELDS ? <p className="text-xs text-muted">{entries.length - MAX_FIELDS} more fields are not listed.</p> : null}
        </>
      ) : (
        <Clipped value={shown} />
      )}
    </div>
  );
}

/**
 * One recorded text (an exception message, a free-text attribute) behind its own reveal button. Only its length is
 * shown until the user asks. The parent remounts it per span, so it is hidden again after another selection.
 */
export function RevealText({ label, text }: { label: string; text: string }) {
  const [open, setOpen] = useState(false);
  return (
    <span className="inline-flex flex-col items-start gap-1">
      <span className="flex flex-wrap items-center gap-x-2">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className="label border border-line-strong bg-surface px-2 py-0.5 text-ink transition-colors hover:border-accent hover:text-accent"
        >
          {open ? `Hide ${label}` : `Show ${label}`}
        </button>
        <span className="text-xs font-normal text-muted">
          hidden: free text, <span className="mono">{text.length.toLocaleString("en-US")}</span> characters
        </span>
      </span>
      {open ? <Clipped value={text} /> : null}
    </span>
  );
}

/**
 * Recorded internal evidence behind a deliberate reveal. Nothing of the value is put in the page until the user
 * presses the button, and the parent remounts this per span, so selecting another span hides it again. This is a
 * display choice, not access control: the API returns the same data to anyone who can reach it.
 */
export function RevealEvidence({ label, value, what }: { label: string; value: unknown; what: string }) {
  const [open, setOpen] = useState(false);
  if (value === null || value === undefined) return <p className="text-sm text-muted">No {label.toLowerCase()} was recorded.</p>;
  const size = asText(value).length;
  return (
    <div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className="label border border-line-strong bg-surface px-2.5 py-1 text-ink transition-colors hover:border-accent hover:text-accent"
        >
          {open ? `Hide ${label.toLowerCase()}` : `Show ${label.toLowerCase()}`}
        </button>
        <span className="text-xs text-muted">
          {what} · <span className="mono">{size.toLocaleString("en-US")}</span> characters
        </span>
      </div>
      {open ? <EvidenceBody value={value} /> : null}
    </div>
  );
}
