"""Regenerate the architecture figures with Python 3.10+ and the standard library."""

from pathlib import Path
from xml.sax.saxutils import escape
import ast

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
INK = "#172c45"
TEXT = "#324861"
MUTED = "#526983"
LINE = "#cddbe6"
BLUE = "#1f57a9"
TEAL = "#087363"
VIOLET = "#6745af"
AMBER = "#945113"
TINT = {BLUE: "#eef5ff", TEAL: "#e9f8f4", VIOLET: "#f4efff", AMBER: "#fff4e3"}
W = 1560
FAMILY = "'Noto Sans CJK SC','Microsoft YaHei','PingFang SC',Arial,sans-serif"
CODE = "Consolas,'Liberation Mono',monospace"
parts: list[str] = []


def box(x, y, w, h, fill="white", edge="none", r=14):
    parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" '
                 f'fill="{fill}" stroke="{edge}" stroke-width="1.6"/>')


def text(x, y, label, size=20, color=TEXT, weight=400, anchor="start", family=FAMILY):
    parts.append(f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" '
                 f'font-weight="{weight}" text-anchor="{anchor}" fill="{color}">{escape(label)}</text>')


def path(d, stroke, width=2.5, arrow=False, dash=False):
    attrs = ' marker-end="url(#arrow)"' if arrow else ""
    attrs += ' stroke-dasharray="7 6"' if dash else ""
    parts.append(f'<path d="{d}" stroke="{stroke}" stroke-width="{width}" fill="none" '
                 f'stroke-linejoin="round" stroke-linecap="round"{attrs}/>')


def begin(index, title, desc, height):
    parts.clear()
    parts.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{height}" '
                 f'viewBox="0 0 {W} {height}" role="img" aria-labelledby="title desc">')
    parts.append(f'<title id="title">{escape(title)}</title><desc id="desc">{escape(desc)}</desc>')
    parts.append('<defs><marker id="arrow" markerWidth="10" markerHeight="9" refX="9" refY="4.5" '
                 'orient="auto" markerUnits="userSpaceOnUse"><path d="M0 0L10 4.5L0 9Z" fill="#526983"/></marker></defs>')
    box(0, 0, W, height, r=0)
    box(50, 40, 66, 54, BLUE, r=11)
    text(83, 77, index, 29, "white", 700, "middle", CODE)
    text(139, 79, title, 36, INK, 700)
    text(50, 137, desc, 22, MUTED)
    path("M50 166H1510", LINE, 1.5)


def save(name):
    parts.append("</svg>")
    (HERE / f"{name}.svg").write_text("\n".join(parts) + "\n", encoding="utf-8", newline="\n")


def component(x, y, title, subtitle, first, second, color, symbol):
    box(x, y, 376, 186, edge=LINE)
    box(x+23, y+23, 53, 53, TINT[color], r=12)
    parts.append(f'<g transform="translate({x+31} {y+31})">')
    for d in symbol:
        path(d, color, 2.2)
    parts.append("</g>")
    text(x+93, y+45, title, 24, INK, 700)
    text(x+93, y+71, subtitle, 17, color, 600)
    path(f"M{x+23} {y+95}h330", LINE, 1.3)
    text(x+23, y+130, first)
    text(x+23, y+162, second)


