import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "../../shared/http";
import { errorText, formatBytes } from "../management/management";
import { EmptyState, Icon, Loading, Modal, Notice, PageHeading } from "../management/ui";
import { useResource } from "../management/useResource";
import "../quota/quota.css";

type Limits = { monthly_pages: number; storage_bytes: number };
type Usage = {
  pages_used: number;
  pages_reserved: number;
  pages_remaining: number;
  storage_used: number;
  storage_remaining: number;
};
type Member = Usage & {
  user_id: string;
  display_name: string;
  role: string;
  monthly_pages: number | null;
  storage_bytes: number | null;
};
type TeamQuota = {
  team_id: string;
  name: string;
  can_manage: boolean;
  can_set_team: boolean;
  month: string;
  reset_date: string;
  team: Limits & Usage;
  unallocated: Limits;
  members: Member[];
};
const roleNames: Record<string, string> = {
  owner: "所有者", admin: "管理员", member: "成员", guest: "访客",
};
const MiB = 1024 ** 2;
const pagesText = (value: number) => value.toLocaleString("zh-CN") + " 页";

function UsageMeter({ used, reserved = 0, limit, remaining, format }: {
  used: number; reserved?: number; limit: number; remaining: number;
  format: (value: number) => string;
}) {
  const total = used + reserved;
  const scale = Math.max(1, limit, total);
  return (
    <>
      <div className="quota-summary">
        <strong>{format(total)} <small>/ {format(limit)}</small></strong>
        <span className={remaining === 0 ? "quota-limit" : undefined}>剩余 {format(remaining)}</span>
      </div>
      <div className={total >= limit ? "quota-track near-limit" : "quota-track"} aria-hidden>
        <span style={{ width: `${100 * used / scale}%` }} />
        <i style={{ width: `${100 * reserved / scale}%` }} />
      </div>
    </>
  );
}

