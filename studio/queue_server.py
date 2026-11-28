"""Hàng đợi gen đơn qua LAN: máy khác mở http://<server>:8771, dán mã đơn (mỗi dòng 1 mã) ->
chạy lần lượt từ trên xuống `batch.py --regen <mã> --no-retry`, log từng đơn xem trực tiếp.

    python3 queue_server.py [--port 8771]
    python3 queue_server.py --selfcheck

Hàng đợi lưu ở flat_studio_data/queue/jobs.json (khởi động lại không mất), log mỗi đơn queue/<job>.log.
Cron/batch khác đang giữ batch.lock -> đơn chờ 60s rồi thử lại; cron_gen.sh đang chờ lượt (batch.wait)
-> hàng đợi nhường, không nhận đơn mới. Cron phải chạy CÙNG container (xem docker-compose.yml) vì lock so PID.
"""
import argparse, asyncio, json, os, re, subprocess, sys, time
from pathlib import Path
from aiohttp import web

ROOT = Path(__file__).resolve().parent
DATA = Path(os.getenv("STUDIO_DATA", ROOT.parent / "flat_studio_data")).expanduser()
QDIR = DATA / "queue"
JOBS_FILE = QDIR / "jobs.json"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,40}$")
LOCKED = "Đang có batch khác chạy"
NOISE = re.compile(r'^\s+\{"type"|^\s*Reading additional input|codex_core::')   # json thô của codex
SHOW = 300                                     # số job gần nhất trả về trang