def architecture():
    begin("01", "从文档上传到识别结算", "箭头指向被调用的组件。API 与独立识别进程通过数据库交接任务，共用同一份文件。", 1056)
    component(50, 208, "浏览器", "React  /  TypeScript", "上传文档、分配权限、提交识别", "查看进度、结果及配额流水", BLUE,
              ["M3 5H34V32H3Z M3 13H34 M8 9H9 M14 9H15 M10 20H26 M10 26H21"])
    component(592, 208, "应用服务", "FastAPI  /  SQLAlchemy", "核对账号、角色、团队与文件授权", "校验容量、预留页数、创建任务", BLUE,
              ["M4 4H33V15H4Z M4 22H33V33H4Z M9 9H11 M9 27H11 M18 9H28 M18 27H28"])
    component(1134, 208, "请求限流", "Redis", "控制时间窗口内的请求次数", "未启用 Redis 时使用本地计数", VIOLET,
              ["M2 11L18 3L35 11L18 19Z M2 18L18 26L35 18 M2 25L18 33L35 25"])
    component(50, 536, "识别进程", "PaddleOCR  /  CPU", "领取任务并维持租约，逐页识别", "保存页结果、更新索引、结算", TEAL,
              ["M7 7H30V30H7Z M13 13H24V24H13Z M13 3V7 M24 3V7 M13 30V34 M24 30V34",
               "M3 13H7 M3 24H7 M30 13H34 M30 24H34"])
    component(592, 536, "业务数据库", "MySQL 8  /  SQLite", "保存用户、授权、任务队列和索引", "保存月度账户、配额流水与审计", TEAL,
              ["M4 9C4 1 33 1 33 9C33 17 4 17 4 9Z M4 9V28C4 36 33 36 33 28V9 M4 18C4 26 33 26 33 18"])
    component(1134, 536, "文件存储", "Shared storage", "上传原件与拆分、合并的文件", "识别过程中生成的页面图像", AMBER,
              ["M3 8H15L19 13H34V31H3Z M3 17H34"])
    for d, x, y, label in [
        ("M426 301H590", 509, 283, "HTTP 请求"),
        ("M968 301H1132", 1051, 283, "检查频率"),
        ("M780 394V534", 780, 474, "读写业务数据"),
        ("M968 353H1051V466H1322V534", 1185, 448, "存取原件"),
        ("M426 629H590", 509, 611, "领取与回写"),
        ("M238 722V782H1322V724", 780, 789, "读取原件 · 写入页图"),
    ]:
        path(d, MUTED, arrow=True)
        if d.startswith("M780") or y == 789:
            box(x-124, y-25, 248, 35)
        text(x, y, label, 19, MUTED, 500, "middle")
    box(50, 840, 1460, 171, "#f5f8fc", r=16)
    path("M780 865V987", LINE, 1.5)
    for x, color, title, a, b in [
        (81, BLUE, "入队事务", "文件占用、页数预留、任务和页记录一起提交。", "任一额度不足时回滚，避免留下无任务的预留。"),
        (819, TEAL, "终态事务", "按成功页数结算，释放其余预留，记录关闭标记。", "按任务编号检查关闭标记，防止重复扣减页数。"),
    ]:
        text(x, 888, title, 24, color, 700)
        text(x, 933, a, 21)
        text(x, 973, b, 21)


def read_schema():
    """Validate selected columns and obtain declared references without importing the app."""
    backend = ROOT / "pdf_system/backend"
    paths = [*backend.glob("models/*.py"), *backend.glob("modules/*/models.py"),
             ROOT / "pdf_ocr_module/ocr_service/db.py"]
    result = {}
    for src in paths:
        for cls in ast.parse(src.read_text(encoding="utf-8-sig")).body:
            if not isinstance(cls, ast.ClassDef):
                continue
            name = None
            pks, cols, refs = [], [], set()
            for node in cls.body:
                if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "__tablename__":
                    name = node.value.value
                if isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Call):
                    field = node.target.id
                    if getattr(node.value.func, "id", "") != "mapped_column":
                        continue
                    cols.append(field)
                    if any(k.arg == "primary_key" and ast.literal_eval(k.value) for k in node.value.keywords):
                        pks.append(field)
                    for item in node.value.args:
                        if isinstance(item, ast.Call) and getattr(item.func, "id", "") == "ForeignKey":
                            refs.add(item.args[0].value.split(".")[0])
            if name:
                result[name] = (pks, cols, refs)
    return result


def node(schema, col, row, name, title, fields, color):
    keys, cols, _ = schema[name]
    if set(fields) - set(cols):
        raise ValueError(f"Unknown column in {name}: {fields}")
    x, y = 50 + 542*col, 211 + 304*row
    box(x, y, 376, 200, edge=LINE)
    box(x+1, y+1, 374, 74, TINT[color], r=13)
    box(x+1, y+57, 374, 18, TINT[color], r=0)
    text(x+22, y+33, title, 23, color, 700)
    text(x+22, y+60, name, 19, color, 600, family=CODE)
    box(x+22, y+89, 40, 25, "#edf1f6", r=5)
    text(x+42, y+107, "PK", 16, INK, 700, "middle", CODE)
    text(x+74, y+108, ", ".join(keys), 19, INK, 600, family=CODE)
    lines = []
    for field in fields:
        if not lines or len(lines[-1]) + len(field) + 2 > 29:
            lines.append(field)
        else:
            lines[-1] += ", " + field
    if len(lines) > 2:
        raise ValueError(f"Too many fields for {name}")
    for i, line in enumerate(lines):
        text(x+22, y+145+i*31, line, 19, TEXT, family=CODE)


def edge(schema, start, end, d, left, right, cardinality, caption=None):
    foreign_key = start in schema[end][2] or end in schema[start][2]
    path(d, MUTED, 2, dash=not foreign_key)
    for (x, y), label in zip([left, right], cardinality):
        text(x, y, label, 18, INK, 600, "middle", CODE)
    if caption:
        x, y, label = caption
        box(x-79, y-22, 158, 30, r=4)
        text(x, y, label, 17, MUTED, 500, "middle")


