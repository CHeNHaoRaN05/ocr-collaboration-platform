import { useState, type FormEvent } from "react";
import { useAuth } from "../../app/AuthProvider";
import { api } from "../../shared/http";
import {
  asDate, errorText, formatBytes, type PageResult, type QuotaOverview, type UserInfo,
} from "../management/management";
import {
  EmptyState, Icon, Loading, Modal, Notice, PageHeading, Pagination,
} from "../management/ui";
import { useResource } from "../management/useResource";

const pageSize = 20;

function utc(value: string) {
  const date = asDate(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toISOString().slice(0, 19).replace("T", " ");
}

function pages(value: number) {
  return value.toLocaleString("zh-CN") + " 页";
}

function query(page: number, filters: Record<string, string>) {
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  for (const [key, value] of Object.entries(filters)) {
    if (value.trim()) params.set(key, value.trim());
  }
  return params.toString();
}

function AccountPicker({ close, select }: { close: () => void; select: (user: UserInfo) => void }) {
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const path = `/auth/users?envelope=true&limit=${pageSize}&offset=${(page - 1) * pageSize}&q=${encodeURIComponent(q.trim())}`;
  const { loading, data, error, reload } = useResource(
    (signal) => api<PageResult<UserInfo>>(path, { signal }), [path],
  );
  return (
    <Modal title="选择个人账户" onClose={close}>
      <label className="form-stack">
        搜索用户
        <input type="search" maxLength={190} placeholder="输入邮箱、显示名或用户 ID" value={q}
          onChange={(e) => { setQ(e.target.value); setPage(1); }} />
      </label>
      {loading && <Loading />}
      {error && <Notice tone="error">{error} <button onClick={reload}>重试</button></Notice>}
      {data && <>
        {data.items.map((user) => (
          <div className="row" key={user.id} style={{ padding: "10px 0", borderBottom: "1px solid var(--line)" }}>
            <div className="grow" style={{ overflowWrap: "anywhere" }}>
              <strong>{user.display_name || user.email}</strong>
              <div className="muted">{user.email}</div>
              <span className="mono">{user.id}</span>
            </div>
            <button onClick={() => select(user)}>选择</button>
          </div>
        ))}
        {!data.items.length && <Notice>没有匹配的用户。</Notice>}
        <Pagination page={page} pageSize={pageSize} total={data.total} onChange={setPage} />
      </>}
    </Modal>
  );
}

interface Policy {
  monthly_pages: number | null;
  storage_bytes: number | null;
}

function QuotaLimits({ policy }: { policy: Policy }) {
  return (
    <>
      <strong>每月 {policy.monthly_pages == null ? "系统默认" : pages(policy.monthly_pages)}</strong>
      <div title={policy.storage_bytes == null ? undefined : `${policy.storage_bytes} 字节`}>
        存储 {policy.storage_bytes == null ? "系统默认" : formatBytes(policy.storage_bytes)}
      </div>
    </>
  );
}

const reasons: Record<string, string> = {
  reserve: "任务预留",
  settle_reserve: "转出预留",
  settle_used: "结算成功页",
  release: "退回预留",
  job_close: "任务关账",
  compensate: "对账补偿",
};

const jobStatus: Record<string, string> = {
  queued: "排队中", running: "识别中", retry_wait: "等待重试", succeeded: "成功",
  partial_success: "部分成功", failed: "失败", cancelled: "已取消",
};

function Balance({ balance }: { balance: QuotaOverview["quota"] }) {
  const metrics = [
    ["可用余额", balance.pages_remaining, "green", "check"],
    ["已结算", balance.pages_used, "blue", "file"],
    ["预留中", balance.pages_reserved, "amber", "clock"],
    ["每月上限", balance.pages_limit, "purple", "chart"],
  ] as const;
  return (
    <section className="metric-grid" aria-label="个人 OCR 额度">
      {metrics.map(([label, value, color, icon]) => (
        <div className="metric-card" key={label}>
          <div>
            {label}
            <span className={`stat-icon ${color}`}><Icon name={icon} size={17} /></span>
          </div>
          <strong style={{ overflowWrap: "anywhere", fontVariantNumeric: "tabular-nums" }}>
            {value.toLocaleString("zh-CN")}<small>页</small>
          </strong>
          <p>当前账期 · {balance.month}</p>
        </div>
      ))}
    </section>
  );
}

type Account = Pick<UserInfo, "id" | "email">;
type RecordBase = { id: string; user_id: string; email: string; created_at: string };
type Entry = RecordBase & {
  month: string; pages: number; reason: string; ref_id: string | null; job_status: string | null;
};
type Change = RecordBase & {
  actor_id: string; before: Policy; after: Policy; reason: string | null;
};
const alertKinds = { balance: "账实差异", duplicate: "重复流水", reservation: "预留异常" };
const statuses = { open: "待处理", resolved: "已解决", dismissed: "已忽略" };
type LedgerAlert = RecordBase & {
  month: string; ref_id: string | null; kind: keyof typeof alertKinds;
  message: string; status: keyof typeof statuses; can_compensate: boolean;
  handled_by: string | null; handled_at: string | null; note: string | null;
};
type Result = {
  items: (Entry | Change | LedgerAlert)[]; total: number; page: number; page_size: number;
  quota?: QuotaOverview["quota"] | null;
};
type Reconciliation = { scanned: number; created: number; open: number; ocr_available: number };
type Resolution = { item: LedgerAlert; action: "compensate" | "dismiss" };

function ResolveDialog({ choice, close, saved }: {
  choice: Resolution; close: () => void; saved: (result: LedgerAlert) => void;
}) {
  const { item, action } = choice;
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const compensate = action === "compensate";
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || !reason.trim()) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<LedgerAlert>(`/ledger/alerts/${encodeURIComponent(item.id)}/resolve`, {
        method: "POST", body: JSON.stringify({ action, reason: reason.trim() }),
      });
      saved(result);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal title={compensate ? "补偿账实差异" : "忽略告警"} onClose={close} busy={busy}>
      <form className="form-stack" onSubmit={submit} style={{ overflowWrap: "anywhere" }}>
        <strong>{item.email || item.user_id} · {item.month} · {alertKinds[item.kind]}</strong>
        <div>{item.message}</div>
        {item.ref_id && <span className="mono">任务 ID {item.ref_id}</span>}
        <Notice tone="warning">{compensate
          ? "确认后将校正账户余额并追加补偿流水，保留原始记录。"
          : "请先核查异常。忽略后保留处置记录，账户余额不变。"}</Notice>
        <label>处置理由
          <textarea required maxLength={300} rows={3} value={reason} disabled={busy}
            placeholder="请说明核查结果和处置依据，最多 300 字" onChange={(e) => setReason(e.target.value)} />
        </label>
        {error && <Notice tone="error">{error}</Notice>}
        <div className="modal-actions">
          <button type="button" onClick={close} disabled={busy}>取消</button>
          <button className="primary" disabled={busy || !reason.trim()}>
            {busy ? "提交中…" : compensate ? "确认补偿" : "确认忽略"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

const views = {
  entries: { name: "额度流水", path: "/ledger", columns: ["账期", "流水类型", "变动页数", "关联任务或告警"] },
  changes: { name: "调额历史", path: "/ledger/changes", columns: ["调整前", "调整后", "调整理由", "操作人 ID"] },
  alerts: { name: "对账告警", path: "/ledger/alerts", columns: ["账期", "异常详情", "状态", "处置记录"] },
};
type View = keyof typeof views;
const initial = { month: "", reason: "", ref_id: "", status: "open" };

function DetailCells({ item, resolve, inspect }: {
  item: Entry | Change | LedgerAlert;
  resolve: (choice: Resolution) => void; inspect: (item: Entry | LedgerAlert) => void;
}) {
  if ("before" in item) {
    return <>
      <td className="nowrap"><QuotaLimits policy={item.before} /></td>
      <td className="nowrap"><QuotaLimits policy={item.after} /></td>
      <td style={{ minWidth: 135 }}>{item.reason?.trim() || "未记录理由"}</td>
      <td className="mono">{item.actor_id}</td>
    </>;
  }
  if ("kind" in item) {
    return <>
      <td className="nowrap">{item.month}</td>
      <td style={{ minWidth: 190 }}>
        <strong>{alertKinds[item.kind]}</strong>
        <div>{item.message}</div>
        <div className="mono">告警 ID {item.id}</div>
        {item.ref_id && <div className="mono">任务 ID {item.ref_id}</div>}
        <button className="text-button" onClick={() => inspect(item)}>核查流水</button>
      </td>
      <td><span className="role-badge">{statuses[item.status]}</span></td>
      <td style={{ minWidth: 150 }}>
        {item.status === "open" ? (
          <div className="row">
            {item.can_compensate &&
              <button className="primary" onClick={() => resolve({ item, action: "compensate" })}>补偿</button>}
            <button onClick={() => resolve({ item, action: "dismiss" })}>忽略</button>
          </div>
        ) : <>
          <div>{item.note || "未记录理由"}</div>
          <div className="mono">{item.handled_by ? `操作人 ${item.handled_by}` : "系统复查"}</div>
          {item.handled_at && <div className="muted">{utc(item.handled_at)} UTC</div>}
        </>}
      </td>
    </>;
  }
  return <>
    <td className="nowrap">{item.month}</td>
    <td className="nowrap">
      <strong>{reasons[item.reason] ?? item.reason}</strong>
      <small className="cell-sub mono">{item.reason}</small>
    </td>
    <td className="nowrap">
      {item.reason === "job_close" ? <>
        <strong>0 页</strong>
        <small className="cell-sub">成功 {pages(item.pages)}，不重复计费</small>
      </> : <strong className={item.pages < 0 ? "success-text" : ""}>
        {item.pages > 0 ? "+" : ""}{pages(item.pages)}
      </strong>}
    </td>
    <td style={{ minWidth: 175 }}>
      {item.reason === "compensate" ? <span className="mono">告警 ID {item.ref_id || "—"}</span> : item.ref_id ? <>
        <div className="mono">{item.ref_id}</div>
        {item.job_status && <span className="role-badge">{jobStatus[item.job_status] ?? item.job_status}</span>}
        <button className="text-button" onClick={() => inspect(item)}>查看任务流水</button>
      </> : "—"}
    </td>
  </>;
}

export default function LedgerPage() {
  const { me } = useAuth();
  return me ? <Ledger key={me.id + me.role} me={me} /> : <Loading />;
}

function Ledger({ me }: { me: UserInfo }) {
  const admin = me.role === "admin";
  const [view, setView] = useState<View>("entries");
  const [account, setAccount] = useState<Account | null>(me);
  const [picking, setPicking] = useState(false);
  const [filters, setFilters] = useState(initial);
  const [page, setPage] = useState(1);
  const [choice, setChoice] = useState<Resolution | null>(null);
  const [scanning, setScanning] = useState(false);
  const [summary, setSummary] = useState<Reconciliation | null>(null);
  const [failure, setFailure] = useState("");
  const [message, setMessage] = useState("");
  const current = views[view];
  const params: Record<string, string> = { month: filters.month };
  if (admin) params.user_id = account?.id ?? "*";
  if (view === "entries") {
    params.ref_id = filters.ref_id;
    params.reason = filters.reason;
  }
  if (view === "alerts") params.status = filters.status;
  const path = `${current.path}?${query(page, params)}`;
  const { data: response, loading, error, reload } = useResource(
    async (signal) => ({ path, result: await api<Result>(path, { signal }) }), [path],
  );
  const data = response?.path === path ? response.result : null;

  function changeFilter(key: keyof typeof initial, value: string) {
    setFilters((previous) => ({ ...previous, [key]: value }));
    setPage(1);
  }
  function chooseAccount(target: Account | null) {
    setPicking(false);
    setPage(1);
    setAccount(target);
    setFilters({ ...initial, month: filters.month, status: filters.status });
  }
  function openView(next: View) {
    if (next === view) return;
    setView(next);
    setPage(1);
    setFilters(initial);
    if (next === "alerts") setAccount(null);
    setFailure("");
    setSummary(null);
    setMessage("");
  }
  function inspect(item: Entry | LedgerAlert) {
    setView("entries");
    setAccount({ id: item.user_id, email: item.email });
    setFilters({ ...initial, month: item.month, ref_id: item.ref_id ?? "" });
    setPage(1);
    setMessage("");
  }
  async function reconcile() {
    if (scanning) return;
    setScanning(true);
    setFailure("");
    setSummary(null);
    setMessage("");
    try {
      setSummary(await api<Reconciliation>("/ledger/reconcile", { method: "POST" }));
      setPage(1);
      setAccount(null);
      setFilters(initial);
      reload();
    } catch (e) {
      setFailure(errorText(e));
    } finally {
      setScanning(false);
    }
  }
  function saved(item: LedgerAlert) {
    setChoice(null);
    setSummary(null);
    setMessage(`${item.email || item.user_id} · ${item.month} · ${alertKinds[item.kind]}${statuses[item.status]}。`);
    setPage(1);
    reload();
  }

  return (
    <div className="workspace-page">
      <PageHeading
        eyebrow="PERSONAL LEDGER"
        title="个人额度账本"
        description="按入队月份记账。任务先预留页数，成功页转为已结算，其余页数退回。"
        actions={
          <button onClick={reload} disabled={loading || scanning}><Icon name="refresh" />刷新</button>
        }
      />
      <div className="row" style={{ marginBottom: 18 }}>
        {(Object.keys(views) as View[]).map((key) =>
          (admin || key !== "alerts") && (
            <button key={key} aria-pressed={view === key} className={view === key ? "primary" : ""}
              disabled={scanning} onClick={() => openView(key)}>{views[key].name}</button>
          ))}
        {admin && <>
          <div className="spacer" />
          <button onClick={() => chooseAccount(me)} disabled={scanning || account?.id === me.id}>本人</button>
          <button onClick={() => chooseAccount(null)} disabled={scanning || !account}>全部账户</button>
          <button onClick={() => setPicking(true)} disabled={scanning}><Icon name="users" size={16} />选择用户</button>
        </>}
      </div>
      {admin && <div className="row" style={{ marginBottom: 16, overflowWrap: "anywhere" }}>
        <span className="role-badge">查询范围</span>
        <strong>{account ? account.email || account.id : "全部个人账户"}</strong>
        {account && <span className="mono">{account.id}</span>}
      </div>}
      {view === "entries" && data?.quota && <Balance balance={data.quota} />}
      {view === "alerts" && <>
        {summary && <Notice tone={summary.ocr_available ? "success" : "warning"}>
          全部账户对账完成，检查 {summary.scanned} 个账户，新增 {summary.created} 条告警，共 {summary.open} 条待处理。
          {!summary.ocr_available && "OCR 任务表不可用，已跳过依赖任务记录的检查。"}
        </Notice>}
        {failure && <Notice tone="error">{failure}</Notice>}
        {message && <Notice tone="success">{message}</Notice>}
      </>}
      <section className="panel" style={{ overflowWrap: "anywhere" }}>
        <div className="panel-heading" style={{ flexWrap: "wrap" }}>
          <h2><Icon name={view === "alerts" ? "shield" : "list"} />{current.name}</h2>
          {view === "entries" && <span className="muted">正数增加占用，负数减少占用。结算时转出预留和计入已用相互抵消。</span>}
          {view === "changes" && <span className="muted">系统默认表示当时未设置个人上限。</span>}
          {view === "alerts" &&
            <button className="primary" onClick={reconcile} disabled={scanning}>
              <Icon name="refresh" size={16} />{scanning ? "正在对账…" : "全部账户立即对账"}
            </button>}
        </div>
        <div className="panel-body row" style={{ alignItems: "end" }}>
          <label style={{ display: "grid", gap: 5 }}>
            {view === "changes" ? "调整月份（UTC）" : "账期"}
            <input type="month" value={filters.month} disabled={scanning} min="1000-01" max="9999-12"
              onChange={(e) => changeFilter("month", e.target.value)} />
          </label>
          {view === "entries" && <>
            <label style={{ display: "grid", gap: 5 }}>流水类型
              <select value={filters.reason} onChange={(e) => changeFilter("reason", e.target.value)}>
                <option value="">全部类型</option>
                {Object.entries(reasons).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              </select>
            </label>
            <label style={{ display: "grid", flex: "1 1 230px", minWidth: 0, gap: 5 }}>任务 ID 或补偿告警 ID
              <input type="search" placeholder="输入完整任务或告警 ID" maxLength={32} value={filters.ref_id}
                onChange={(e) => changeFilter("ref_id", e.target.value)} />
            </label>
          </>}
          {view === "alerts" &&
            <label style={{ display: "grid", gap: 5 }}>处置状态
              <select value={filters.status} disabled={scanning} onChange={(e) => changeFilter("status", e.target.value)}>
                <option value="">全部状态</option>
                {Object.entries(statuses).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              </select>
            </label>}
          <button disabled={scanning} onClick={() => { setFilters(initial); setPage(1); }}>重置筛选</button>
        </div>
        {(loading || scanning) && <Loading text={scanning ? "正在核查全部个人账户…" : "正在加载…"} />}
        {error && <Notice tone="error">{error} <button onClick={reload}>重试</button></Notice>}
        {data && !scanning && <>
          {!data.items.length ? (
            <EmptyState title={`暂无符合条件的${current.name}`} icon="list"
              description="可以调整月份或其他筛选条件后再查询。" />
          ) : (
            <div className="table-scroll">
              <table aria-label={current.name}>
                <thead>
                  <tr>
                    <th>时间（UTC）</th>
                    {!account && <th>个人账户</th>}
                    {current.columns.map((column) => <th key={column}>{column}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((item) => (
                    <tr key={item.id}>
                      <td className="nowrap" title={item.id}>{utc(item.created_at)}</td>
                      {!account && <td style={{ minWidth: 140 }}>
                        <div>{item.email}</div>
                        <div className="mono">{item.user_id}</div>
                        <button className="text-button" disabled={scanning}
                          onClick={() => chooseAccount({ id: item.user_id, email: item.email })}>只看此人</button>
                      </td>}
                      <DetailCells item={item} resolve={setChoice} inspect={inspect} />
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <Pagination page={data.page} pageSize={data.page_size} total={data.total} onChange={setPage} />
        </>}
      </section>
      {admin && picking && <AccountPicker close={() => setPicking(false)} select={chooseAccount} />}
      {admin && choice && <ResolveDialog choice={choice} close={() => setChoice(null)} saved={saved} />}
    </div>
  );
}