jobs, wake, active = [], asyncio.Event(), {}     # active["p"] = tiến trình batch đang chạy


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def save():
    tmp = JOBS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(jobs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(JOBS_FILE)


def load():
    QDIR.mkdir(parents=True, exist_ok=True)
    if JOBS_FILE.exists():
        jobs[:] = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
    for j in jobs:                              # server tắt giữa chừng -> chạy lại đơn đó
        if j["status"] == "running":
            j.update(status="queued", note="chạy lại sau khi server khởi động lại")


def parse_orders(text):
    """Dòng -> (mã hợp lệ theo thứ tự, mã sai). Bỏ dòng trống, trùng trong cùng lần gửi giữ lần đầu."""
    ok, bad = [], []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        (ok if ID_RE.match(s) else bad).append(s)
    return list(dict.fromkeys(ok)), bad


def classify(rc, text):
    """Kết quả 1 lần chạy regen từ exit code + log. batch.py bắt lỗi nhóm / hết đăng nhập / hạn mức mà vẫn
    exit 0 -> phải so số dòng đã regen với số dòng up xong, và soi dòng lỗi/dừng."""
    if rc != 0 or re.search(r"\]\[(lỗi|crash)\s*\]|\]\[done\s*\] dừng|không có link ảnh", text):
        return "loi"
    rows = set(re.findall(r"\]\[regen\s*\] \S+ (rec\w+) · ", text))
    ups = set(re.findall(r"\]\[up\s*\] (rec\w+) ✓", text))
    if not rows or rows - ups:
        return "loi"                            # không thấy đơn / không có link / có dòng chưa up được
    if re.search(r"\]\[(qa|nc)\s*\] .*✗", text):
        return "qafail"
    return "ok"


def _cron_waiting():
    """Mỗi cron_gen.sh đang chờ/chạy ghi PID vào batch.wait.<pid>; cờ nào PID không còn là cron_gen.sh
    (container restart, script bị kill không kịp xoá) thì bỏ qua."""
    for w in DATA.glob("batch.wait.*"):
        try:
            pid = int(w.read_text().strip() or 0)
            if pid > 0 and b"cron_gen.sh" in Path(f"/proc/{pid}/cmdline").read_bytes():
                return True
        except (OSError, ValueError):
            pass
    return False


async def run_job(job):
    logp = QDIR / f"{job['id']}.log"
    start = logp.stat().st_size if logp.exists() else 0
    with open(logp, "ab") as f:
        f.write(f"{chr(10) if start else ''}===== {now()} regen {job['order']} =====\n".encode())
        f.flush()
        p = await asyncio.create_subprocess_exec(
            sys.executable, "-u", "batch.py", "--regen", job["order"], "--no-retry",
            cwd=str(ROOT), stdout=f, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", "FLAT_ECHO_PIPE": "1"})   # log pipeline hiện dần
        active["p"] = p
        try:
            rc = await p.wait()
        finally:
            active.pop("p", None)
    with open(logp, "rb") as f:
        f.seek(start)
        return rc, f.read().decode("utf-8", "replace")


async def worker():
    while True:
        if _cron_waiting():                     # cron tối đang chờ lượt -> nhường, không nhận đơn mới
            await asyncio.sleep(30)
            continue
        job = next((j for j in jobs if j["status"] == "queued"), None)
        if not job:
            wake.clear()
            await wake.wait()
            continue
        job.update(status="running", started=now(), note="")
        save()
        try:
            rc, text = await run_job(job)
        except Exception as e:                  # không chạy được batch.py: ghi lỗi, sang đơn sau
            rc, text = -1, f"{e!r}"
        if active.get("stopping"):              # server đang tắt: giữ 'running' -> khởi động lại sẽ chạy lại
            return
        if LOCKED in text[-600:]:               # cron / batch khác đang chạy -> giữ chỗ, thử lại sau
            job.update(status="queued", note="đợi batch khác chạy xong, thử lại sau 60 giây")
            save()
            await asyncio.sleep(60)
            continue
        job.update(status=classify(rc, text), ended=now())
        save()


# ---------- HTTP ----------
async def h_index(_):
    return web.Response(text=PAGE, content_type="text/html")


async def h_jobs(_):
    """Mọi đơn đang chờ/đang chạy + SHOW đơn xong gần nhất (giữ thứ tự hàng đợi)."""
    done = [j for j in jobs if j["status"] not in ("queued", "running")][-SHOW:]
    keep = {id(j) for j in done}
    return web.json_response([j for j in jobs if id(j) in keep or j["status"] in ("queued", "running")])


async def h_add(req):
    body = await req.json()
    orders, bad = parse_orders(str(body.get("text", "")))
    active = {j["order"] for j in jobs if j["status"] in ("queued", "running")}
    added, dup = [], []
    for o in orders:
        if o in active:
            dup.append(o)
            continue
        jid = f"{time.strftime('%Y%m%d-%H%M%S')}-{len(jobs) + 1}"
        jobs.append({"id": jid, "order": o, "status": "queued", "added": now(), "started": "", "ended": "", "note": ""})
        added.append(o)
    if added:
        save()
        wake.set()
    return web.json_response({"added": added, "duplicate": dup, "invalid": bad})


async def h_cancel(req):
    j = next((j for j in jobs if j["id"] == req.match_info["id"]), None)
    if not j or j["status"] != "queued":
        return web.json_response({"error": "Chỉ huỷ được đơn đang chờ."}, status=400)
    j.update(status="huy", ended=now())
    save()
    return web.json_response(j)


async def h_log(req):
    jid = req.match_info["id"]
    if not re.fullmatch(r"[0-9-]+", jid):
        raise web.HTTPNotFound()
    logp = QDIR / f"{jid}.log"
    pos = int(req.query.get("from", 0) or 0)
    if not logp.exists():
        return web.json_response({"text": "", "next": 0})
    with open(logp, "rb") as f:
        f.seek(pos)
        chunk = f.read(512 * 1024)
    cut = chunk.rfind(b"\n") + 1                # chỉ trả tới hết dòng cuối, phần dở đọc lượt sau
    lines = chunk[:cut].decode("utf-8", "replace").splitlines()
    text = "\n".join(l for l in lines if not NOISE.search(l))
    return web.json_response({"text": text + ("\n" if text else ""), "next": pos + cut})


def clear_stale_lock():
    """Lock do container cũ để lại (PID của container khác/đã chết): PID đó trong container này không phải
    batch.py -> gỡ, kẻo đơn đợi mãi hoặc batch báo 'Lock đã thuộc tiến trình này'."""
    lock = DATA / "batch.lock"
    try:
        pid = int(lock.read_text().strip() or 0)
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes() if pid else b""
    except (OSError, ValueError):
        cmd = b""
    if lock.exists() and b"batch.py" not in cmd:
        lock.unlink(missing_ok=True)


async def on_cleanup(app):
    """docker stop / restart: SIGTERM cho batch đang chạy (batch coi như Ctrl+C: diệt tiến trình con, gỡ lock)
    rồi đợi nó thoát; đơn đó vẫn 'running' trong jobs.json -> lần khởi động sau chạy lại."""
    active["stopping"] = True
    p = active.get("p")
    if p and p.returncode is None:
        p.terminate()
        try:
            await asyncio.wait_for(p.wait(), 45)
        except asyncio.TimeoutError:
            p.kill()
    app["worker"].cancel()


async def on_start(app):
    clear_stale_lock()
    app["worker"] = asyncio.create_task(worker())
    if any(j["status"] == "queued" for j in jobs):
        wake.set()


def make_app():
    load()
    app = web.Application()
    app.add_routes([web.get("/", h_index), web.get("/api/jobs", h_jobs), web.post("/api/jobs", h_add),
                    web.post("/api/jobs/{id}/cancel", h_cancel), web.get("/api/log/{id}", h_log)])
    app.on_startup.append(on_start)
    app.on_cleanup.append(on_cleanup)
    return app


def _selfcheck():
    ok, bad = parse_orders(" 4252530470\n\n4252530471\n4252530470\nabc def\nNTN152610A11\n")
    assert ok == ["4252530470", "4252530471", "NTN152610A11"] and bad == ["abc def"], (ok, bad)
    reg = "[13:25:15][regen ] 4252530470 recA · NTN-Kid Sweater\n"
    up = "[13:35:12][up    ] recA ✓ thay 10 file (gỡ 0 cũ)\n"
    assert classify(0, reg + up) == "ok"
    assert classify(0, reg + "[13:27:31][qa    ] ao_sau:✗6 art:✓8\n" + up) == "qafail"
    assert classify(0, reg + "[12:11:19][nc    ] recA ski lần 1: ✗3\n" + up) == "qafail"
    assert classify(0, reg + "[13:25:16][regen ] 4252530470 recB · NTN-Kid Sweater\n" + up) == "loi"   # 1/2 dòng
    assert classify(0, reg + up + "[13:36:00][done  ] dừng: AuthError('lark')\n") == "loi"
    assert classify(0, reg + "[13:26:00][lỗi   ] unassigned\n" + up) == "loi"
    assert classify(0, "[12:05:15][start ] regen=['x']\n") == "loi"                                # không thấy đơn
    assert classify(1, reg + up) == "loi"
    assert classify(0, reg + up + "[13:25:16][regen ] 4252530470 recB: không có link ảnh -> bỏ qua\n") == "loi"
    # _cron_waiting: cờ trỏ PID chính mình (không phải cron_gen.sh) / cờ hỏng -> False
    import tempfile
    global DATA
    DATA = Path(tempfile.mkdtemp()); (DATA / "batch.wait.1").write_text(str(os.getpid()))
    assert _cron_waiting() is False
    (DATA / "batch.wait.2").write_text("abc"); assert _cron_waiting() is False
    assert NOISE.search('  {"type":"turn.started"}') and not NOISE.search("[13:25:14][start ] x")
    print("queue selfcheck OK")


PAGE = r"""<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Hàng đợi gen đơn</title>
<style>
:root{
  --bg:#f6f5f1; --panel:#fffefb; --ink:#1d2430; --muted:#5d6573; --line:#e3e0d7; --soft:#efede6;
  --accent:#23477a; --accent-ink:#fff; --focus:#3f74c2;
  --run:#1f5fae; --run-bg:#e6effa; --ok:#1e7a46; --ok-bg:#e5f3ea; --warn:#8a5a00; --warn-bg:#fbf0d9;
  --err:#b3261e; --err-bg:#fbe7e5; --idle:#5d6573; --idle-bg:#ecebe6;
  --log-bg:#151a22; --log-ink:#d7dde6; --log-dim:#8792a3;
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;
}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
::selection{background:#cfdcf0;color:var(--ink)}
:focus-visible{outline:2px solid var(--focus);outline-offset:2px;border-radius:4px}
header{display:flex;align-items:baseline;gap:16px;flex-wrap:wrap;padding:18px 24px 14px;border-bottom:1px solid var(--line);background:var(--panel)}
h1{font-size:19px;margin:0;letter-spacing:-.01em}
header .sub{color:var(--muted);font-size:14px}
main{display:grid;grid-template-columns:minmax(360px,500px) 1fr;gap:20px;padding:20px 24px;align-items:start}
section{background:var(--panel);border:1px solid var(--line);border-radius:10px}
h2{font-size:15px;margin:0 0 10px}
.add{padding:16px}
textarea{width:100%;min-height:150px;resize:vertical;padding:10px 12px;border:1px solid var(--line);border-radius:8px;
  font:14px/1.6 var(--mono);color:var(--ink);background:#fff;caret-color:var(--accent)}
textarea::placeholder{color:#7b8290}
textarea:focus{border-color:var(--focus);outline:none;box-shadow:0 0 0 3px #3f74c233}
.row{display:flex;align-items:center;gap:12px;margin-top:10px;flex-wrap:wrap}
button{font:inherit;border:0;border-radius:8px;cursor:pointer}
.primary{background:var(--accent);color:var(--accent-ink);padding:9px 16px;font-weight:600}
.primary:hover{background:#1b3961}
.primary:disabled{opacity:.55;cursor:default}
.hint{color:var(--muted);font-size:13px}
.msg{font-size:14px;margin-top:10px;min-height:1.5em}
.msg.err{color:var(--err)}
.queue{margin-top:20px;overflow:hidden}
.queue h2{padding:14px 16px 0}
.counts{color:var(--muted);font-size:13px;padding:0 16px 10px;font-variant-numeric:tabular-nums}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th{font-size:12px;font-weight:600;color:var(--muted);text-align:left;padding:8px 12px;border-top:1px solid var(--line);border-bottom:1px solid var(--line);background:var(--soft)}
td{padding:9px 12px;border-bottom:1px solid var(--line);font-size:14px;vertical-align:middle}
tbody tr{cursor:pointer}
tbody tr:hover{background:#f7f5ef}
tbody tr.sel{background:#edf2f9}
td.order{font-family:var(--mono);font-size:13.5px}
td.time{color:var(--muted);font-size:13px;white-space:nowrap}
td.act{text-align:right;white-space:nowrap;padding-left:0}
.pill{display:inline-flex;align-items:center;gap:6px;padding:2px 9px 2px 8px;border-radius:999px;font-size:12.5px;font-weight:600;white-space:nowrap}
.pill svg{width:8px;height:8px}
.s-queued{color:var(--idle);background:var(--idle-bg)} .s-running{color:var(--run);background:var(--run-bg)}
.s-ok{color:var(--ok);background:var(--ok-bg)} .s-qafail{color:var(--warn);background:var(--warn-bg)}
.s-loi{color:var(--err);background:var(--err-bg)} .s-huy{color:var(--idle);background:transparent;border:1px solid var(--line)}
.s-running svg{animation:pulse 1.2s ease-out infinite}
@keyframes pulse{0%{opacity:1}100%{opacity:.25}}
.note{display:block;color:var(--muted);font-size:12px;margin-top:2px}
.link{background:none;color:var(--accent);padding:2px 4px;font-size:13px;text-decoration:underline;text-underline-offset:3px}
.empty{padding:22px 16px;color:var(--muted);font-size:14px}
.log{position:sticky;top:20px;display:flex;flex-direction:column;height:calc(100vh - 110px);min-height:420px;overflow:hidden;background:var(--log-bg);border-color:#0d1117}
.log-head{display:flex;align-items:center;gap:6px 12px;flex-wrap:wrap;padding:12px 16px;border-bottom:1px solid #263041;color:var(--log-ink)}
.log-head strong{font-size:14px}
.log-head strong.mono{font-family:var(--mono)}
.log-head .hint{color:var(--log-dim)}
.log-head label{margin-left:auto;color:var(--log-dim);font-size:13px;display:flex;gap:6px;align-items:center;cursor:pointer}
pre{flex:1;margin:0;padding:12px 16px;overflow:auto;font:12.5px/1.6 var(--mono);color:var(--log-ink);white-space:pre-wrap;word-break:break-word}
pre .qa-bad{color:#f2b36b} pre .qa-up{color:#7fd1a0} pre .err{color:#ff8a80} pre .grp{color:#9cc3ff;font-weight:600}
pre::selection,pre *::selection{background:#34507a}
pre::-webkit-scrollbar,textarea::-webkit-scrollbar{width:10px}
pre::-webkit-scrollbar-thumb{background:#323c4d;border-radius:5px}
textarea::-webkit-scrollbar-thumb{background:#d8d4c8;border-radius:5px}
pre{scrollbar-color:#323c4d transparent}
@media (max-width:900px){
  main{grid-template-columns:1fr;padding:16px}
  header{padding:14px 16px}
  .log{position:static;height:70vh}
  .log-head .hint{order:3;flex-basis:100%}
  td.time.start{display:none} th.start{display:none}
}
@media (prefers-reduced-motion:reduce){.s-running svg{animation:none}}
</style>
</head>
<body>
<header>
  <h1>Hàng đợi gen đơn</h1>
  <span class="sub">Chạy lần lượt từ trên xuống · gen lại toàn bộ đơn, không gen lại mảnh QA FAIL · file thay thẳng trên Lark Base</span>
</header>
<main>
  <div>
    <section class="add">
      <h2><label for="orders">Mã đơn, mỗi dòng 1 mã</label></h2>
      <textarea id="orders" spellcheck="false" placeholder="4252530470&#10;4252530471&#10;4252530472"></textarea>
      <div class="row">
        <button class="primary" id="send">Thêm vào hàng đợi</button>
        <span class="hint">Ctrl + Enter để gửi</span>
      </div>
      <div class="msg" id="msg" role="status"></div>
    </section>
    <section class="queue">
      <h2>Hàng đợi</h2>
      <div class="counts" id="counts"></div>
      <table>
        <thead><tr><th>Mã đơn</th><th>Trạng thái</th><th class="start">Thêm lúc</th><th>Chạy</th><th></th></tr></thead>
        <tbody id="rows"></tbody>
      </table>
      <div class="empty" id="empty" hidden>Chưa có đơn nào. Dán mã đơn ở trên rồi bấm Thêm vào hàng đợi.</div>
    </section>
  </div>
  <section class="log" aria-label="Log đơn đang xem">
    <div class="log-head">
      <strong id="log-title">Chưa chọn đơn</strong>
      <span class="hint" id="log-state">Bấm vào 1 dòng trong hàng đợi để xem log</span>
      <label><input type="checkbox" id="follow" checked> Tự cuộn</label>
    </div>
    <pre id="log"></pre>
  </section>
</main>
<script>
const $ = id => document.getElementById(id);
const LABEL = {queued:"Đang chờ", running:"Đang chạy", ok:"Xong", qafail:"Xong · QA FAIL", loi:"Lỗi", huy:"Đã huỷ"};
const DOT = '<svg viewBox="0 0 8 8" aria-hidden="true"><circle cx="4" cy="4" r="4" fill="currentColor"/></svg>';
let jobs = [], sel = null, logPos = 0, autoPicked = false;

function dur(j){
  if (!j.started) return "";
  const a = new Date(j.started.replace(" ","T")), b = j.ended ? new Date(j.ended.replace(" ","T")) : new Date();
  const s = Math.max(0, Math.round((b - a) / 1000));
  return s < 60 ? s + " giây" : Math.floor(s/60) + " phút " + String(s%60).padStart(2,"0");
}
function cell(tr, text, cls){ const td = tr.insertCell(); td.textContent = text; if (cls) td.className = cls; return td; }

function render(){
  const rows = $("rows"); rows.textContent = "";
  const c = {queued:0, running:0, done:0};
  [...jobs].reverse().forEach(j => {
    if (j.status === "queued") c.queued++; else if (j.status === "running") c.running++; else if (j.status !== "huy") c.done++;
    const tr = rows.insertRow(); tr.tabIndex = 0;
    if (j.id === sel) tr.className = "sel";
    tr.onclick = () => pick(j.id);
    tr.onkeydown = e => { if (e.key === "Enter") pick(j.id); };
    cell(tr, j.order, "order");
    const st = tr.insertCell();
    st.innerHTML = `<span class="pill s-${j.status}">${DOT}${LABEL[j.status] || j.status}</span>`;
    if (j.note) { const n = document.createElement("span"); n.className = "note"; n.textContent = j.note; st.appendChild(n); }
    cell(tr, j.added.slice(5, 16), "time start");
    cell(tr, dur(j), "time");
    const act = tr.insertCell(); act.className = "act";
    if (j.status === "queued") {
      const b = document.createElement("button"); b.className = "link"; b.textContent = "Huỷ";
      b.onclick = e => { e.stopPropagation(); cancel(j.id); }; act.appendChild(b);
    }
  });
  $("empty").hidden = jobs.length > 0;
  $("counts").textContent = jobs.length ? `${c.running} đang chạy · ${c.queued} đang chờ · ${c.done} đã xong` : "";
  const cur = jobs.find(j => j.id === sel);
  if (cur) $("log-state").textContent = LABEL[cur.status] + (cur.started ? " · " + dur(cur) : "");
}

async function loadJobs(){
  try {
    jobs = await (await fetch("api/jobs")).json();
    if (!autoPicked && jobs.length) {           // mở trang: tự xem đơn đang chạy, không có thì đơn mới nhất
      autoPicked = true;
      pick((jobs.find(j => j.status === "running") || jobs[jobs.length - 1]).id);
    }
    render();
  } catch (e) { $("counts").textContent = "Mất kết nối tới server, đang thử lại…"; }
}

function paint(text){
  const frag = document.createDocumentFragment();
  for (const line of text.split("\n")) {
    if (!line) { frag.append("\n"); continue; }
    const s = document.createElement("span");
    if (/\]\[group/.test(line) || /^=====/.test(line)) s.className = "grp";
    else if (/✗/.test(line)) s.className = "qa-bad";
    else if (/\]\[up\s*\].*✓/.test(line)) s.className = "qa-up";
    else if (/lỗi|Traceback|Error|dừng/i.test(line)) s.className = "err";
    s.textContent = line + "\n"; frag.append(s);
  }
  return frag;
}

async function loadLog(){
  if (!sel) return;
  const id = sel;
  try {
    const r = await (await fetch(`api/log/${id}?from=${logPos}`)).json();
    if (id !== sel) return;
    logPos = r.next;
    if (r.text) {
      const pre = $("log"); pre.append(paint(r.text));
      if ($("follow").checked) pre.scrollTop = pre.scrollHeight;
    }
  } catch (e) {}
}

function pick(id){
  sel = id; logPos = 0; $("log").textContent = "";
  const j = jobs.find(x => x.id === id);
  $("log-title").textContent = j ? j.order : id; $("log-title").className = "mono";
  if (j && j.status === "queued") $("log").textContent = "Đơn đang chờ tới lượt. Log sẽ hiện khi bắt đầu chạy.\n";
  render(); loadLog();
}

async function cancel(id){
  const r = await fetch(`api/jobs/${id}/cancel`, {method:"POST"});
  if (!r.ok) { const e = await r.json(); show(e.error || "Không huỷ được.", true); }
  loadJobs();
}

function show(t, err){ const m = $("msg"); m.textContent = t; m.className = "msg" + (err ? " err" : ""); }

async function send(){
  const text = $("orders").value;
  if (!text.trim()) { show("Chưa nhập mã đơn nào.", true); return; }
  $("send").disabled = true;
  try {
    const r = await (await fetch("api/jobs", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({text})})).json();
    const parts = [];
    if (r.added.length) parts.push(`Đã thêm ${r.added.length} đơn.`);
    if (r.duplicate.length) parts.push(`Bỏ qua ${r.duplicate.length} đơn đã có trong hàng đợi: ${r.duplicate.join(", ")}.`);
    if (r.invalid.length) parts.push(`Mã không hợp lệ (chỉ chữ, số, - và _): ${r.invalid.join(", ")}.`);
    show(parts.join(" "), !r.added.length);
    if (r.added.length) $("orders").value = r.invalid.join("\n");
    loadJobs();
  } catch (e) { show("Không gửi được tới server. Kiểm tra mạng rồi thử lại.", true); }
  finally { $("send").disabled = false; }
}

$("send").onclick = send;
$("orders").addEventListener("keydown", e => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send(); });
loadJobs();
setInterval(loadJobs, 3000);
setInterval(loadLog, 1500);
</script>
</body>
</html>
"""

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8771)
    ap.add_argument("--selfcheck", action="store_true")
    a = ap.parse_args()
    if a.selfcheck:
        _selfcheck()
    else:
        print(f"Hàng đợi gen đơn: http://0.0.0.0:{a.port}")
        web.run_app(make_app(), host="0.0.0.0", port=a.port, print=None)