def er_map(schema, title, index, desc, cards, links):
    begin(index, title, desc, 1142)
    for i, (table, label, cols, color) in enumerate(cards):
        node(schema, i % 3, i // 3, table, label, cols.split(), color)
    for i, j, counts, spec in links:
        a, b = cards[i][0], cards[j][0]
        x, y = 238 + 542*(i % 3), 311 + 304*(i // 3)
        if j == i + 1:
            geom = (f"M{x+189} {y}h164", (x+222, y-12), (x+317, y-12))
            if spec:
                geom += ((x+271, y+33, spec),)
        elif j == i + 3:
            geom = (f"M{x} {y+101}v102", (x+36, y+127), (x+36, y+188))
            if spec:
                geom += ((x, y+158, spec),)
        else:
            geom = spec
        edge(schema, a, b, *geom[:3], counts, *geom[3:])
    path("M50 1081h70", MUTED, 2)
    text(138, 1088, "模型声明外键", 20, MUTED)
    path("M343 1081h70", MUTED, 2, dash=True)
    text(431, 1088, "按业务键关联", 20, MUTED)
    text(1510, 1088, "PK  主键        0..1  至多一条        0..N  可有多条        1..N  至少一条", 19, MUTED, anchor="end")


def authorization(schema):
    er_map(schema, "账号、角色与文件授权", "02",
           "自定义角色限定允许的操作。对具体文件，再检查所有权、团队角色和有效的个人授权。",
           [
               ("rbac_roles", "自定义角色", "name permissions", BLUE),
               ("rbac_user_roles", "用户角色绑定", "", BLUE),
               ("users", "账号", "role disabled token_version", BLUE),
               ("teams", "团队", "name owner_id", TEAL),
               ("team_members", "团队成员", "role", TEAL),
               ("file_grants", "文件授权", "file_id user_id permissions expires_at", VIOLET),
               ("team_files", "文件所属团队", "team_id", TEAL),
               ("files", "文件", "owner_id size storage_key deleted_at", VIOLET),
               ("share_links", "分享链接", "file_id owner_id expires_at allow_download", VIOLET),
           ], [
               (0, 1, ("1", "0..N"), "绑定"),
               (1, 2, ("0..N", "1"), "归属"),
               (2, 4, ("1", "0..N"), ("M1207 412V463H780V514", (1177, 439), (820, 500), (989, 469, "加入团队"))),
               (2, 5, ("1", "0..N"), "受让人"),
               (3, 4, ("1", "0..N"), "成员"),
               (3, 6, ("1", "0..N"), "收纳文件"),
               (6, 7, ("0..1", "1"), "关联原件"),
               (5, 7, ("0..N", "1"), ("M1322 716V767H889V818", (1361, 743), (919, 804), (1105, 773, "指定文件"))),
               (7, 8, ("1", "0..N"), "链接"),
           ])
    save("permissions")


def accounting(schema):
    er_map(schema, "识别任务与配额账务", "03",
           "文件所有者承担页数。团队文件另外保留任务归属，任务或文件清除后，已结算的历史用量仍可追溯。",
           [
               ("users", "账号", "role disabled", BLUE),
               ("files", "文件", "owner_id size page_count storage_key", BLUE),
               ("ocr_files", "OCR 文件镜像", "owner_id generation active_job_id", BLUE),
               ("quota_accounts", "个人月度账户", "pages_reserved pages_used", TEAL),
               ("quota_ledger", "个人流水", "user_id month reason pages ref_id", TEAL),
               ("ocr_jobs", "识别任务", "file_id owner_id status options lease_until", VIOLET),
               ("teams", "团队", "owner_id name", TEAL),
               ("pool_reservations", "团队与成员用量", "team_id user_id month pages succeeded", TEAL),
               ("ocr_pages", "任务页", "job_id page_no status revision result", VIOLET),
           ], [
               (0, 1, ("1", "0..N"), "拥有"),
               (1, 2, ("1", "0..1"), "同一文件 ID"),
               (0, 3, ("1", "0..N"), "按月"),
               (2, 5, ("1", "0..N"), "发起识别"),
               (3, 4, ("1", "0..N"), "账号与月份"),
               (4, 5, ("0..N", "0..1"), "任务编号"),
               (5, 7, ("0..1", "0..1"), ("M1207 716V767H780V818", (1167, 743), (820, 804), (989, 773, "团队任务编号"))),
               (5, 8, ("1", "1..N"), "逐页处理"),
               (6, 7, ("1", "0..N"), "团队归属"),
           ])
    save("accounting")


if __name__ == "__main__":
    architecture()
    save("runtime")
    schema = read_schema()
    authorization(schema)
    accounting(schema)
