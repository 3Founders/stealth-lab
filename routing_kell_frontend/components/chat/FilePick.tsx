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
        onChange={(e) => {
          const files = Array.from(e.target.files || []);
          e.target.value = "";
          void take(files, e);
        }}
      />
      <span className="dg-filepick-mark" aria-hidden="true">{busy ? "…" : "↑"}</span>
      <span className="dg-filepick-copy">
        <b>{busy ? "Reading…" : value ? "Replace the file" : label || "Drop a file here"}</b>
        <small>{value || hint || (multiple ? "or choose files" : "or choose one")}</small>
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
          ×
        </button>
      ) : null}
    </div>
  );
}
