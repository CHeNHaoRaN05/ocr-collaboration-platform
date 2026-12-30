import { useState, type FormEvent } from "react";
import { api } from "../../shared/http";
import { errorText, formatBytes, type QuotaOverview, type UserInfo } from "../management/management";
import { Loading, Modal, Notice } from "../management/ui";
import { useResource } from "../management/useResource";

type Policy = QuotaOverview & {
  defaults: { monthly_pages: number; storage_bytes: number };
  overrides: { monthly_pages: number | null; storage_bytes: number | null };
};
const MiB = 1024 ** 2;

export default function QuotaDialog({ user, onClose, onSaved }: {
  user: UserInfo; onClose: () => void; onSaved: () => void;
}) {
  const path = `/quota/users/${encodeURIComponent(user.id)}`;
  const { data, loading, error, reload } = useResource(
    (signal) => api<Policy>(path, { signal }), [path],
  );
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !data) return;
    const form = new FormData(event.currentTarget);
    const pages = form.get("pages");
    const monthlyPages = pages === "" ? null : Number(pages);
    const storage = form.get("storage");
    const bytes = storage === "" ? null : Math.round(Number(storage) * MiB);
    if (bytes !== null && (!Number.isSafeInteger(bytes) || (Number(storage) > 0 && bytes === 0))) {
      setFailure("存储容量超出范围，请输入 0 或至少 1 字节的容量。");
      return;
    }
    if (monthlyPages === data.overrides.monthly_pages && bytes === data.overrides.storage_bytes) {
      setFailure("配额设置没有变化。请先调整上限，变更说明会随本次调整一起保存。");
      return;
    }
    setBusy(true);
    setFailure("");
    try {
      await api(path, {
        method: "PUT",
        body: JSON.stringify({
          monthly_pages: monthlyPages,
          storage_bytes: bytes,
          reason: String(form.get("reason") ?? "").trim() || undefined,
        }),
      });
      onSaved();
    } catch (e) {
      setFailure(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal title="个人配额设置" onClose={onClose} busy={busy}>
      {loading && <Loading />}
      {error && <><Notice tone="error">{error}</Notice><button onClick={reload}>重试</button></>}
      {data && (
        <form className="form-stack" onSubmit={save} onChange={() => setFailure("")}>
          <strong style={{ overflowWrap: "anywhere" }}>{user.email}</strong>
          <div>
            本月已结算 {data.quota.pages_used} 页，预留 {data.quota.pages_reserved} 页，
            存储已用 {formatBytes(data.storage_bytes)}。
          </div>
          <label>
            每月 OCR 页数
            <input name="pages" type="number" min="0" max="2147483647" step="1"
              placeholder={`默认 ${data.defaults.monthly_pages} 页`}
              defaultValue={data.overrides.monthly_pages ?? ""} />
          </label>
          <label>
            存储上限（MiB）
            <input name="storage" type="number" min="0" step="any"
              placeholder={`默认 ${data.defaults.storage_bytes / MiB} MiB`}
              defaultValue={data.overrides.storage_bytes === null ? "" : data.overrides.storage_bytes / MiB} />
          </label>
          <p className="muted">上限留空恢复系统默认值，填 0 暂停新增用量。调低上限会保留已有文件、在途任务和已用额度。</p>
          <label>
            变更说明（选填）
            <textarea name="reason" rows={2} maxLength={200} disabled={busy}
              style={{ width: "100%", minWidth: 0, boxSizing: "border-box", resize: "vertical" }}
              placeholder="例如，临时增加本月批量识别额度" aria-describedby="quota-reason-help" />
          </label>
          <small id="quota-reason-help" className="muted">最多 200 字，将随变更写入审计记录。请勿填写敏感信息。</small>
          {failure && <Notice tone="error">{failure}</Notice>}
          <div className="modal-actions">
            <button type="button" onClick={onClose} disabled={busy}>取消</button>
            <button className="primary" disabled={busy}>{busy ? "保存中…" : "保存配额"}</button>
          </div>
        </form>
      )}
    </Modal>
  );
}
