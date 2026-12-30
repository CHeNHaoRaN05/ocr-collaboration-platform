import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useAuth } from "../../app/AuthProvider";
import { api, downloadBlob } from "../../shared/http";
import type { FileItem } from "../../shared/types";
import { allFiles, fileBlob } from "../files/filesApi";
import { asDate, errorText, formatBytes, formatDate, type ShareItem } from "../management/management";
import {
  EmptyState, FileGlyph, Icon, Loading, Modal, Notice, PageHeading, Pagination,
} from "../management/ui";
import { useResource } from "../management/useResource";
import { filePermissions } from "../reader/readerApi";
import AccessCodeField from "../share/AccessCodeField";
import { sharePageUrl } from "../share/SharesPage";

const labels: Record<string, string> = {
  view: "查看", download: "下载", edit: "编辑", ocr: "OCR 识别", share: "分享",
};
const pageSize = 6;

interface Access {
  file_id: string;
  permissions: string[];
  expires_at: string | null;
}
interface Received extends Access, Pick<FileItem, "name" | "media_type" | "page_count" | "size"> {
  owner_email: string;
}
interface Grant extends Access {
  id: string;
  email: string;
  expired: boolean;
}

function localTime(value: string | null) {
  if (!value) return "";
  const date = asDate(value);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

function AccessDetails({ access }: { access: Access }) {
  return (
    <div className="share-meta">
      <span><Icon name="shield" size={15} />{access.permissions.map((key) => labels[key]).join("、")}</span>
      <span><Icon name="clock" size={15} />
        {access.expires_at ? `${formatDate(access.expires_at, true)} 到期` : "长期有效"}
      </span>
    </div>
  );
}

function ShareDialog({ file, close }: { file: Received; close: () => void }) {
  const { can } = useAuth();
  const allowDownload = can("download") && file.permissions.includes("download");
  const [download, setDownload] = useState(false);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [created, setCreated] = useState<ShareItem | null>(null);
  async function create(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    if (code && !/^[A-Za-z0-9]{1,32}$/.test(code)) {
      setError("提取码只能使用英文字母和数字。");
      return;
    }
    setError("");
    setBusy(true);
    try {
      const link = await api<ShareItem>("/share", {
        method: "POST",
        body: JSON.stringify({
          file_id: file.file_id, expires_in_days: 7,
          access_code: code || null, allow_download: allowDownload && download,
        }),
      });
      setCreated(link);
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal title="创建分享" busy={busy} onClose={close}>
      <p style={{ overflowWrap: "anywhere" }}>{file.name}</p>
      {created ? (
        <div className="form-stack">
          <Notice tone="success">分享链接已生成，点击链接框即可全选复制。</Notice>
          <input aria-label="生成的分享链接" readOnly value={sharePageUrl(created.token)}
            onFocus={(event) => event.target.select()} />
          {code && <span>提取码 <code>{code}</code></span>}
          <Link to="/shares">管理分享记录</Link>
        </div>
      ) : (
        <form onSubmit={create} className="form-stack">
          <p className="muted">链接有效期为 7 天，访问还受原文件授权限制。</p>
          <AccessCodeField mode="create" value={code} onChange={setCode} disabled={busy} />
          {allowDownload && <label className="checkbox-label">
            <input type="checkbox" checked={download} disabled={busy}
              onChange={(event) => setDownload(event.target.checked)} />
            允许下载原文件
          </label>}
          {error && <Notice tone="error">{error}</Notice>}
          <button className="primary" disabled={busy}>生成分享链接</button>
        </form>
      )}
    </Modal>
  );
}

function Inbox() {
  const { can } = useAuth();
  const received = useResource((signal) => api<Received[]>("/acl/received", { signal }));
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState("");
  const [share, setShare] = useState<Received | null>(null);
  const [error, setError] = useState("");
  const items = (received.data ?? []).filter((item) =>
    `${item.name} ${item.owner_email}`.toLowerCase().includes(query.trim().toLowerCase()),
  );
  const current = Math.min(page, Math.max(1, Math.ceil(items.length / pageSize)));
  const { data, reload } = received;
  useEffect(() => {
    if (!data) return;
    const future = data.flatMap((file) => file.expires_at ? [asDate(file.expires_at).getTime()] : [])
      .filter((value) => value > Date.now());
    const timer = future.length
      ? window.setTimeout(reload, Math.min(Math.min(...future) - Date.now() + 100, 2147483647))
      : undefined;
    window.addEventListener("focus", reload);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("focus", reload);
    };
  }, [data, reload]);
  async function download(file: Received) {
    if (busy) return;
    setBusy(file.file_id);
    setError("");
    try {
      downloadBlob(await fileBlob(file.file_id), file.name);
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy("");
    }
  }
  return (
    <section className="panel">
      <div className="panel-heading" style={{ flexWrap: "wrap" }}>
        <h2>收到的共享<span className="count-badge">{items.length}</span></h2>
        <input aria-label="搜索收到的共享" placeholder="搜索文件名或所有者邮箱" value={query}
          onChange={(event) => { setQuery(event.target.value); setPage(1); }} />
      </div>
      {(received.error || error) && <Notice tone="error">{received.error || error}</Notice>}
      {received.loading ? <Loading /> : !received.error && (!items.length ? (
        <EmptyState icon="share" title={query ? "没有匹配的文件" : "暂未收到共享文件"}
          description={query ? "试试其他文件名或邮箱。" : "他人通过邮箱授权后，文件会出现在这里。"} />
      ) : (
        <>
          <div className="share-list">
            {items.slice((current - 1) * pageSize, current * pageSize).map((file) => (
              <article key={file.file_id} className="share-card">
                <div className="row">
                  <FileGlyph type={file.media_type} />
                  <div className="grow">
                    <h3>{file.name}</h3>
                    <p className="muted" style={{ overflowWrap: "anywhere" }}>
                      来自 {file.owner_email} · {file.page_count} 页 · {formatBytes(file.size)}
                    </p>
                  </div>
                </div>
                <AccessDetails access={file} />
                <div className="row">
                  <Link className="button primary" to={`/files/${file.file_id}`}>打开文档</Link>
                  {file.permissions.includes("download") && can("download") && (
                    <button disabled={!!busy} onClick={() => void download(file)}>
                      <Icon name="download" size={16} />
                      {busy === file.file_id ? "正在下载…" : "下载原文件"}
                    </button>
                  )}
                  {file.permissions.includes("share") && can("share") &&
                    <button className="text-button" onClick={() => setShare(file)}>创建分享</button>}
                </div>
              </article>
            ))}
          </div>
          <Pagination page={current} pageSize={pageSize} total={items.length} onChange={setPage} />
        </>
      ))}
      {share && <ShareDialog file={share} close={() => setShare(null)} />}
    </section>
  );
}

function Grants({ fileId }: { fileId: string }) {
  const path = `/acl/files/${fileId}`;
  const resource = useResource(async (signal) => {
    const rights = await filePermissions(fileId, signal);
    if (!rights.can_manage) throw new Error("只有文件所有者或管理员可以管理协作者。");
    const grants = await api<Grant[]>(path, { signal });
    return { grants, available: rights.permissions };
  }, [fileId]);
  const [email, setEmail] = useState("");
  const [permissions, setPermissions] = useState<string[]>(["view"]);
  const [expiry, setExpiry] = useState("");
  const [revoke, setRevoke] = useState<Grant | null>(null);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const grants = resource.data?.grants ?? [];
  const available = resource.data?.available ?? [];
  const existing = grants.find((grant) => grant.email.toLowerCase() === email.trim().toLowerCase());
  function fill(grant?: Grant) {
    setEmail(grant?.email ?? "");
    setPermissions(grant?.permissions.filter((action) => available.includes(action)) ?? ["view"]);
    setExpiry(localTime(grant?.expires_at ?? null));
    setError("");
    setMessage("");
    if (grant) input.current?.focus();
  }
  async function save(event: FormEvent) {
    event.preventDefault();
    if (busy || !resource.data) return;
    setMessage("");
    setError("");
    const date = expiry ? new Date(expiry) : null;
    if (date && !(date.getTime() > Date.now())) {
      setError("到期时间必须晚于当前时间。");
      return;
    }
    setBusy(true);
    try {
      const grant = await api<Grant>(path, {
        method: "PUT",
        body: JSON.stringify({ email: email.trim(), permissions, expires_at: date?.toISOString() ?? null }),
      });
      fill();
      setMessage(`已保存 ${grant.email} 的授权。`);
      resource.reload();
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  }
  async function remove() {
    if (busy || !revoke) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await api<void>(`${path}/${revoke.id}`, { method: "DELETE" });
      if (existing?.id === revoke.id) fill();
      setMessage(`已撤销 ${revoke.email} 的直接授权。`);
      resource.reload();
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setRevoke(null);
      setBusy(false);
    }
  }
  return (
    <>
      {(error || resource.error) && <Notice tone="error">{error || resource.error}</Notice>}
      {message && <Notice tone="success">{message}</Notice>}
      {resource.loading ? <Loading /> : resource.data && (
        <>
          <form className="panel-body form-stack" style={{ paddingTop: 0 }} onSubmit={save}>
            <label>协作者邮箱
              <input type="email" ref={input} required maxLength={190} value={email} disabled={busy}
                placeholder="输入已注册的邮箱" onChange={(event) => setEmail(event.target.value)} />
              <small>团队文件仅可授权给当前团队成员。</small>
            </label>
            <div role="group" aria-label="授予权限" className="row">
              {Object.entries(labels).map(([key, title]) => (
                <label key={key} className="checkbox-label">
                  <input type="checkbox" checked={permissions.includes(key)}
                    disabled={busy || key === "view" || !available.includes(key)}
                    onChange={(event) => setPermissions(event.target.checked
                      ? [...permissions, key] : permissions.filter((item) => item !== key))} />
                  {title}
                </label>
              ))}
            </div>
            <small>查看为必选项。下载允许获取原件及导出识别结果，分享允许创建外链。</small>
            <label>到期时间
              <input type="datetime-local" disabled={busy} value={expiry}
                onChange={(event) => setExpiry(event.target.value)} />
              <small>按本地时间设置，留空表示长期有效。</small>
            </label>
            {existing && <Notice>保存后会覆盖此邮箱原有的权限和到期时间。</Notice>}
            <div className="row">
              <button className="primary" disabled={busy || !email.trim()}>
                <Icon name="check" size={16} />保存授权
              </button>
              <button type="button" disabled={busy} onClick={() => fill()}>重置</button>
            </div>
          </form>
          <div className="panel-heading">
            <h2>协作者列表<span className="count-badge">{grants.length}</span></h2>
          </div>
          {!grants.length && <div className="panel-body muted">此文档还没有指定协作者。</div>}
          <div className="share-list">
            {grants.map((grant) => (
              <article className="share-card" key={grant.id}>
                <div className="row">
                  <h3 className="grow">{grant.email}</h3>
                  <span className={`status-pill ${grant.expired ? "unknown" : "success"}`}>
                    {grant.expired ? "已过期" : "已授权"}
                  </span>
                </div>
                <AccessDetails access={grant} />
                <div className="row">
                  <button disabled={busy} onClick={() => fill(grant)}>修改</button>
                  <button className="text-button error" disabled={busy} onClick={() => setRevoke(grant)}>撤销</button>
                </div>
              </article>
            ))}
          </div>
        </>
      )}
      {revoke && (
        <Modal title="撤销协作权限" onClose={() => setRevoke(null)} busy={busy}>
          <p style={{ overflowWrap: "anywhere" }}>确认撤销 {revoke.email} 对此文档的直接授权？</p>
          <p className="muted">通过团队获得的权限仍然有效。</p>
          <div className="modal-actions">
            <button disabled={busy} onClick={() => setRevoke(null)}>取消</button>
            <button className="danger" disabled={busy} onClick={() => void remove()}>确认撤销</button>
          </div>
        </Modal>
      )}
    </>
  );
}

function Manage() {
  const [params, setParams] = useSearchParams();
  const fileId = params.get("file") ?? "";
  const files = useResource((signal) => allFiles(signal));
  const selected = files.data?.some((file) => file.id === fileId);
  const extra = useResource(async (signal) => {
    if (!files.data || !fileId || selected) return null;
    if (!/^[\w-]+$/.test(fileId)) throw new Error("无效的文档编号。");
    // 管理员可以从阅读器直接管理个人列表之外的文档。
    return api<FileItem>(`/files/${fileId}`, { signal });
  }, [files.data, fileId, selected]);
  return (
    <section className="panel">
      <div className="panel-heading"><h2>管理协作者</h2><Icon name="users" /></div>
      {(files.error || extra.error) && <Notice tone="error">{files.error || extra.error}</Notice>}
      <div className="panel-body form-stack">
        <label>选择文档
          <select value={fileId} disabled={files.loading}
            onChange={(event) => setParams(event.target.value ? { file: event.target.value } : "")}>
            <option value="">{files.loading ? "正在加载文档…" : "请选择文档"}</option>
            {extra.data?.id === fileId && <option value={fileId}>{extra.data.name}</option>}
            {files.data?.map((file) => <option value={file.id} key={file.id}>{file.name}</option>)}
          </select>
        </label>
        {!fileId && <p className="muted">选择一份文档，按邮箱添加协作者或管理已有授权。</p>}
      </div>
      {(selected || extra.data?.id === fileId) && <Grants key={fileId} fileId={fileId} />}
    </section>
  );
}

export default function AclPage() {
  const { can } = useAuth();
  const [revision, setRevision] = useState(0);
  return (
    <div className="workspace-page">
      <PageHeading eyebrow="COLLABORATION" title="文件协作"
        description="查看他人共享的文件，或按邮箱为自己的文档指定协作者。"
        actions={<button onClick={() => setRevision((value) => value + 1)}><Icon name="refresh" />刷新</button>} />
      {!can("view") ? <Notice tone="warning">当前角色没有文档查看权限。</Notice> : (
        <div key={revision} style={{
          display: "grid", gap: 22, alignItems: "start",
          gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 380px), 1fr))",
        }}>
          <Inbox />
          {can("share") && <Manage />}
        </div>
      )}
    </div>
  );
}
