import { Link } from "react-router-dom";
import { api } from "../../shared/http";
import { formatBytes, type QuotaOverview } from "../management/management";
import { Icon, Loading, Notice, PageHeading } from "../management/ui";
import { useResource } from "../management/useResource";
import "./quota.css";

function Meter({ used, reserved = 0, limit, remaining, bytes = false }: {
  used: number; reserved?: number; limit: number; remaining: number; bytes?: boolean;
}) {
  const format = bytes ? formatBytes : (n: number) => n.toLocaleString("zh-CN") + " 页";
  const total = used + reserved;
  const scale = Math.max(limit, total, 1);
  return (
    <>
      <div className="quota-summary">
        <strong>{format(total)} <small>/ {format(limit)}</small></strong>
        <span>剩余 {format(remaining)}</span>
      </div>
      <div className={total >= limit ? "quota-track near-limit" : "quota-track"} aria-hidden>
        <span style={{ width: `${100 * used / scale}%` }} />
        <i style={{ width: `${100 * reserved / scale}%` }} />
      </div>
      {remaining === 0 && <p className="quota-limit">已达到上限，暂时无法{bytes ? "新增文件" : "提交识别任务"}。</p>}
    </>
  );
}

export default function QuotaPage() {
  const { data, reload, loading, error } = useResource(
    (signal) => api<QuotaOverview>("/quota/overview", { signal }),
  );
  const q = data?.quota;
  const days = data?.daily ?? [];
  const peak = Math.max(1, ...days.map((d) => d.pages));
  return (
    <div className="workspace-page">
      <PageHeading eyebrow="PERSONAL USAGE" title="配额与用量"
        description="仅显示当前账号的用量。需要提高上限时，请联系管理员。"
        actions={<button onClick={reload} disabled={loading}><Icon name="refresh" />刷新用量</button>} />
      {loading && <Loading />}
      {error && <Notice tone="error">{error}</Notice>}
      {data && q && <>
        <div className="two-column">
          <section className="panel">
            <div className="panel-heading"><h2>OCR 识别页数</h2><span className="role-badge">{q.month}</span></div>
            <div className="panel-body">
              <Meter used={q.pages_used} reserved={q.pages_reserved} limit={q.pages_limit} remaining={q.pages_remaining} />
              <div className="quota-legend">
                <span><i />已结算 {q.pages_used} 页</span>
                <span><i />已预留 {q.pages_reserved} 页</span>
              </div>
              <p className="muted">下次重置时间为 {q.reset_date} 00:00 UTC。任务入队时预留页数，仅扣成功页。中途取消会退回未成功的页数。</p>
            </div>
          </section>
          <section className="panel">
            <div className="panel-heading"><h2>文件存储</h2><span className="role-badge">文件库 {data.files} 份</span></div>
            <div className="panel-body">
              <Meter used={data.storage_bytes} limit={data.storage_limit} remaining={data.storage_remaining} bytes />
              <div className="quota-legend"><span><i />含回收站 {formatBytes(data.trash_bytes)}</span></div>
              <p className="muted">上传、合并和拆分生成的文件都占用空间。进入<Link to="/trash">回收站</Link>彻底删除后释放空间。</p>
            </div>
          </section>
        </div>
        <section className="panel section-gap">
          <div className="panel-heading"><h2>近 7 日识别结算</h2><strong>共 {days.reduce((sum, d) => sum + d.pages, 0)} 页</strong></div>
          <div className="panel-body">
            <div className="quota-days">
              {days.map(({ date, pages }) => (
                <div key={date}>
                  <strong>{pages}</strong>
                  <span style={{ height: 3 + pages / peak * 95 }} />
                  <time dateTime={date}>{date.slice(5)}</time>
                </div>
              ))}
            </div>
            <p className="muted">按 UTC 结算日期统计成功页数。跨月完成的任务仍扣入队月份的额度。</p>
          </div>
        </section>
      </>}
    </div>
  );
}
