import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useAuth } from "../../app/AuthProvider";
import { api } from "../../shared/http";
import { formatBytes } from "../management/management";
import { EmptyState, FileGlyph, Icon, Loading, Notice, PageHeading } from "../management/ui";
import { useResource } from "../management/useResource";
import TeamDialog, {
  roles, type Invitation, type Member, type Operation, type Team, type TeamFile,
} from "./TeamDialog";
import "./teams.css";

type OpenDialog = (op: Operation) => void;

function Invitations({ items, open, team }: {
  items: Invitation[];
  open: OpenDialog;
  team?: Team;
}) {
  if (!items.length) return null;
  return (
    <section className="panel">
      <div className="panel-heading">
        <h2>{team ? "已发出的邀请" : "收到的邀请"} <span className="count-badge">{items.length}</span></h2>
      </div>
      {items.map((invite) => (
        <div className="team-invite row" key={invite.id}>
          <div className="grow">
            <strong>{team ? invite.email : invite.team_name}</strong>{" "}
            <span className="role-badge">{roles[invite.role]}</span>
            <small className="cell-sub">邀请人 {invite.inviter_email}</small>
          </div>
          {team ? (
            (team.role === "owner" || invite.role !== "admin") && (
              <button onClick={() => open({ kind: "revoke", invite })}>撤销邀请</button>
            )
          ) : (
            <>
              <button onClick={() => open({ kind: "decline", invite })}>拒绝邀请</button>
              <button className="primary" onClick={() => open({ kind: "accept", invite })}>接受邀请</button>
            </>
          )}
        </div>
      ))}
    </section>
  );
}

