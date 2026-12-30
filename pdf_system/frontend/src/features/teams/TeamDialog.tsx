import { useState, type FormEvent } from "react";
import { api } from "../../shared/http";
import { validateUpload } from "../files/filesApi";
import { filesChanged } from "../management/fileEvents";
import { errorText, formatBytes, normalizeFilename } from "../management/management";
import { Loading, Modal, Notice } from "../management/ui";
import { useResource } from "../management/useResource";

export const roles = {
  owner: "所有者",
  admin: "管理员",
  member: "成员",
  guest: "访客",
};
type Role = keyof typeof roles;
export type Team = { id: string; name: string; role: Role; owner_id: string };
export type Member = {
  user_id: string;
  email: string;
  display_name: string;
  role: Role;
  system_role: string;
  disabled: boolean;
};
export type Invitation = {
  id: string;
  team_id: string;
  team_name: string;
  email: string;
  inviter_email: string;
  role: Role;
};
export type TeamFile = {
  id: string;
  name: string;
  owner_id: string;
  size: number;
  page_count: number;
  media_type: string;
};
export type Operation =
  | { kind: "create" }
  | { kind: "accept" | "decline" | "revoke"; invite: Invitation }
  | { kind: "invite" | "attach" | "upload"; team: Team }
  | { kind: "role" | "remove" | "transfer"; team: Team; member: Member }
  | { kind: "detach"; team: Team; file: TeamFile };

const labels = {
  create: "创建团队",
  accept: "接受邀请",
  decline: "拒绝邀请",
  invite: "邀请成员",
  revoke: "撤销邀请",
  role: "更改角色",
  remove: "移除成员",
  transfer: "转让团队",
  attach: "添加已有文件",
  upload: "上传文件",
  detach: "移出文件",
};

function FilePicker({ busy, files }: { busy: boolean; files: TeamFile[] }) {
  if (!files.length)
    return <Notice>暂无可添加的个人文件。可返回团队空间直接上传。</Notice>;
  return (
    <label>
      我的文件
      <select name="file_id" required defaultValue="" disabled={busy}>
        <option value="" disabled>请选择尚未加入团队的文件</option>
        {files.map((file) => (
          <option key={file.id} value={file.id}>
            {file.name} · {file.page_count} 页 · {formatBytes(file.size)}
          </option>
        ))}
      </select>
    </label>
  );
}

async function apply(op: Operation, form: FormData): Promise<[string, string?]> {
  const path = "team" in op ? `/teams/${op.team.id}` : "/teams";
  const role = form.get("role");
  switch (op.kind) {
    case "create": {
      const name = String(form.get("name")).trim();
      if (!name) throw new Error("请填写团队名称。");
      const team = await api<Team>("/teams", {
        method: "POST", body: JSON.stringify({ name }),
      });
      return [`已创建团队「${team.name}」。`, team.id];
    }
    case "accept":
    case "decline":
      await api(`/teams/invitations/${op.invite.id}/${op.kind}`, { method: "POST" });
      return op.kind === "accept"
        ? [`已加入「${op.invite.team_name}」。`, op.invite.team_id]
        : ["已拒绝邀请。"];
    case "revoke":
      await api(`/teams/${op.invite.team_id}/invitations/${op.invite.id}`, { method: "DELETE" });
      return ["已撤销邀请。"];
    case "invite":
      await api(path + "/invitations", {
        method: "POST", body: JSON.stringify({ email: String(form.get("email")).trim(), role }),
      });
      return ["已发送邀请，对方可在团队空间接受。"];
    case "role":
      await api(`${path}/members/${op.member.user_id}`, {
        method: "PATCH", body: JSON.stringify({ role }),
      });
      return ["已更新成员角色。"];
    case "remove":
      await api(`${path}/members/${op.member.user_id}`, { method: "DELETE" });
      return ["已移除成员。"];
    case "transfer":
      await api(path + "/transfer", {
        method: "POST", body: JSON.stringify({ user_id: op.member.user_id }),
      });
      return ["已转让团队，你现在是管理员。"];
    case "attach":
      if (!form.get("file_id")) throw new Error("请先选择可添加的文件。");
      await api(path + "/files", {
        method: "POST", body: JSON.stringify({ file_id: form.get("file_id") }),
      });
      filesChanged();
      return ["文件已添加到团队。"];
    case "upload": {
      const file = form.get("file");
      if (!(file instanceof File)) throw new Error("请先选择文件。");
      await validateUpload(file);
      form.set("file", file, normalizeFilename(file.name));
      await api(path + "/upload", { method: "POST", body: form });
      filesChanged();
      return ["文件已上传到团队。"];
    }
    case "detach":
      await api(`${path}/files/${op.file.id}`, { method: "DELETE" });
      filesChanged();
      return ["文件已移出团队。"];
  }
}

