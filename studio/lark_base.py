"""Đọc/ghi Lark Base bằng lark-cli (profile tool_ds, user token — không dùng bot).

Chỉ GHI 2 cột: Flat Pieces (đính kèm) và Flat Note (text).
Spec: docs/superpowers/specs/2026-10-15-batch-lark-flat-design.md
"""
import json, re, shutil, subprocess, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from batch_errors import AuthError, StepError


PROFILE = "tool_ds"
BASE = "NQMeb69ZRak4kfs40oQlMfySgXA"
TABLE = "tblG8Xk9KTGe4cYK"      # ORD_02 (thay ORD_01 tblZhM8uIGIzQ4fx từ 05/11; cùng field/view ID)
VIEW_NOFILE = "vewkIOvHVD"      # GEN (team tạo 16/10, thay view No File vewRdGQSXj): dòng cần gen của hôm nay
# Truy vấn kèm --filter-json (theo Order ID / ngày cũ): filter THAY filter của view -> view nào đọc được cũng quét
# cả bảng. 12/11: view "1. DS Order" vew0cgQ2cZ thành not_support với user tool_ds -> dùng luôn view GEN.
VIEW = VIEW_NOFILE
F_PIECES = "fldVzvTA9Q"         # Flat Pieces (attachment)
F_NOTE = "fldGVXw4ph"           # Flat Note (text)
N_LINKS = 20
FIELDS = (["SKU Design", "Color", "Create Date", "Check File", "Flat Pieces", "Flat Note", "Name Custom", "Gen", "Flat Temp"]
          + [f"Link {i}" for i in range(1, N_LINKS + 1)])
_MD = re.compile(r"\[[^\]]*\]\((https?://[^)\s]+)\)")
_URL = re.compile(r"https?://[^\s)\]]+")
# lỗi đăng nhập/cấu hình -> dừng đợt; tránh bắt nhầm chữ 'file_token' trong lỗi upload
# 'expired' đơn thuần dễ bắt nhầm (vd link ảnh/khuyến mãi "expired") -> chỉ bắt khi đi kèm 'token'
_AUTH = re.compile(r"user_access_token|access token|refresh token|need_user_authorization"
                   r"|auth login|unauthori|not_configured|invalid_client|token[^\"]{0,40}expired", re.I)


def clean_url(v):
    """'[url](url)' / url trần / None -> url hoặc ''."""
    v = v if isinstance(v, str) else " ".join(map(str, v or []))
    m = _MD.search(v)
    if m:
        return m.group(1)
    m = _URL.search(v)
    return m.group(0) if m else ""


def parse_row(raw):
    """1 dòng NDJSON của lark-cli -> dict gọn cho batch."""
    return {
        "record_id": raw["record_id"],
        "sku": (raw.get("SKU Design") or "").strip(),
        "color": (raw.get("Color") or "").strip(),
        "created": raw.get("Create Date") or "",
        "check_file": raw.get("Check File") or [],
        "links": [u for u in (clean_url(raw.get(f"Link {i}")) for i in range(1, N_LINKS + 1)) if u],
        "has_pieces": bool(raw.get("Flat Pieces")),
        "pieces": raw.get("Flat Pieces") or [],
        "note": (raw.get("Flat Note") or "").strip(),
        "custom": (raw.get("Name Custom") or "").strip(),
        "gen": "GEN" in (raw.get("Gen") or []),      # tag GEN -> làm trước
        "temps": raw.get("Flat Temp") or [],          # khuôn USER up (attachment) cho loại chưa có khuôn
    }


# lark-cli XOÁ file token khi Lark trả 429 lúc refresh (log server 07/12, 08/12: 2 lần 429 -> "no token in
# keychain"), dù refresh token chưa bị dùng (03/12: 429 rồi thử lại 200). Giữ 1 bản sao token sau mỗi lệnh OK;
# lỗi đăng nhập mà file token mất -> chép lại, chờ, thử thêm 1 lần.
_TOKDIR = Path.home() / ".local/share/lark-cli"
_TOKBAK = _TOKDIR / "bak"
RETRY_WAIT = 30


def _save_tokens():
    try:
        _TOKBAK.mkdir(exist_ok=True)
        for f in _TOKDIR.glob("cli_*_ou_*.enc"):
            shutil.copy2(f, _TOKBAK / f.name)
    except OSError:
        pass


def _restore_tokens():
    """Chép lại token bị lark-cli xoá. -> True nếu có file được chép lại."""
    lost = [b for b in _TOKBAK.glob("cli_*_ou_*.enc") if not (_TOKDIR / b.name).exists()]
    for b in lost:
        shutil.copy2(b, _TOKDIR / b.name)
    return bool(lost)