function TeamSpace({ team, open }: { team: Team; open: OpenDialog }) {
  const { me, can } = useAuth();
  const editable = me?.role !== "viewer";
  const owner = editable && team.role === "owner";
  const manager = owner || (editable && team.role === "admin");
  const view = can("view");
  const add = view && editable && team.role !== "guest" && can("upload");
  const path = "/teams/" + team.id;
  const members = useResource((signal) => api<Member[]>(path + "/members", { signal }));
  const files = useResource((signal) =>
    view ? api<TeamFile[]>(path + "/files", { signal }) : Promise.resolve([]), [view],
  );
  const sent = useResource((signal) =>
    manager ? api<Invitation[]>(path + "/invitations", { signal }) : Promise.resolve([]), [manager],
  );
  const names = new Map(members.data?.map((member) => [
    member.user_id, member.display_name || member.email,
  ] as const));
  return (
    <>
      <section className="panel">
        <div className="panel-heading">
          <h2>
            <Icon name="folder" /> 团队文件
            {view && files.data && <span className="count-badge">{files.data.length}</span>}
          </h2>
          {add && (
            <div className="row">
              <button onClick={() => open({ kind: "attach", team })}>
                <Icon name="plus" size={16} /> 添加已有文件
              </button>
              <button className="primary" onClick={() => open({ kind: "upload", team })}>
                <Icon name="upload" size={16} /> 上传文件
              </button>
            </div>
          )}
        </div>
        {!view ? <div className="panel-body muted">当前账号没有文件阅读权限。</div>
          : files.loading ? <Loading />
          : files.error ? <Notice tone="error">{files.error}</Notice>
          : !files.data?.length ? (
            <EmptyState title="暂无团队文件" description={add
              ? "从个人文件库添加文件，或将新文档直接上传到团队。"
              : "团队成员添加文件后，你可以在这里打开阅读。"} />
          ) : (
            <div className="table-scroll">
              <table>
                <thead><tr><th>文件名</th><th>所有者</th><th>大小</th><th>操作</th></tr></thead>
                <tbody>
                  {files.data.map((file) => (
                    <tr key={file.id}>
                      <td>
                        <div className="file-name-cell">
                          <FileGlyph type={file.media_type} />
                          <div>
                            <Link to={`/files/${file.id}`}>{file.name}</Link>
                            <small className="cell-sub">{file.page_count} 页</small>
                          </div>
                        </div>
                      </td>
                      <td>{me?.id === file.owner_id ? "我" : names.get(file.owner_id) || "团队成员"}</td>
                      <td className="nowrap">{formatBytes(file.size)}</td>
                      <td>
                        <div className="row">
                          <Link className="button" to={`/files/${file.id}`}>打开</Link>
                          {(manager || (editable && file.owner_id === me?.id)) && (
                            <button onClick={() => open({ kind: "detach", team, file })}>移出文件</button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
      </section>
      <section className="panel">
        <div className="panel-heading">
          <h2>
            <Icon name="users" /> 团队成员
            {members.data && <span className="count-badge">{members.data.length}</span>}
          </h2>
          {manager && (
            <button onClick={() => open({ kind: "invite", team })}>
              <Icon name="plus" size={16} /> 邀请成员
            </button>
          )}
        </div>
        {members.loading ? <Loading /> : members.error ? <Notice tone="error">{members.error}</Notice> : (
          <div className="table-scroll">
            <table>
              <thead><tr><th>成员</th><th>团队角色</th>{manager && <th>操作</th>}</tr></thead>
              <tbody>
                {members.data?.map((member) => {
                  const self = member.user_id === me?.id;
                  const manage = !self && member.role !== "owner" && (owner || member.role !== "admin");
                  const active = !member.disabled && member.system_role !== "viewer";
                  return (
                    <tr key={member.user_id}>
                      <td>
                        <strong>{member.display_name || member.email}</strong>
                        {self && <span className="count-badge">我</span>}
                        {member.disabled && <span className="status-pill failed">已禁用</span>}
                        {member.display_name && <small className="cell-sub">{member.email}</small>}
                      </td>
                      <td><span className="role-badge">{roles[member.role]}</span></td>
                      {manager && (
                        <td>
                          {manage ? (
                            <div className="row">
                              {active && <button onClick={() => open({ kind: "role", team, member })}>更改角色</button>}
                              {owner && active && <button onClick={() => open({ kind: "transfer", team, member })}>转让团队</button>}
                              <button className="error" onClick={() => open({ kind: "remove", team, member })}>移除成员</button>
                            </div>
                          ) : "—"}
                        </td>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
      {manager && sent.error && <Notice tone="error">{sent.error}</Notice>}
      {manager && sent.data && <Invitations items={sent.data} open={open} team={team} />}
    </>
  );
}

export default function TeamsPage() {
  const { can } = useAuth();
  const [params, setParams] = useSearchParams();
  const [op, setOp] = useState<Operation | null>(null);
  const [message, setMessage] = useState("");
  const teams = useResource((signal) => api<Team[]>("/teams", { signal }));
  const incoming = useResource((signal) => api<Invitation[]>("/teams/invitations", { signal }));
  const selected = teams.data?.find((team) => team.id === params.get("team")) ?? teams.data?.[0];
  function refresh(success = "", teamId?: string) {
    setMessage(success);
    setOp(null);
    if (teamId) setParams({ team: teamId }, { replace: true });
    teams.reload();
    incoming.reload();
  }
  return (
    <div className="workspace-page teams-page">
      <PageHeading
        eyebrow="TEAM WORKSPACE"
        title="团队空间"
        description="集中阅读团队文档，按角色管理成员和文件访问权限。"
        actions={
          <>
            <button onClick={() => refresh()} disabled={teams.loading || incoming.loading}>
              <Icon name="refresh" size={16} /> 刷新
            </button>
            <Link className="button" to="/team-quota"><Icon name="chart" size={16} /> 团队配额</Link>
            {can("team_create") && (
              <button className="primary" onClick={() => setOp({ kind: "create" })}>
                <Icon name="plus" size={16} /> 创建团队
              </button>
            )}
          </>
        }
      />
      {message && <Notice tone="success">{message}</Notice>}
      {incoming.error && <Notice tone="error">{incoming.error}</Notice>}
      {incoming.data && <Invitations items={incoming.data} open={setOp} />}
      {teams.loading ? <Loading /> : teams.error ? <Notice tone="error">{teams.error}</Notice>
        : !selected ? (
          <section className="panel">
            <EmptyState title="尚未加入团队" icon="users" description={can("team_create")
              ? "创建自己的团队，或接受其他团队发来的邀请。"
              : "请联系团队管理员，通过你的注册邮箱邀请你加入。"} />
          </section>
        ) : (
          <>
            <section className="card row">
              <label htmlFor="team-selector">当前团队</label>
              <select id="team-selector" value={selected.id} onChange={(event) => {
                setMessage("");
                setParams({ team: event.target.value }, { replace: true });
              }}>
                {teams.data?.map((team) => <option key={team.id} value={team.id}>{team.name}</option>)}
              </select>
              <span className="role-badge">{roles[selected.role]}</span>
              <span className="muted">共 {teams.data?.length} 个团队</span>
            </section>
            <TeamSpace key={selected.id} team={selected} open={setOp} />
          </>
        )}
      {op && <TeamDialog op={op} close={() => setOp(null)} done={refresh} />}
    </div>
  );
}
