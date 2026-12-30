import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "../../shared/http";
import { errorText, roleNames, type Role } from "../management/management";
import { Icon, Loading, Modal, Notice, PageHeading, Pagination } from "../management/ui";
import { useResource } from "../management/useResource";

const actions: Record<string, string> = {
  view: "查看",
  download: "下载",
  edit: "编辑",
  ocr: "OCR 识别",
  share: "分享",
  upload: "上传",
  team_create: "创建团队",
};
const pageSize = 20;

interface CustomRole {
  id: string;
  name: string;
  description: string;
  permissions: string[];
  user_count: number;
}

interface Member {
  id: string;
  email: string;
  display_name: string;
  role: Role;
  disabled: boolean;
  role_ids: string[];
  permissions: string[];
}

type Dialog =
  | { kind: "edit"; role?: CustomRole }
  | { kind: "delete"; role: CustomRole }
  | { kind: "assign"; member: Member };

function permissionNames(permissions: string[]) {
  return Object.keys(actions).filter((key) => permissions.includes(key))
    .map((key) => actions[key]).join("、") || "无操作权限";
}

function RoleDialog({ dialog, roles, onClose, onSaved }: {
  dialog: Dialog;
  roles: CustomRole[];
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const member = dialog.kind === "assign" ? dialog.member : undefined;
  const role = dialog.kind === "assign" ? undefined : dialog.role;
  const [name, setName] = useState(role?.name ?? "");
  const [description, setDescription] = useState(role?.description ?? "");
  const [selected, setSelected] = useState(member?.role_ids ?? role?.permissions ?? []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const deleting = dialog.kind === "delete";
  const restoring = member && member.role_ids.length > 0 && !selected.length;
  const title = member ? "分配角色" : deleting ? "删除角色" : role ? "编辑角色" : "新建角色";

  // 预览仅用于提交前核对。列表的实际权限始终来自服务端。
  const ceiling = member?.role === "viewer" ? ["view", "download"] : Object.keys(actions);
  const preview = !selected.length ? ceiling : ceiling.filter((key) =>
    roles.some((item) => selected.includes(item.id) && item.permissions.includes(key)),
  );

  function toggle(key: string) {
    setSelected((values) => values.includes(key)
      ? values.filter((value) => value !== key)
      : [...values, key]);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      if (member) {
        const saved = await api<Member>(`/rbac/users/${encodeURIComponent(member.id)}/roles`, {
          method: "PUT", body: JSON.stringify({ role_ids: selected }),
        });
        onSaved(`已更新 ${saved.email} 的角色分配。`);
      } else if (deleting && role) {
        await api(`/rbac/roles/${encodeURIComponent(role.id)}`, { method: "DELETE" });
        onSaved(`已删除角色“${role.name}”。`);
      } else {
        const saved = await api<CustomRole>(role ? `/rbac/roles/${encodeURIComponent(role.id)}` : "/rbac/roles", {
          method: role ? "PUT" : "POST",
          body: JSON.stringify({
            name: name.trim(), description: description.trim(), permissions: selected,
          }),
        });
        onSaved(`已${role ? "更新" : "创建"}角色“${saved.name}”。`);
      }
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  }

  return (
    <Modal title={title} onClose={onClose} busy={busy}>
      <form className="form-stack" onSubmit={submit} style={{ overflowWrap: "anywhere" }}>
        {member ? (
          <>
            <div>
              <strong>{member.email}</strong> <span className="role-badge">{roleNames[member.role]}</span>
              <p>可多选。系统合并所选角色的权限，替代账号默认权限。</p>
              {member.role === "viewer" && <p>只读用户最多可查看和下载。</p>}
            </div>
            <div className="form-stack" style={{ maxHeight: "32vh", overflowY: "auto" }}>
              {roles.map((item) => (
                <label className="checkbox-label" key={item.id}>
                  <input type="checkbox" checked={selected.includes(item.id)}
                    disabled={busy} onChange={() => toggle(item.id)} />
                  <span>{item.name}<small className="cell-sub">{permissionNames(item.permissions)}</small></span>
                </label>
              ))}
            </div>
            <Notice tone={restoring ? "warning" : "info"}>
              {restoring && <strong>移除全部角色会恢复账号默认权限，可能扩大访问范围。</strong>}
              <div>保存后允许的操作为 {permissionNames(preview)}。</div>
            </Notice>
          </>
        ) : deleting ? (
          <Notice tone="warning">确定删除角色“{role?.name}”吗？删除后无法恢复。</Notice>
        ) : (
          <>
            <label>
              角色名称
              <input required maxLength={64} value={name} disabled={busy}
                placeholder="例如，文档校对员" onChange={(event) => setName(event.target.value)} />
            </label>
            <label>
              角色说明（选填）
              <textarea rows={2} maxLength={255} value={description} disabled={busy}
                onChange={(event) => setDescription(event.target.value)} />
            </label>
            <strong>操作权限</strong>
            <div className="row" role="group" aria-label="操作权限">
              {Object.entries(actions).map(([key, label]) => (
                <label key={key} className="checkbox-label">
                  <input type="checkbox" disabled={busy} checked={selected.includes(key)}
                    onChange={() => toggle(key)} />
                  {label}
                </label>
              ))}
            </div>
            {!selected.length && <Notice tone="warning">此角色不授予任何操作权限。</Notice>}
            {!!role?.user_count && (
              <Notice>保存后，修改将立即影响分配了此角色的 {role.user_count} 个账号。</Notice>
            )}
          </>
        )}
        {error && <Notice tone="error">{error}</Notice>}
        <div className="modal-actions">
          <button type="button" disabled={busy} onClick={onClose}>取消</button>
          <button className={deleting ? "danger" : "primary"}
            disabled={busy || (dialog.kind === "edit" && !name.trim())}>
            {busy ? "正在提交…" : deleting ? "确认删除" : restoring ? "确认恢复默认权限"
              : member ? "保存分配" : "保存角色"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

export default function RolesPage() {
  const [keyword, setKeyword] = useState("");
  const [page, setPage] = useState(1);
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [message, setMessage] = useState("");
  const roles = useResource((signal) => api<{ items: CustomRole[] }>("/rbac/roles", { signal }));
  const users = useResource((signal) => api<{ items: Member[]; total: number }>(
    `/rbac/users?keyword=${encodeURIComponent(keyword.trim())}&page=${page}&page_size=${pageSize}`,
    { signal },
  ), [keyword, page]);
  const items = roles.data?.items ?? [];
  const names = new Map(items.map((item) => [item.id, item.name]));

  function refresh(result = "") {
    setMessage(result);
    setDialog(null);
    roles.reload();
    users.reload();
  }

  return (
    <div className="workspace-page">
      <PageHeading eyebrow="WORKSPACE ADMINISTRATION" title="角色与权限"
        description="自定义角色可组合使用，不能授予系统管理权限。文件访问还需满足对应的资源授权。"
        actions={
          <>
            <Link to="/admin/audit">查看操作审计</Link>
            <button onClick={() => refresh()} disabled={roles.loading || users.loading}>
              <Icon name="refresh" />刷新
            </button>
            <button className="primary" onClick={() => setDialog({ kind: "edit" })}>
              <Icon name="plus" />新建角色
            </button>
          </>
        }
      />
      {message && <Notice tone="success">{message}</Notice>}
      <section className="panel">
        <div className="panel-heading">
          <h2>自定义角色 {roles.data && <span className="count-badge">{items.length}</span>}</h2>
          <span className="muted">删除前需先解除所有用户的绑定</span>
        </div>
        {roles.loading ? <Loading /> : roles.error ? <Notice tone="error">{roles.error}</Notice>
          : !items.length ? (
            <p className="panel-body muted">还没有自定义角色。新建角色后，即可在下方为用户分配。</p>
          ) : (
            <div className="table-scroll">
              <table aria-label="自定义角色">
                <thead>
                  <tr><th>角色</th><th>操作权限</th><th>用户数</th><th>操作</th></tr>
                </thead>
                <tbody>
                  {items.map((role) => (
                    <tr key={role.id}>
                      <td style={{ maxWidth: 280, overflowWrap: "anywhere" }}>
                        <strong>{role.name}</strong>
                        {role.description && <small className="cell-sub">{role.description}</small>}
                      </td>
                      <td>{permissionNames(role.permissions)}</td>
                      <td>{role.user_count}</td>
                      <td>
                        <div className="row">
                          <button onClick={() => setDialog({ kind: "edit", role })}>编辑</button>
                          <button className="danger subtle" disabled={role.user_count > 0}
                            onClick={() => setDialog({ kind: "delete", role })}>删除</button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
      </section>
      <section className="panel section-gap">
        <div className="panel-heading" style={{ flexWrap: "wrap" }}>
          <h2>用户角色分配</h2>
          <input type="search" aria-label="搜索用户" placeholder="搜索名称或邮箱…" maxLength={100}
            value={keyword} onChange={(event) => { setKeyword(event.target.value); setPage(1); }} />
        </div>
        {users.loading || roles.loading ? <Loading /> : users.error ? <Notice tone="error">{users.error}</Notice>
          : users.data && (
            <>
              <div className="table-scroll">
                <table aria-label="用户角色分配">
                  <thead>
                    <tr><th>用户</th><th>系统角色</th><th>自定义角色</th><th>当前权限</th><th>操作</th></tr>
                  </thead>
                  <tbody>
                    {users.data.items.map((member) => (
                      <tr key={member.id}>
                        <td style={{ maxWidth: 220, overflowWrap: "anywhere" }}>
                          <strong>{member.display_name || member.email}</strong>
                          {member.display_name && <small className="cell-sub">{member.email}</small>}
                          {member.disabled && <span className="status-pill failed">已禁用</span>}
                        </td>
                        <td><span className="role-badge">{roleNames[member.role]}</span></td>
                        <td style={{ maxWidth: 200, overflowWrap: "anywhere" }}>
                          {member.role_ids.map((id) => names.get(id) ?? "未知角色").join("、") || "系统默认"}
                        </td>
                        <td>{permissionNames(member.permissions)}</td>
                        <td>
                          {member.role === "admin" ? <span className="muted">固定权限</span> : (
                            <button disabled={!items.length || member.role_ids.some((id) => !names.has(id))}
                              onClick={() => setDialog({ kind: "assign", member })}>
                              分配角色
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                    {!users.data.items.length && (
                      <tr><td colSpan={5} className="muted">没有符合条件的用户。</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
              <Pagination page={page} total={users.data.total} pageSize={pageSize} onChange={setPage} />
            </>
          )}
      </section>
      {dialog && (
        <RoleDialog dialog={dialog} roles={items} onClose={() => setDialog(null)} onSaved={refresh} />
      )}
    </div>
  );
}
