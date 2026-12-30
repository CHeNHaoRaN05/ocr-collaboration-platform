import { useState } from "react";
import { api } from "../../shared/http";
import { asDate, type AuditItem, type PageResult } from "../management/management";
import { Icon, Loading, Notice, PageHeading, Pagination } from "../management/ui";
import { useResource } from "../management/useResource";

const actions: Record<string, string> = {
  rbac_role_created: "新建角色",
  rbac_role_updated: "修改角色权限",
  rbac_role_deleted: "删除角色",
  rbac_roles_assigned: "分配自定义角色",
  quota_changed: "调整配额",
  team_created: "创建团队",
  team_invited: "邀请成员",
  team_accepted: "接受邀请",
  team_declined: "拒绝邀请",
  team_invite_revoked: "撤销邀请",
  team_role_changed: "更改成员角色",
  team_transferred: "转让团队",
  team_member_removed: "移除团队成员",
  team_file_added: "加入团队文件",
  team_file_removed: "移出团队文件",
  team_quota_changed: "调整团队配额",
  member_quota_changed: "调整成员配额",
  acl_granted: "授予文件权限",
  acl_revoked: "撤销文件权限",
  limits_updated: "修改限流策略",
  ledger_rechecked: "复查账务告警",
  ledger_reconciled: "执行对账",
  ledger_compensated: "补偿账务差额",
  ledger_dismissed: "关闭账务告警",
  user_role_changed: "更改角色",
  user_disabled: "禁用账号",
  user_enabled: "启用账号",
  user_registered: "注册账号",
  user_logged_in: "登录",
  user_logged_out: "登出",
  token_refreshed: "续期会话",
  user_password_changed: "修改密码",
  share_created: "创建分享",
  share_revoked: "撤销分享",
  share_access: "访问分享",
  share_denied: "分享访问被拒",
  file_uploaded: "上传文件",
  file_updated: "修改文件",
  file_derived: "生成衍生文件",
  file_trashed: "移入回收站",
  file_restored: "还原文件",
  file_purged: "彻底删除文件",
  bookmark_created: "添加书签",
  bookmark_deleted: "删除书签",
  annotation_created: "添加批注",
  annotation_deleted: "删除批注",
};

const pageSize = 20;
const initial = { action: "", actor_id: "", date_from: "", date_to: "" };

export default function AuditPage() {
  const [filters, setFilters] = useState(initial);
  const [page, setPage] = useState(1);
  function change(key: keyof typeof initial, value: string) {
    setFilters((previous) => ({ ...previous, [key]: value }));
    setPage(1);
  }
  const query = new URLSearchParams({
    envelope: "true",
    limit: String(pageSize),
    offset: String((page - 1) * pageSize),
  });
  for (const [key, value] of Object.entries(filters)) {
    if (value.trim()) query.set(key, value.trim());
  }
  const path = `/audit?${query}`;
  const { data, loading, error, reload } = useResource(
    (signal) => api<PageResult<AuditItem>>(path, { signal }),
    [path],
  );
  return (
    <div className="workspace-page">
      <PageHeading
        eyebrow="AUDIT LOG"
        title="操作审计"
        description="查看账号、配额、分享与文档的操作记录。时间和日期筛选均使用 UTC。"
        actions={
          <button onClick={reload} disabled={loading}>
            <Icon name="refresh" />刷新
          </button>
        }
      />
      <section className="panel">
        <div className="panel-body row">
          <label>
            操作类型
            <select value={filters.action} onChange={(e) => change("action", e.target.value)}>
              <option value="">全部操作</option>
              {Object.entries(actions).map(([key, label]) => (
                <option key={key} value={key}>{label}</option>
              ))}
            </select>
          </label>
          <label className="grow">
            操作者 ID
            <input
              placeholder="输入完整 ID 或 guest"
              maxLength={128}
              value={filters.actor_id}
              onChange={(e) => change("actor_id", e.target.value)}
            />
          </label>
          <label>
            开始日期
            <input type="date" value={filters.date_from} max={filters.date_to || "9999-12-30"}
              onChange={(e) => change("date_from", e.target.value)} />
          </label>
          <label>
            结束日期
            <input type="date" value={filters.date_to} min={filters.date_from} max="9999-12-30"
              onChange={(e) => change("date_to", e.target.value)} />
          </label>
          <button onClick={() => { setFilters(initial); setPage(1); }}>重置筛选</button>
        </div>
        {error && <Notice tone="error">{error}</Notice>}
        {loading && <Loading />}
        {data && (
          <>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>时间（UTC）</th>
                    <th>操作类型</th>
                    <th>操作者 ID</th>
                    <th>操作对象 ID</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((item) => (
                    <tr key={item.id}>
                      <td>{asDate(item.created_at).toISOString().slice(0, 19).replace("T", " ")}</td>
                      <td>
                        <strong>{actions[item.action] ?? item.action}</strong>
                        <small className="cell-sub mono">{item.action}</small>
                      </td>
                      <td className="mono">{item.actor_id}</td>
                      <td className="mono">{item.action === "share_denied" ? "—" : item.resource_id ?? "—"}</td>
                    </tr>
                  ))}
                  {!data.items.length && (
                    <tr><td colSpan={4} className="muted">没有符合条件的记录。</td></tr>
                  )}
                </tbody>
              </table>
            </div>
            <Pagination page={page} total={data.total} pageSize={pageSize} onChange={setPage} />
          </>
        )}
      </section>
    </div>
  );
}