function EditLimits({ group, member, onClose, onSaved }: {
  group: TeamQuota; member?: Member; onClose: () => void; onSaved: () => void;
}) {
  const current = member ?? group.team;
  const [pages, setPages] = useState(String(current.monthly_pages ?? ""));
  const [storage, setStorage] = useState(current.storage_bytes === null ? "" : String(current.storage_bytes / MiB));
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const free = group.unallocated;
  const occupiedPages = current.pages_used + current.pages_reserved;
  const reclaim = member && (member.monthly_pages !== null || member.storage_bytes !== null)
    && pages === "" && storage === "";

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const monthly_pages = pages === "" ? null : Number(pages);
    const storage_bytes = storage === "" ? null : Math.round(Number(storage) * MiB);
    if (storage_bytes !== null && (!Number.isSafeInteger(storage_bytes) || (Number(storage) > 0 && !storage_bytes))) {
      setFailure("请输入 0 或至少 1 字节的有效存储容量。");
      return;
    }
    if (monthly_pages === current.monthly_pages && storage_bytes === current.storage_bytes) {
      setFailure("配额未变化，请先调整上限。");
      return;
    }
    if ((monthly_pages !== null && monthly_pages < occupiedPages)
      || (storage_bytes !== null && storage_bytes < current.storage_used)) {
      setFailure("上限不能低于当前占用量，OCR 占用包含预留页数。");
      return;
    }
    const reason = String(new FormData(event.currentTarget).get("reason") ?? "").trim();
    const path = `/team-quota/${encodeURIComponent(group.team_id)}`
      + (member ? `/members/${encodeURIComponent(member.user_id)}` : "");
    setBusy(true);
    setFailure("");
    try {
      await api(path, {
        method: "PUT",
        body: JSON.stringify({ monthly_pages, storage_bytes, reason: reason || undefined }),
      });
      onSaved();
    } catch (error) {
      setFailure(errorText(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title={member ? "设置成员配额" : "设置团队上限"} busy={busy} onClose={onClose}>
      <form className="form-stack" onSubmit={save}>
        <strong style={{ overflowWrap: "anywhere" }}>
          {group.name}{member && ` · ${member.display_name}（${member.user_id}）`}
        </strong>
        <div>
          本月已结算 {pagesText(current.pages_used)}，已预留 {pagesText(current.pages_reserved)}，
          存储已用 {formatBytes(current.storage_used)}。
        </div>
        <div className="muted">
          {member ? <>
            当前最多可分配 {pagesText(free.monthly_pages + (member.monthly_pages ?? occupiedPages))}、
            {formatBytes(free.storage_bytes + (member.storage_bytes ?? member.storage_used))}。
            任一项留空即共享该项余额，填 0 暂停该项新增用量。
          </> : <>
            为覆盖用量和成员固定配额，团队至少需要 {pagesText(group.team.monthly_pages - free.monthly_pages)}、
            {formatBytes(group.team.storage_bytes - free.storage_bytes)}。
          </>}
        </div>
        <label>
          每月 OCR 页数
          <input type="number" name="pages" min="0" max="2147483647" step="1" required={!member}
            placeholder={member ? "共享" : undefined} disabled={busy}
            value={pages} onChange={(event) => setPages(event.target.value)} />
        </label>
        <label>
          存储上限（MiB）
          <input type="number" name="storage" min="0" step="any" required={!member}
            placeholder={member ? "共享" : undefined} disabled={busy}
            value={storage} onChange={(event) => setStorage(event.target.value)} />
        </label>
        {member && (member.monthly_pages !== null || member.storage_bytes !== null) && (
          <button type="button" disabled={busy || !!reclaim} onClick={() => {
            setPages(""); setStorage(""); setFailure("");
          }}>回收全部固定配额</button>
        )}
        {reclaim && <Notice tone="warning">保存后，该成员将恢复共享两项余额，已有用量仍计入团队。</Notice>}
        <label>
          调整原因（选填）
          <input name="reason" maxLength={200} disabled={busy} placeholder="将记入审计日志" />
        </label>
        {failure && <Notice tone="error">{failure}</Notice>}
        <div className="modal-actions">
          <button type="button" onClick={onClose} disabled={busy}>取消</button>
          <button className="primary" disabled={busy}>{busy ? "保存中…" : reclaim ? "确认回收" : "保存配额"}</button>
        </div>
      </form>
    </Modal>
  );
}

export default function TeamQuotaPage() {
  const { data, loading, error, reload } = useResource(
    (signal) => api<{ items: TeamQuota[] }>("/team-quota", { signal }),
  );
  const [selected, setSelected] = useState("");
  const [editing, setEditing] = useState<"team" | Member | null>(null);
  const [message, setMessage] = useState("");
  const group = data?.items.find((item) => item.team_id === selected) ?? data?.items[0];
  const team = group?.team;

  return (
    <div className="workspace-page">
      <PageHeading eyebrow="TEAM USAGE" title="团队配额"
        description="团队文件的存储和 OCR 用量计入文件所有者的成员配额，同时受团队总额和个人配额限制。"
        actions={<button disabled={loading} onClick={() => { setMessage(""); reload(); }}>
          <Icon name="refresh" />刷新用量
        </button>} />
      {message && <Notice tone="success">{message}</Notice>}
      {loading && <Loading />}
      {error && <Notice tone="error">{error}</Notice>}
      {data && !group && <EmptyState icon="users" title="暂无可查看的团队"
        description="创建或加入团队后，可在这里查看用量和剩余额度。"
        action={<Link to="/teams">前往团队管理</Link>} />}
      {group && team && <>
        <div className="row" style={{ flexWrap: "wrap", justifyContent: "space-between" }}>
          <label className="row" style={{ minWidth: 0, maxWidth: "100%" }}>
            <strong style={{ whiteSpace: "nowrap" }}>当前团队</strong>
            <select aria-label="当前团队" style={{ minWidth: 0, maxWidth: 360 }} value={group.team_id}
              onChange={(event) => { setSelected(event.target.value); setMessage(""); }}>
              {data?.items.map((item) => <option key={item.team_id} value={item.team_id}>{item.name}</option>)}
            </select>
          </label>
          {group.can_set_team && <button className="primary" onClick={() => setEditing("team")}>
            <Icon name="settings" />设置团队上限
          </button>}
        </div>
        <div className="two-column section-gap">
          <section className="panel">
            <div className="panel-heading"><h2>团队 OCR 识别页数</h2><span className="role-badge">{group.month}</span></div>
            <div className="panel-body">
              <UsageMeter used={team.pages_used} reserved={team.pages_reserved} limit={team.monthly_pages}
                remaining={team.pages_remaining} format={pagesText} />
              <div className="quota-legend">
                <span><i />已结算 {pagesText(team.pages_used)}</span>
                <span><i />已预留 {pagesText(team.pages_reserved)}</span>
              </div>
              <p>共享余额 <strong>{pagesText(group.unallocated.monthly_pages)}</strong></p>
              <p className="muted">{group.reset_date} 00:00 UTC 重置。入队时预留，仅结算成功页，跨月仍计入入队月份。</p>
            </div>
          </section>
          <section className="panel">
            <div className="panel-heading"><h2>团队文件存储</h2></div>
            <div className="panel-body">
              <UsageMeter used={team.storage_used} limit={team.storage_bytes}
                remaining={team.storage_remaining} format={formatBytes} />
              <div className="quota-legend"><span><i />已用 {formatBytes(team.storage_used)}</span></div>
              <p>共享余额 <strong>{formatBytes(group.unallocated.storage_bytes)}</strong></p>
              <p className="muted">共享余额已扣除固定配额及共享用量。存储空间不按月重置。</p>
            </div>
          </section>
        </div>
        <section className="panel section-gap">
          <div className="panel-heading">
            <h2>{group.can_manage ? "成员配额" : "我的成员配额"}</h2>
            <Link to="/quota">查看个人配额</Link>
          </div>
          <div className="table-scroll">
            <table>
              <thead><tr>
                <th>成员</th><th>本月 OCR</th><th>OCR 上限</th>
                <th>存储已用</th><th>存储上限</th>{group.can_manage && <th>操作</th>}
              </tr></thead>
              <tbody>
                {group.members.map((member) => (
                  <tr key={member.user_id}>
                    <td style={{ maxWidth: 240, overflowWrap: "anywhere" }}>
                      <strong>{member.display_name}</strong>
                      <small className="cell-sub">{roleNames[member.role] ?? member.role} · {member.user_id}</small>
                    </td>
                    <td>结算 {pagesText(member.pages_used)}<small className="cell-sub">预留 {pagesText(member.pages_reserved)}</small></td>
                    <td>{member.monthly_pages === null ? "共享" : pagesText(member.monthly_pages)}
                      <small className="cell-sub">剩余 {pagesText(member.pages_remaining)}</small>
                    </td>
                    <td>{formatBytes(member.storage_used)}</td>
                    <td>{member.storage_bytes === null ? "共享" : formatBytes(member.storage_bytes)}
                      <small className="cell-sub">剩余 {formatBytes(member.storage_remaining)}</small>
                    </td>
                    {group.can_manage && <td><button onClick={() => setEditing(member)}>设置配额</button></td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="panel-body muted">共享成员共用同一余额。此处剩余额度未扣除个人配额限制。</p>
        </section>
        {editing && <EditLimits group={group} member={editing === "team" ? undefined : editing}
          onClose={() => setEditing(null)} onSaved={() => {
            setSelected(group.team_id);
            setMessage(editing === "team" ? "团队上限已更新。" : "成员配额已更新。");
            setEditing(null);
            reload();
          }} />}
      </>}
    </div>
  );
}
