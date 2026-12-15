import { useCallback, useEffect, useRef, useState } from "react";
import * as tus from "tus-js-client";
import { api } from "../../api/client";
import type { UploadList, UploadRecord } from "../../api/types";

// Big enough that a 20 GB archive is ~400 requests, small enough that a
// dropped connection loses little and nginx's body limit (deploy/) is far.
const CHUNK = 50 * 1024 * 1024;
// tus-js-client retries a failed chunk after each delay in turn: a
// connection that's gone for up to ~an hour costs nothing but waiting.
const RETRY_DELAYS = [0, 3000, 10000, 30000, 60000, ...Array(12).fill(300000)];

const ACTIVE = new Set(["downloading", "queued", "extracting"]);

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value >= 100 ? Math.round(value) : Math.round(value * 10) / 10} ${units[unit]}`;
}

function formatEta(seconds: number): string {
  if (!isFinite(seconds) || seconds <= 0) return "";
  if (seconds < 90) return "under 2 min left";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `~${minutes} min left`;
  return `~${Math.floor(minutes / 60)} h ${minutes % 60} min left`;
}

/** The file being sent from this browser tab (one at a time). */
interface Sending {
  upload: tus.Upload;
  file: File;
  sent: number;
  rate: number; // bytes/s, smoothed
  running: boolean;
  error: string | null;
  serverId: string | null;
}

function Progress({ done, total }: { done: number; total: number | null }) {
  return (
    <span className="landing__tile-progress-track upload__track">
      <span
        className={"landing__tile-progress-bar" + (total ? "" : " landing__tile-progress-bar--indeterminate")}
        style={total ? { width: `${Math.min(100, (done / total) * 100)}%` } : undefined}
      />
    </span>
  );
}

/**
 * "Upload to the server" tab of the data-source picker (server only): the
 * model data reaches the server's data folder from the user's computer
 * (a resumable upload, tus) or from a share link the server downloads
 * itself. Either way it's an archive the server unpacks into the
 * account's folder; "Use this folder" then opens it in the folder browser
 * to be added like any other.
 */
export function UploadPanel({ onUseFolder }: { onUseFolder: (folder: string) => void }) {
  const [list, setList] = useState<UploadList | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [fileName, setFileName] = useState("");
  const [link, setLink] = useState("");
  const [linkName, setLinkName] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [sending, setSending] = useState<Sending | null>(null);
  const sendingRef = useRef<Sending | null>(null);
  sendingRef.current = sending;

  const refresh = useCallback(async () => {
    try {
      setList(await api.uploads());
      setListError(null);
    } catch (e) {
      setListError((e as Error).message);
    }
  }, []);

  const anyActive = !!list?.uploads.some((u) => ACTIVE.has(u.status)) || !!sending?.running;
  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), anyActive ? 2000 : 15000);
    return () => window.clearInterval(timer);
  }, [refresh, anyActive]);

  // Closing the tab pauses a browser upload (it resumes when the same file
  // is chosen again) -- still worth a warning.
  useEffect(() => {
    if (!sending?.running) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [sending?.running]);

  useEffect(() => () => void sendingRef.current?.upload.abort(), []);

  const update = (patch: Partial<Sending>) => setSending((s) => (s ? { ...s, ...patch } : s));

  const startFile = async () => {
    if (!file) return;
    setActionError(null);
    let last = { t: performance.now(), bytes: 0 };
    const upload = new tus.Upload(file, {
      endpoint: `${window.location.origin}/api/uploads/tus/`,
      chunkSize: CHUNK,
      retryDelays: RETRY_DELAYS,
      metadata: { filename: file.name, name: fileName.trim() },
      storeFingerprintForResuming: true,
      removeFingerprintOnSuccess: true,
      onProgress: (sent) => {
        const now = performance.now();
        const dt = (now - last.t) / 1000;
        if (dt >= 2) {
          const rate = (sent - last.bytes) / dt;
          last = { t: now, bytes: sent };
          setSending((s) => (s ? { ...s, sent, rate: s.rate ? s.rate * 0.7 + rate * 0.3 : rate } : s));
        } else {
          setSending((s) => (s ? { ...s, sent } : s));
        }
      },
      onAfterResponse: (_req, res) => {
        const location = res.getHeader("Location");
        if (location) update({ serverId: location.split("/").pop() ?? null });
      },
      onError: (err) => {
        const detail = (err as tus.DetailedError).originalResponse?.getBody();
        let message = err.message;
        try {
          message = JSON.parse(detail ?? "").detail ?? message;
        } catch {
          // not JSON: keep tus-js-client's own message
        }
        update({ running: false, error: message });
        void refresh();
      },
      onSuccess: () => {
        setSending(null);
        setFile(null);
        setFileName("");
        void refresh();
      },
    });
    const previous = await upload.findPreviousUploads();
    // The same file chosen again (same name, size and date): on from where
    // the server's copy ends, even after the browser was closed.
    if (previous.length > 0) upload.resumeFromPreviousUpload(previous[0]);
    const serverId = previous[0]?.uploadUrl?.split("/").pop() ?? null;
    setSending({ upload, file, sent: 0, rate: 0, running: true, error: null, serverId });
    upload.start();
  };

  const pauseFile = () => {
    if (!sending) return;
    void sending.upload.abort();
    update({ running: false });
  };

  const resumeFile = () => {
    if (!sending) return;
    update({ running: true, error: null });
    sending.upload.start();
  };

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setActionError(null);
    try {
      await action();
    } catch (e) {
      setActionError((e as Error).message);
    } finally {
      setBusy(false);
      void refresh();
    }
  };

  if (list && !list.enabled) return null;
  const maxGb = list ? Math.round(list.max_bytes / 1024 ** 3) : null;
  const records = (list?.uploads ?? []).filter((u) => u.id !== sending?.serverId);

  return (
    <section className="datasource__section upload">
      <ol className="upload__steps">
        <li>
          Pack the data folder into one <b>.zip</b> (7-Zip: right-click the folder → 7-Zip → Add to archive… →
          format zip).
        </li>
        <li>
          Send the .zip below, <i>or</i> paste a share link to it.
        </li>
        <li>
          When it says “Unpacked”, click <b>Use this folder</b>.
        </li>
      </ol>
      <p className="muted upload__note">
        If the connection drops, the transfer continues where it stopped.{maxGb ? ` Up to ${maxGb} GB per file.` : ""}
      </p>
      {(actionError || listError) && <div className="error datasource__error">{actionError || listError}</div>}

      <h3 className="upload__heading">From your computer</h3>
      {sending ? (
        <div className="datasource__loaded-row">
          <span className="datasource__loaded-name">{sending.file.name}</span>
          <Progress done={sending.sent} total={sending.file.size} />
          <span className="muted datasource__loaded-meta">
            {formatBytes(sending.sent)} of {formatBytes(sending.file.size)}
            {sending.running && sending.rate > 0 &&
              ` · ${formatBytes(sending.rate)}/s · ${formatEta((sending.file.size - sending.sent) / sending.rate)}`}
            {!sending.running && !sending.error && " · paused"}
          </span>
          {sending.error && <span className="error">{sending.error}</span>}
          {sending.running && <span className="muted upload__note">Keep this tab open while it’s sending.</span>}
          <span className="datasource__loaded-actions">
            {sending.running ? (
              <button className="btn btn--ghost" onClick={pauseFile}>
                Pause
              </button>
            ) : (
              <button className="btn btn--success" onClick={resumeFile}>
                Resume
              </button>
            )}
            {!sending.running && (
              <button className="btn btn--ghost" onClick={() => setSending(null)}>
                Close
              </button>
            )}
          </span>
        </div>
      ) : (
        <div className="datasource__pathrow">
          <input
            type="file"
            className="datasource__pathinput"
            accept=".zip,.tar,.tgz,.gz,.xz,.bz2"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          />
          <input
            className="datasource__nameinput"
            placeholder="Folder name (optional)"
            value={fileName}
            onChange={(e) => setFileName(e.target.value)}
          />
          <button className="btn btn--success" disabled={!file} onClick={() => void startFile()}>
            Send
          </button>
        </div>
      )}

      <h3 className="upload__heading">From a link</h3>
      <div className="datasource__pathrow">
        <input
          className="datasource__pathinput mono"
          placeholder="https://… share link to the archive (Dropbox, Google Drive, OneDrive, SUNET FileSender…)"
          value={link}
          onChange={(e) => setLink(e.target.value)}
        />
        <input
          className="datasource__nameinput"
          placeholder="Folder name (optional)"
          value={linkName}
          onChange={(e) => setLinkName(e.target.value)}
        />
        <button
          className="btn btn--success"
          disabled={!link.trim() || busy}
          onClick={() =>
            void run(async () => {
              await api.importLink(link.trim(), linkName.trim());
              setLink("");
              setLinkName("");
            })
          }
        >
          Download to the server
        </button>
      </div>
      <p className="muted upload__note">
        The link must download the file to anyone who has it (“anyone with the link”), without signing in. You
        can close this page: the server downloads it on its own.
      </p>

      {records.length > 0 && <h3 className="upload__heading">Transfers</h3>}
      <div className="upload__list">
        {records.map((u) => (
          <UploadRow key={u.id} upload={u} busy={busy} run={run} onUseFolder={onUseFolder} />
        ))}
      </div>
    </section>
  );
}

function UploadRow({
  upload: u,
  busy,
  run,
  onUseFolder,
}: {
  upload: UploadRecord;
  busy: boolean;
  run: (action: () => Promise<unknown>) => Promise<void>;
  onUseFolder: (folder: string) => void;
}) {
  const transferring = u.status === "downloading" || u.status === "uploading" || u.status === "paused";
  const unpacking = u.status === "queued" || u.status === "extracting";
  const complete = u.size != null && u.received >= u.size;
  return (
    <div className="datasource__loaded-row">
      <span className="datasource__loaded-name">
        {u.name}{" "}
        <span className="badge badge--muted datasource__loaded-badge">
          {u.source === "link" ? "link" : "file"}
        </span>
      </span>
      <span className="muted mono datasource__loaded-path">{u.source === "link" ? u.url : u.filename}</span>
      {transferring && <Progress done={u.received} total={u.size} />}
      {unpacking && <Progress done={u.extracted_bytes} total={u.extract_total} />}
      <span className={u.status === "failed" ? "datasource__loaded-meta datasource__loaded-meta--error" : "muted datasource__loaded-meta"}>
        {u.status === "done" && <>Unpacked to <span className="mono">{u.folder}</span></>}
        {u.status === "failed" && (u.error ?? "Failed")}
        {u.status === "queued" && "Waiting to be unpacked…"}
        {u.status === "extracting" && `Unpacking… ${formatBytes(u.extracted_bytes)}`}
        {transferring &&
          `${formatBytes(u.received)}${u.size ? ` of ${formatBytes(u.size)}` : ""}` +
            (u.status === "downloading" ? " · downloading" : "") +
            (u.status === "paused" ? " · paused" : "") +
            (u.status === "uploading" ? " · stopped: choose the same file above to continue from here" : "")}
        {u.status !== "failed" && u.error && ` · ${u.error}`}
      </span>
      <span className="datasource__loaded-actions">
        {u.status === "done" && u.folder && (
          <button className="btn btn--success" onClick={() => onUseFolder(u.folder!)}>
            Use this folder
          </button>
        )}
        {u.status === "downloading" && (
          <button className="btn btn--ghost" disabled={busy} onClick={() => void run(() => api.pauseUpload(u.id))}>
            Pause
          </button>
        )}
        {(u.status === "paused" || (u.status === "failed" && (u.source === "link" || complete))) && (
          <button className="btn btn--success" disabled={busy} onClick={() => void run(() => api.resumeUpload(u.id))}>
            {complete ? "Unpack again" : "Resume"}
          </button>
        )}
        {!unpacking && u.status !== "downloading" && (
          <button className="btn btn--ghost" disabled={busy} onClick={() => void run(() => api.removeUpload(u.id))}>
            {u.status === "done" ? "Dismiss" : "Remove"}
          </button>
        )}
      </span>
    </div>
  );
}