export default function TeamDialog({ op, close, done }: {
  op: Operation;
  close: () => void;
  done: (message: string, teamId?: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const available = useResource((signal) =>
    op.kind === "attach" ? api<TeamFile[]>("/teams/available-files", { signal }) : Promise.resolve([]),
    [op.kind],
  );
  const danger = ["decline", "revoke", "remove", "transfer", "detach"].includes(op.kind);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setError("");
    setBusy(true);
    try {
      done(...await apply(op, new FormData(event.currentTarget)));
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  }
  return (
    <Modal title={labels[op.kind]} onClose={close} busy={busy}>
      <form onSubmit={submit}>
        <div className="form-stack">
          {op.kind === "create" && (
            <label>
              团队名称
              <input name="name" placeholder="例如，文档校对组" required maxLength={80} disabled={busy} />
            </label>
          )}
          {"team" in op && <strong>「{op.team.name}」</strong>}
          {"invite" in op && (
            <div>
              <strong>「{op.invite.team_name}」 · {roles[op.invite.role]}</strong>
              <div>{op.kind === "revoke" ? `受邀人 ${op.invite.email}` : `邀请人 ${op.invite.inviter_email}`}</div>
            </div>
          )}
          {"member" in op && <div>{op.member.email} · 当前为{roles[op.member.role]}</div>}
          {op.kind === "invite" && (
            <label>
              成员邮箱
              <input name="email" type="email" maxLength={190} placeholder="已注册账号的邮箱" required disabled={busy} />
              <small>系统只读用户只能受邀成为访客。</small>
            </label>
          )}
          {(op.kind === "invite" || op.kind === "role") && (
            <label>
              团队角色
              <select name="role" disabled={busy} defaultValue={op.kind === "role" ? op.member.role : "member"}>
                {op.team.role === "owner" && <option value="admin">管理员 · 管理成员和文件分享</option>}
                <option value="member">成员 · 阅读、下载、编辑和 OCR</option>
                <option value="guest">访客 · 仅阅读</option>
              </select>
            </label>
          )}
          {op.kind === "role" && op.member.role === "admin" && (
            <Notice tone="warning">降级后，对方发出的待处理邀请及其创建的团队文件分享将撤销。</Notice>
          )}
          {op.kind === "transfer" && (
            <Notice tone="warning">对方将成为团队所有者，你的角色将变为管理员。你发出且尚未接受的管理员邀请将撤销。</Notice>
          )}
          {op.kind === "remove" && (
            <Notice tone="warning">对方将失去团队访问权限，其发出的团队邀请与分享将撤销。其文件会移出团队，个人原件保留。移出文件的协作授权和其他成员创建的分享也将撤销。</Notice>
          )}
          {op.kind === "detach" && (
            <Notice tone="warning">「{op.file.name}」移出团队后，所有者仍保留个人原件。文件的协作授权和其他成员创建的分享将撤销。</Notice>
          )}
          {op.kind === "attach" && (
            available.loading ? <Loading /> : available.error ? <Notice tone="error">{available.error}</Notice> : (
              <>
                <FilePicker busy={busy} files={available.data ?? []} />
                <div className="muted">如已授权给团队外用户，请先在文件协作页面撤销相应授权。</div>
              </>
            )
          )}
          {op.kind === "upload" && (
            <label>
              选择文件
              <input name="file" type="file" accept=".pdf,.png,.jpeg,.jpg" required disabled={busy} />
              <small>支持 PDF、PNG、JPEG，单个文件不超过 20 MiB。</small>
            </label>
          )}
          {(op.kind === "attach" || op.kind === "upload") && (
            <div className="muted">添加后，团队成员可按角色访问此文件。文件仍归你所有。</div>
          )}
          {error && <Notice tone="error">{error}</Notice>}
        </div>
        <div className="modal-actions">
          <button type="button" onClick={close} disabled={busy}>取消</button>
          <button className={danger ? "danger" : "primary"} disabled={busy || (op.kind === "attach" && !available.data?.length)}>
            {busy ? "正在处理…" : op.kind === "invite" ? "发送邀请" : "确认" + labels[op.kind]}
          </button>
        </div>
      </form>
    </Modal>
  );
}
