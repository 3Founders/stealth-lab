"use client";

// A file control with a trigger you can style, in the shape of `react-file-reader-input`:
// a hidden native input, a click/drop surface, and FileReader results handed back to the caller.
//
// The old component this is modelled on (ngokevin/react-file-reader-input) used `findDOMNode` and
// React 15/16, so it cannot be installed in this app. This is the same idea in modern React.
//
// The Way inputs upload the raw `File` to the room, so they pass `read={false}`: reading a 25 MB
// document into a data URL only to upload the same bytes again would double the memory. The reader
// is here for callers that need the contents (`as="text"`, `"url"`, `"buffer"`, `"binary"`).

import { useRef, useState } from "react";
import type { ChangeEvent, DragEvent } from "react";
import "@/components/chat/file-pick.css";

export type ReadAs = "url" | "text" | "buffer" | "binary";

export type ReadResult = {
  file: File;
  /** What FileReader read, in the format `as` asked for. Null when the read failed or `read` is false. */
  result: string | ArrayBuffer | null;
  /** The load event, or null when the read failed / was skipped. */
  progress: ProgressEvent<FileReader> | null;
};

type Props = {
  id?: string;
  accept?: string;
  multiple?: boolean;
  /** How to read the bytes. Ignored when `read` is false. Defaults to a data URL. */
  as?: ReadAs;
  /** Read the bytes with FileReader before calling `onChange`. Default true. */
  read?: boolean;
  disabled?: boolean;
  /** The bold line on the drop surface. */
  label?: string;
  /** The quiet line under it. */
  hint?: string;
  /** The chosen file's name. When set, the control offers to replace it and to clear it. */
  value?: string;
  onClear?: () => void;
  /** A shorter control, for a row of attachments rather than a whole input. */
  compact?: boolean;
  onChange: (
    event: ChangeEvent<HTMLInputElement> | DragEvent<HTMLDivElement> | null,
    results: ReadResult[],
  ) => void;
};

function readOne(file: File, as: ReadAs): Promise<ReadResult> {
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = (progress) =>
      resolve({ file, result: reader.result, progress: progress as ProgressEvent<FileReader> });
    reader.onerror = () => resolve({ file, result: null, progress: null });
    switch (as) {
      case "binary":
        reader.readAsBinaryString(file);
        break;
      case "buffer":
        reader.readAsArrayBuffer(file);
        break;
      case "text":
        reader.readAsText(file);
        break;
      default:
        reader.readAsDataURL(file);
    }
  });
}

function UploadIcon({ compact, hasFile, busy }: { compact: boolean; hasFile: boolean; busy: boolean }) {
  if (busy) {
    return (
      <svg className="dg-fp-svg dg-fp-spin" viewBox="0 0 24 24" width={compact ? 15 : 18} height={compact ? 15 : 18}
        fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
        <path d="M21 12a9 9 0 1 1-6.219-8.56" />
      </svg>
    );
  }
  if (hasFile) {
    return (
      <svg className="dg-fp-svg" viewBox="0 0 24 24" width={compact ? 15 : 18} height={compact ? 15 : 18}
        fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" strokeLinejoin="round">
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
        <polyline points="14 2 14 8 20 8" />
        <path d="m9 15 2 2 4-4" />
      </svg>
    );
  }
  if (compact) {
    return (
      <svg className="dg-fp-svg" viewBox="0 0 24 24" width="15" height="15"
        fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" strokeLinejoin="round">
        <path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48" />
      </svg>
    );
  }
  return (
    <svg className="dg-fp-svg" viewBox="0 0 24 24" width="18" height="18"
      fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
      <polyline points="17 8 12 3 7 8" />
      <line x1="12" y1="3" x2="12" y2="15" />
    </svg>
  );
}

export default function FilePick({
  id,
  accept,
  multiple = false,
  as = "url",
  read = true,
  disabled = false,
  label,
  hint,
  value,
  onClear,
  compact = false,
  onChange,
}: Props) {
  const input = useRef<HTMLInputElement | null>(null);
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(false);

  async function take(files: File[], event: ChangeEvent<HTMLInputElement> | DragEvent<HTMLDivElement> | null) {
    if (!files.length || disabled) return;
    if (!read) {
      onChange(event, files.map((file) => ({ file, result: null, progress: null })));
      return;
    }
    setBusy(true);
    try {
      const results = await Promise.all(files.map((file) => readOne(file, as)));
      onChange(event, results);
    } finally {
      setBusy(false);
    }
  }

  const open = () => {
    if (!disabled && !busy) input.current?.click();
  };

  return (
    <div
      className={`dg-filepick${over ? " is-over" : ""}${compact ? " is-compact" : ""}`}
      role="button"
      tabIndex={disabled ? -1 : 0}
      aria-disabled={disabled || undefined}
      onClick={open}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          open();
        }
      }}
      onDragOver={(e) => {
        e.preventDefault();
        if (!disabled) setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        void take(Array.from(e.dataTransfer.files || []), e);
      }}
    >
      <input
        ref={input}
        id={id}
        className="dg-filepick-native"
        type="file"
        accept={accept}
        multiple={multiple}
        disabled={disabled}
        onClick={(e) => e.stopPropagation()}
        onChange={(e) => {
          const files = Array.from(e.target.files || []);
          e.target.value = "";
          void take(files, e);
        }}
      />
      <span className={`dg-filepick-mark${value ? " has-file" : ""}`} aria-hidden="true">
        <UploadIcon compact={compact} hasFile={Boolean(value)} busy={busy} />
      </span>
      <span className="dg-filepick-copy">
        <b>{busy ? "Reading…" : value ? "Replace the file" : label || "Drop a file here"}</b>
        {(value || hint !== "") && (
          <small>{value || hint || (multiple ? "or choose files" : "or choose one")}</small>
        )}
      </span>
      {value && onClear ? (
        <button
          type="button"
          className="dg-filepick-x"
          aria-label={`Remove ${value}`}
          onClick={(e) => {
            e.stopPropagation();
            onClear();
          }}
        >
          <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor"
            strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        </button>
      ) : null}
    </div>
  );
}
