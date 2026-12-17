import { useState } from "react";
import { api } from "../../api/client";
import { useAsync } from "../../api/useAsync";
import type { DataSource, SourceTreeGroup } from "../../api/types";
import { formatBytes } from "./format";

/** "12 ... 1140" or "1" for a group's steps. */
function stepRange(g: SourceTreeGroup): string | null {
  if (g.step_min == null || g.step_max == null) return null;
  return g.step_min === g.step_max ? `step ${g.step_min}` : `steps ${g.step_min}–${g.step_max} (${g.steps})`;
}

/**
 * Read-only look inside a data source's folder on the server, one folder at a
 * time: subfolders with what they hold, then the files grouped by name pattern
 * (backend ingestion/source_tree.py) -- to check the data before an analysis.
 */
export function SourceTree({ source }: { source: DataSource }) {
  const [path, setPath] = useState("");
  const folder = useAsync(() => api.sourceTree(source.id, path), [source.id, path]);
  const crumbs = path ? path.split("/") : [];

  return (
    <div className="srctree">
      <div className="srctree__crumbs">
        <button className="linkbtn" onClick={() => setPath("")} disabled={!path}>
          {source.name}
        </button>
        {crumbs.map((c, i) => (
          <span key={i}>
            {" / "}
            <button
              className="linkbtn"
              onClick={() => setPath(crumbs.slice(0, i + 1).join("/"))}
              disabled={i === crumbs.length - 1}
            >
              {c}
            </button>
          </span>
        ))}
      </div>
      {folder.loading && <div className="muted">Loading…</div>}
      {folder.error && <div className="error">{folder.error}</div>}
      {folder.data && (
        <>
          <div className="muted srctree__summary">
            {folder.data.folders.length} folder(s) · {folder.data.files.toLocaleString()} file(s) here ·{" "}
            {formatBytes(folder.data.size)}
          </div>
          {folder.data.parent != null && (
            <button className="srctree__row srctree__row--folder" onClick={() => setPath(folder.data!.parent!)}>
              <span>📁 ..</span>
              <span className="muted">up</span>
            </button>
          )}
          {folder.data.folders.map((f) => (
            <button
              key={f.name}
              className="srctree__row srctree__row--folder"
              onClick={() => setPath(path ? `${path}/${f.name}` : f.name)}
            >
              <span>📁 {f.name}</span>
              <span className="muted">
                {f.folders > 0 && `${f.folders.toLocaleString()} folder(s)`}
                {f.folders > 0 && f.files > 0 && " · "}
                {f.files > 0 && `${f.files.toLocaleString()} file(s)`}
                {f.folders === 0 && f.files === 0 && "empty"}
              </span>
            </button>
          ))}
          {folder.data.groups.length > 0 && (
            <table className="srctree__files">
              <thead>
                <tr>
                  <th>Files</th>
                  <th className="num">Count</th>
                  <th>Names / steps</th>
                  <th className="num">Size</th>
                  <th>In the app</th>
                </tr>
              </thead>
              <tbody>
                {folder.data.groups.map((g) => (
                  <tr key={g.pattern}>
                    <td className="mono" title={g.count > 1 ? `e.g. ${g.example}` : undefined}>
                      {g.pattern}
                    </td>
                    <td className="num">{g.count.toLocaleString()}</td>
                    <td className="muted">
                      {g.names > 0 && (
                        <span title={g.name_examples.join(", ")}>
                          {g.names} name(s){g.names <= 3 ? `: ${g.name_examples.join(", ")}` : ""}
                        </span>
                      )}
                      {g.names > 0 && stepRange(g) && " · "}
                      {stepRange(g)}
                    </td>
                    <td className="num">{formatBytes(g.size)}</td>
                    <td className="muted">{g.in_app ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {folder.data.groups_truncated && (
            <div className="muted">Only the first 500 file patterns are listed.</div>
          )}
        </>
      )}
    </div>
  );
}
