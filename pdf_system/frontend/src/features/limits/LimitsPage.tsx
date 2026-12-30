import { useState, type FormEvent } from "react";
import { api } from "../../shared/http";
import { errorText } from "../management/management";
import { Icon, Loading, Modal, Notice, PageHeading } from "../management/ui";
import { useResource } from "../management/useResource";

const rates = {
  admin_rpm: "管理员",
  user_rpm: "普通用户",
  viewer_rpm: "只读用户",
  anonymous_rpm: "匿名访问",
  team_rpm: "团队共享默认值",
};
const capacity = {
  queue_capacity: "全局未完成任务上限",
  user_running: "个人同时运行上限",
  team_running: "团队同时运行默认上限",
};
const teamFields = { rpm: "共享请求上限（次/分钟）", running: "同时运行上限（个）" };
type TeamPolicy = { rpm: number; running: number };
type Policy = Record<keyof typeof rates | keyof typeof capacity, number> & {
  teams: Record<string, TeamPolicy>;
};
type Team = { id: string; name: string; running: number; requests: number };
type Limits = {
  policy: Policy;
  backend: "redis" | "local" | "unavailable";
  requests: number;
  rejected: number;
  queued: number;
  retry_wait: number;
  running: number;
  expired: number;
  teams: Team[];
};
const backendNames = { redis: "Redis 计数", local: "本地计数", unavailable: "Redis 不可用" };

function Metric({ title, value, note, icon, color }: {
  title: string; value: number | null; note: string; icon: string; color: string;
}) {
  return (
    <article className="metric-card">
      <div>
        {title}
        <span className={`stat-icon ${color}`}><Icon name={icon} size={18} /></span>
      </div>
      <strong>{value?.toLocaleString("zh-CN") ?? "—"}</strong>
      <p>{note}</p>
    </article>
  );
}