def _cli(args, timeout=300, cwd=None, _retry=True):
    """Chạy lark-cli, trả JSON stdout. Lỗi đăng nhập -> AuthError, lỗi khác -> StepError('lark')."""
    cmd = ["lark-cli", *map(str, args), "--profile", PROFILE, "--as", "user"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", cwd=cwd)
    except subprocess.TimeoutExpired:
        raise StepError("lark", f"lark-cli quá {timeout}s: {' '.join(map(str, args[:2]))}")
    m = re.search(r"\{.*\}", p.stdout or "", re.S)
    try:
        js = json.loads(m.group()) if m else {}
    except ValueError:
        js = {}
    if p.returncode == 0 and js.get("ok") is not False:
        _save_tokens()
        return js
    err = (json.dumps(js["error"], ensure_ascii=False) if js.get("error")
           else (p.stderr or p.stdout or "")[-400:])
    if _AUTH.search(err):
        if _retry and _restore_tokens():
            time.sleep(RETRY_WAIT)
            return _cli(args, timeout, cwd, _retry=False)
        raise AuthError(f"lark-cli: {err[:300]}")
    raise StepError("lark", err[:300])


def _read_ndjson(args):
    """Chạy lệnh đọc có --output ndjson -> (summary JSON, list dòng thô)."""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "rows.ndjson"
        js = _cli([*args, "--format", "ndjson", "--output", out, "--overwrite"])
        lines = out.read_text(encoding="utf-8").splitlines() if out.exists() else []
    return js, [json.loads(l) for l in lines if l.strip()]


def _query(day, today):
    """(view, filter|None) để lấy dòng cần làm của ngày `day`.
    Hôm nay -> view "No File" do team định nghĩa (tự lọc; gửi --filter-json sẽ THAY filter của view).
    Ngày cũ -> VIEW + chép lại 5 điều kiện của view "No File", 'Today' -> ngày đó."""
    if day == today:
        return VIEW_NOFILE, None
    return VIEW, {"logic": "and", "conditions": [
        ["Check File", "intersects", ["No File"]],
        ["DS Check-Done", "==", False],
        ["DS Status", "disjoint", ["Đang xác nhận", "Tạm ngưng", "Hủy bỏ"]],
        ["SS Status", "disjoint", ["Chờ xác nhận", "Hủy đơn"]],
        ["Create Date", "==", f"ExactDate({day})"]]}


def fetch_rows(day, today):
    """Dòng cần làm của ngày `day` (YYYY-MM-DD) theo điều kiện view "No File" (phân trang 2000/lần)."""
    view, filt = _query(day, today)
    rows, off = [], 0
    while True:
        args = ["base", "+record-list", "--base-token", BASE, "--table-id", TABLE, "--view-id", view,
                "--offset", off]
        if filt:
            args += ["--filter-json", json.dumps(filt, ensure_ascii=False)]
        for f in FIELDS:
            args += ["--field-id", f]
        js, raws = _read_ndjson(args)
        rows += [parse_row(r) for r in raws]
        if not js.get("has_more"):
            return rows
        off = js.get("next_offset") or off + len(raws)


def get_row(rid):
    """Đọc lại 1 dòng (ngay trước khi up)."""
    args = ["base", "+record-get", "--base-token", BASE, "--table-id", TABLE, "--record-id", rid]
    for f in FIELDS:
        args += ["--field-id", f]
    _, raws = _read_ndjson(args)
    if not raws:
        raise StepError("lark", f"không đọc được {rid}")
    return parse_row(raws[0])


def find_rows(key):
    """record_id ('rec...') hoặc Order ID -> các dòng khớp (Order ID có thể nhiều dòng/SKU)."""
    if key.startswith("rec"):
        return [get_row(key)]
    filt = {"logic": "and", "conditions": [["Order ID", "==", key]]}
    args = ["base", "+record-list", "--base-token", BASE, "--table-id", TABLE, "--view-id", VIEW,
            "--filter-json", json.dumps(filt)]
    for f in FIELDS:
        args += ["--field-id", f]
    _, raws = _read_ndjson(args)
    return [parse_row(r) for r in raws]


def _upload_args(rid, files):
    """lark-cli chỉ cho đọc file trong thư mục đang chạy / /tmp / ~/files -> chạy TẠI thư mục chứa
    các file (cùng 1 thư mục out/) và truyền tên file ngắn. -> (args, cwd)."""
    files = [Path(f) for f in files]
    cwd = files[0].parent
    assert all(f.parent == cwd for f in files), "mọi file up phải cùng 1 thư mục"
    args = ["base", "+record-upload-attachment", "--base-token", BASE, "--table-id", TABLE,
            "--record-id", rid, "--field-id", F_PIECES]
    for f in files:
        args += ["--file", f.name]
    return args, cwd


def download_files(rid, files, dst):
    """Tải attachment (dict file_token/name, vd cột Flat Temp) của dòng `rid` vào thư mục `dst` (lark-cli chỉ ghi
    được trong thư mục đang chạy -> chạy TẠI dst, tên file ngắn)."""
    dst.mkdir(parents=True, exist_ok=True)
    for f in files:
        _cli(["base", "+record-download-attachment", "--base-token", BASE, "--table-id", TABLE, "--record-id", rid,
              "--file-token", f["file_token"], "--output", Path(f["name"]).name, "--overwrite"], cwd=dst)
    return dst


UPLOAD_WORKERS = 4     # USER 23/11: up song song (append_attachments nối phía server -> không ghi đè nhau)


def upload_files(rid, files):
    """Up file vào Flat Pieces của 1 dòng (lark-cli nối thêm, không thay), MỖI FILE 1 LỆNH: bộ Hoodie+Jogger
    16 file/278MB dồn 1 lệnh vượt 900s (26/10, NTD081026A04 không lên Base). Chạy song song UPLOAD_WORKERS lệnh
    (thứ tự file trong ô không cố định). Lỗi 1 file -> các file khác up nốt rồi ném lỗi -> caller dọn file dở."""
    def one(f):
        args, cwd = _upload_args(rid, [f])
        try:
            _cli(args, timeout=900, cwd=str(cwd.resolve()))
        except StepError:       # Lark hay timeout tạm (request_timeout=3000ms, 27/10) -> thử lại 1 lần
            # timeout có thể xảy ra SAU khi file đã nối vào Base -> đối soát trước, tránh up trùng (codex 29/10)
            if Path(f).name not in {a.get("name") for a in get_row(rid)["pieces"]}:
                _cli(args, timeout=900, cwd=str(cwd.resolve()))
    with ThreadPoolExecutor(UPLOAD_WORKERS) as ex:
        futs = [ex.submit(one, f) for f in files]
    errs = [e for e in (f.exception() for f in futs) if e]
    if errs:    # AuthError ưu tiên (đợt phải dừng), không bị StepError của file khác che mất (codex 23/11)
        raise next((e for e in errs if isinstance(e, AuthError)), errs[0])


def remove_files(rid, tokens):
    """Gỡ file khỏi Flat Pieces (dọn khi up dở)."""
    args = ["base", "+record-remove-attachment", "--base-token", BASE, "--table-id", TABLE,
            "--record-id", rid, "--field-id", F_PIECES, "--yes"]
    for t in tokens:
        args += ["--file-token", t]
    _cli(args)


def write_notes(notes):
    """Ghi Flat Note: {record_id: text}; ≤200 dòng/lệnh, tuần tự (tránh lỗi 1254291)."""
    items = list(notes.items())
    for i in range(0, len(items), 200):
        body = {"update_records": {rid: {F_NOTE: text} for rid, text in items[i:i + 200]}}
        _cli(["base", "+record-batch-update", "--base-token", BASE, "--table-id", TABLE,
              "--json", json.dumps(body, ensure_ascii=False)])


def _selfcheck():
    u = "https://i.etsystatic.com/1/r/il/a/2/il_fullxfull.2_x.jpg"
    assert clean_url(f"[{u}]({u})") == u
    assert clean_url(u) == u
    assert clean_url(None) == "" and clean_url("") == "" and clean_url("không có link") == ""
    raw = {"record_id": "recA", "SKU Design": " HKH-Black-2D Hoodie-L-G1 ", "Color": None,
           "Create Date": "2026-04-13T11:22:20.000+07:00", "Check File": ["No File", "Urgent"],
           "Flat Pieces": [], "Flat Note": None, "Name Custom": None,
           "Link 1": f"[{u}]({u})", "Link 3": u}
    r = parse_row(raw)
    assert r["record_id"] == "recA" and r["sku"] == "HKH-Black-2D Hoodie-L-G1" and r["color"] == ""
    assert r["links"] == [u, u] and r["has_pieces"] is False and r["note"] == "" and r["custom"] == ""
    assert r["check_file"] == ["No File", "Urgent"]
    r2 = parse_row({**raw, "Flat Pieces": [{"file_token": "t1", "name": "a.png"}], "Flat Note": "SKIP: x",
                    "Name Custom": "  • Choose design: Men\n• Choose skin tone: S3  "})
    assert r2["has_pieces"] and r2["pieces"][0]["file_token"] == "t1" and r2["note"] == "SKIP: x"
    assert r2["custom"] == "• Choose design: Men\n• Choose skin tone: S3"
    assert len(FIELDS) == 9 + N_LINKS and r["temps"] == []
    assert parse_row({**raw, "Flat Temp": [{"file_token": "k", "name": "X_Front.jpg"}]})["temps"][0]["name"] == "X_Front.jpg"
    # _AUTH: chỉ bắt 'expired' đi kèm 'token' (tránh bắt nhầm link ảnh/khuyến mãi hết hạn)
    assert _AUTH.search("refresh token expired")
    assert _AUTH.search("token abc123 expired")
    assert not _AUTH.search("promotion offer expired at midnight")
    # hôm nay -> đọc view "No File" (view tự lọc, KHÔNG gửi filter vì --filter-json thay filter của view)
    assert _query("2026-10-16", "2026-10-16") == (VIEW_NOFILE, None)
    # ngày cũ -> VIEW + áp lại đủ 5 điều kiện của view "No File", đổi Today thành ngày đó
    v, f = _query("2026-10-15", "2026-10-16")
    assert v == VIEW and f["logic"] == "and" and len(f["conditions"]) == 5
    assert ["Create Date", "==", "ExactDate(2026-10-15)"] in f["conditions"]
    assert ["DS Check-Done", "==", False] in f["conditions"]
    # cột Gen (tag GEN) -> row["gen"]
    assert parse_row({**raw, "Gen": ["GEN"]})["gen"] is True and parse_row(raw)["gen"] is False
    # up: lark-cli chỉ đọc file trong thư mục đang chạy -> chạy TẠI thư mục chứa file, truyền tên ngắn
    a_, cwd_ = _upload_args("recA", [Path("/x/out/a_ao_truoc.png"), Path("/x/out/a_art.png")])
    assert cwd_ == Path("/x/out") and a_.count("--file") == 2
    assert "a_ao_truoc.png" in a_ and "a_art.png" in a_ and not any("/x/out/" in str(v) for v in a_)
    # token bị lark-cli xoá (429 lúc refresh) -> chép lại từ bản sao; còn nguyên thì không đụng
    import tempfile as _tf
    g = globals(); saved_dirs = g["_TOKDIR"], g["_TOKBAK"]
    with _tf.TemporaryDirectory() as td:
        g["_TOKDIR"] = Path(td); g["_TOKBAK"] = Path(td) / "bak"
        tok = Path(td) / "cli_a_ou_b.enc"; tok.write_text("v1")
        _save_tokens(); assert (Path(td) / "bak" / tok.name).read_text() == "v1"
        assert _restore_tokens() is False
        tok.unlink(); assert _restore_tokens() is True and tok.read_text() == "v1"
    g["_TOKDIR"], g["_TOKBAK"] = saved_dirs
    # up song song: 1 file lỗi -> thử lại 1 lần, file khác vẫn up hết, rồi mới ném lỗi
    import threading
    g, seen, mu = globals(), [], threading.Lock()
    saved = g["_cli"], g["get_row"]
    def fake(args, timeout=300, cwd=None):
        name = args[args.index("--file") + 1]
        with mu:
            seen.append(name)
        if name == "bad.png":
            raise StepError("lark", "boom")
    g["_cli"], g["get_row"] = fake, lambda rid: {"pieces": []}
    try:
        upload_files("recA", [Path(f"/x/out/{n}") for n in ("a.png", "bad.png", "c.png")])
        raise AssertionError("upload_files phải ném lỗi")
    except StepError:
        assert seen.count("bad.png") == 2 and {"a.png", "c.png"} <= set(seen)
    # file trước lỗi thường, file sau hết đăng nhập -> phải ném AuthError
    def fake2(args, timeout=300, cwd=None):
        name = args[args.index("--file") + 1]
        raise (AuthError("expired") if name == "z.png" else StepError("lark", "boom"))
    g["_cli"], g["get_row"] = fake2, lambda rid: {"pieces": []}
    try:
        upload_files("recA", [Path(f"/x/out/{n}") for n in ("a.png", "z.png")])
        raise AssertionError("upload_files phải ném lỗi")
    except AuthError:
        pass
    finally:
        g["_cli"], g["get_row"] = saved
    print("lark_base selfcheck OK")


if __name__ == "__main__":
    _selfcheck()