function PolicyGroup<K extends string>({ title, labels, values, editing = false, disabled = false }: {
  title: string; labels: Record<K, string>; values: Record<NoInfer<K>, number>; editing?: boolean; disabled?: boolean;
}) {
  const Row = editing ? "label" : "div";
  return (
    <div className="form-stack">
      <strong style={{ overflowWrap: "anywhere" }}>{title}</strong>
      {(Object.keys(labels) as K[]).map((name) => (
        <Row key={name} style={{ display: "flex", flexDirection: "row", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
          {labels[name]}
          {editing ? (
            <input name={name} required type="number" min={1} max={1000000} step={1}
              defaultValue={values[name]} disabled={disabled} style={{ width: "8em" }} />
          ) : <b>{values[name].toLocaleString("zh-CN")}</b>}
        </Row>
      ))}
    </div>
  );
}

function PolicyDialog({ policy, target, onClose, onSaved }: {
  policy: Policy; target: "defaults" | Team; onClose: () => void; onSaved: () => void;
}) {
  const team = target === "defaults" ? null : target;
  const override = team && policy.teams[team.id];
  const [reset, setReset] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = new FormData(event.currentTarget);
    const next = { ...policy, teams: { ...policy.teams } };
    if (team) {
      if (reset) delete next.teams[team.id];
      else next.teams[team.id] = { rpm: Number(form.get("rpm")), running: Number(form.get("running")) };
    } else {
      const fields = { ...rates, ...capacity };
      for (const key of Object.keys(fields) as (keyof typeof fields)[]) {
        next[key] = Number(form.get(key));
      }
    }
    setBusy(true);
    setFailure("");
    try {
      await api<Limits>("/limits", { method: "PUT", body: JSON.stringify(next) });
      onSaved();
    } catch (e) {
      setFailure(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal title={team ? "团队限流策略" : "编辑策略"} busy={busy} onClose={onClose} wide={!team}>
      <form className="form-stack" onSubmit={save}>
        {team ? <>
          <PolicyGroup title={team.name} labels={teamFields} editing disabled={reset || busy}
            values={override ?? { rpm: policy.team_rpm, running: policy.team_running }} />
          {override && (
            <label className="checkbox-label">
              <input type="checkbox" checked={reset} disabled={busy} onChange={(e) => setReset(e.target.checked)} />
              恢复团队默认值（每分钟 {policy.team_rpm} 次，同时运行 {policy.team_running} 个）
            </label>
          )}
        </> : (
          <div className="two-column">
            <PolicyGroup title="API 请求上限（次/分钟）" labels={rates} values={policy} editing disabled={busy} />
            <PolicyGroup title="OCR 任务上限（个）" labels={capacity} values={policy} editing disabled={busy} />
          </div>
        )}
        <p className="muted">请输入 1 至 1,000,000 的整数。{!team && "已单独设置的团队继续使用各自的上限。"}</p>
        {failure && <Notice tone="error">{failure}</Notice>}
        <div className="modal-actions">
          <button type="button" onClick={onClose} disabled={busy}>取消</button>
          <button className="primary" disabled={busy}>{busy ? "正在保存…" : "保存策略"}</button>
        </div>
      </form>
    </Modal>
  );
}

function Monitor({ data }: { data: Limits }) {
  const { policy, queued, running, retry_wait, expired } = data;
  const total = queued + running + retry_wait + expired;
  const full = total >= policy.queue_capacity;
  const offline = data.backend === "unavailable";
  return (
    <>
      {offline && <Notice tone="error">Redis 不可用，受限接口暂时返回 503。仍可查看队列和修改策略。</Notice>}
      <div className="metric-grid">
        <Metric title="本分钟 API 请求" value={offline ? null : data.requests} note="含超限请求" icon="chart" color="blue" />
        <Metric title="本分钟超限拒绝" value={offline ? null : data.rejected} note="按自然分钟重置" icon="shield" color="rose" />
        <Metric title="排队中" value={queued} note={`另有 ${retry_wait} 个等待重试`} icon="clock" color="amber" />
        <Metric title="运行中" value={running} note={`另有 ${expired} 个等待接管`} icon="grid" color="green" />
      </div>
      <section className="panel">
        <div className="panel-heading">
          <h2>全局队列容量</h2>
          <span className="role-badge">{backendNames[data.backend]}</span>
        </div>
        <div className="panel-body">
          <div className="quota-summary">
            <strong>{total} <small>/ {policy.queue_capacity} 个任务</small></strong>
            <span>{full ? "已达上限，暂停接收新任务" : `还可接收 ${policy.queue_capacity - total} 个任务`}</span>
          </div>
          <div className="quota-track" aria-hidden>
            <span style={{ width: `${Math.min(100, total / policy.queue_capacity * 100)}%`, background: full ? "#c44856" : undefined }} />
          </div>
          <p className="muted">排队、等待重试、运行中和租约到期等待接管的任务均占用容量。</p>
        </div>
      </section>
    </>
  );
}

export default function LimitsPage() {
  const { data, loading, error, reload } = useResource(async (signal) => ({
    ...await api<Limits>("/limits", { signal }),
    refreshed: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
  }));
  const [target, setTarget] = useState<"defaults" | Team | null>(null);
  const [saved, setSaved] = useState(false);
  const [query, setQuery] = useState("");
  const teams = data?.teams.filter((team) => team.name.toLowerCase().includes(query.trim().toLowerCase())) ?? [];
  return (
    <div className="workspace-page">
      <PageHeading eyebrow="TRAFFIC & OCR" title="限流与队列"
        description={`查看 API 流量与 OCR 队列，调整角色和团队的使用上限。${data ? "上次刷新 " + data.refreshed : ""}`}
        actions={<>
          <button disabled={loading} onClick={() => { setSaved(false); reload(); }}><Icon name="refresh" />刷新监控</button>
          <button className="primary" disabled={!data} onClick={() => setTarget("defaults")}><Icon name="settings" />编辑策略</button>
        </>} />
      {saved && <Notice tone="success">限流策略已保存。</Notice>}
      {loading && <Loading />}
      {error && <Notice tone="error">{error}</Notice>}
      {data && <>
        <Monitor data={data} />
        <section className="panel section-gap">
          <div className="panel-heading"><h2>当前策略</h2><Icon name="shield" /></div>
          <div className="panel-body two-column">
            <PolicyGroup title="API 请求上限（次/分钟）" labels={rates} values={data.policy} />
            <PolicyGroup title="OCR 任务上限（个）" labels={capacity} values={data.policy} />
          </div>
        </section>
        <section className="panel section-gap">
          <div className="panel-heading" style={{ flexWrap: "wrap" }}>
            <h2>团队用量与策略</h2>
            <input type="search" aria-label="搜索团队" placeholder="搜索团队名称" value={query} onChange={(e) => setQuery(e.target.value)} />
          </div>
          <div className="table-scroll">
            <table>
              <thead>
                <tr><th>团队</th><th>本分钟获准请求 / 上限</th><th>运行中 / 上限</th><th>策略</th><th>操作</th></tr>
              </thead>
              <tbody>
                {teams.map((team) => {
                  const custom = data.policy.teams[team.id];
                  return (
                    <tr key={team.id}>
                      <td>{team.name}</td>
                      <td>{data.backend === "unavailable" ? "—" : team.requests} / {custom?.rpm ?? data.policy.team_rpm}</td>
                      <td>{team.running} / {custom?.running ?? data.policy.team_running}</td>
                      <td><span className="role-badge">{custom ? "单独设置" : "默认"}</span></td>
                      <td><button onClick={() => setTarget(team)}>设置上限</button></td>
                    </tr>
                  );
                })}
                {!teams.length && <tr><td colSpan={5} className="muted">{query.trim() ? "未找到匹配的团队。" : "暂无团队。"}</td></tr>}
              </tbody>
            </table>
          </div>
          <p className="panel-body muted">成员共享团队请求额度。加入多个团队时，各团队上限同时生效。运行任务按文件所有者和文件所属团队统计。</p>
        </section>
        {target && (
          <PolicyDialog policy={data.policy} target={target} onClose={() => setTarget(null)}
            onSaved={() => { setTarget(null); setSaved(true); reload(); }} />
        )}
      </>}
    </div>
  );
}
