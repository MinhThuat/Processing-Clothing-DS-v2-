# Flat Studio — ảnh trang phục → mảnh rập phẳng (dòng lệnh)

Lấy các dòng cần gen trên Lark Base (view GEN) → gen mảnh rập → Claude chấm QA → up lại Base (cột Flat Pieces + Flat Note).
Chạy bằng dòng lệnh; có thêm trang hàng đợi LAN để gen lại từng đơn. Code nằm trong `studio/`.

## Pipeline
1. `dola-seed` (BytePlus ARK) nhìn ảnh: phân loại, crop, tả hình in từng mảnh.
2. Gen bằng `bin/codex-imagegen` (Codex CLI `codex exec`, tối đa 4 lệnh cùng lúc); lỗi → fallback OpenArt
   (Ideogram 4.5; ảnh 18+ → nano-banana-2). Mảnh gen lỗi 2 lần (codex từ chối) → bỏ trống, ghi "BỎ TRỐNG".
3. Cắt nền + ghép theo khuôn xưởng ở `assets/<loại>/`.
4. `claude -p` chấm QA (`judge.py`); FAIL → gen lại (trừ `--no-retry`).
5. Up Flat Pieces (4 file song song/dòng) + ghi Flat Note, báo bot Lark khi xong.

Sản phẩm không phải quần áo (giỏ, cốc, decor...) rẽ sang `nonclothing.py`: mỗi dòng 2 bản file in (phẳng + 3D).

## File (trong `studio/`)
| File | Việc |
|---|---|
| `batch.py` | Điều phối cả đợt: đọc Base, chia nhóm, gen, QA, up |
| `flat_pipeline.py` | Vision + gen mảnh, khuôn (`--pieces` / `--art`) |
| `judge.py` | Claude nhìn ảnh qua contact sheet: chọn ảnh, QA |
| `nonclothing.py` | Nhánh sản phẩm không phải quần áo |
| `lark_base.py` | Đọc/ghi Lark Base bằng `lark-cli` (profile `tool_ds`), tự khôi phục token khi Lark trả 429 |
| `batch_errors.py` | Phân loại lỗi: Quota (chờ 30' thử lại), Auth (dừng đợt), Step (ghi LỖI cho nhóm) |
| `queue_server.py` | Trang hàng đợi gen đơn qua LAN (cổng 8771) |
| `cron_gen.sh` | Lượt cron tối / chạy tay, chờ lock nếu batch khác đang chạy |
| `assets/<loại>/` | Khuôn xưởng; loại mới tự tải từ cột Flat Temp. Thay khuôn = chép đè, giữ tên file |

## Chạy
```bash
cd studio
./cron_gen.sh                                 # cron 21:00: batch.py tới hết, xong thì --fix-bad
./cron_gen.sh manual                          # chạy tay: gen 1 lần, QA FAIL không gen lại
python3 batch.py --date 2026-11-20            # mẫu theo Create Date (mặc định hôm nay)
python3 batch.py --regen <OrderID> --hint "..."   # gen lại toàn bộ đơn, thay file cũ
python3 batch.py --fix-fails <OrderID>        # chỉ gen lại mảnh _QAFAIL
python3 batch.py --dry-run --limit 1          # chạy thử, không ghi Base
python3 queue_server.py                       # hàng đợi LAN → http://<máy>:8771
python3 batch.py --help
```
Kiểm tra nhanh logic: `python3 <file>.py --selfcheck` với `batch`, `flat_pipeline`, `judge`,
`nonclothing`, `lark_base`, `batch_errors`, `queue_server`.

**Hàng đợi LAN:** dán mã đơn (mỗi dòng 1 mã) → chạy lần lượt `batch.py --regen <mã> --no-retry`, bấm dòng để xem log trực tiếp.
Không có đăng nhập → không mở cổng 8771 ra internet.

## Cần có
- `pip install -r studio/requirements.txt`; `codex`, `claude`, `lark-cli` (npm), `openart` (PATH hoặc `studio/bin/`).
- `studio/.env`: `ARK_API_KEY=...`, `LARK_WEBHOOK=...` (server Docker thêm `CLAUDE_CODE_OAUTH_TOKEN=...`).
- Đã đăng nhập codex, openart, lark-cli (profile `tool_ds`), claude.

Biến môi trường tuỳ chọn: `STUDIO_DATA` (thư mục dữ liệu), `FLAT_CODEX_WORKERS` (mặc định 4),
`FLAT_JUDGE_MODEL` (mặc định `sonnet`).

**Chạy trên server Ubuntu bằng Docker** (cách chính hiện nay, gồm đăng nhập từng CLI và cron): xem [`SERVER_SETUP.md`](SERVER_SETUP.md) (`Dockerfile`, `docker-compose.yml` ở thư mục gốc).

## Dữ liệu (không commit)
`flat_studio_data/` cạnh `studio/` (đổi bằng `STUDIO_DATA`):
- `batch/<ngày>/<nhóm>/`: mỗi đợt, `batch.log` chi tiết
- `queue/`: hàng đợi LAN + log từng đơn
- `cron_gen.log`: log mỗi lượt cron (quá 5MB thì xoay vòng)
- `batch.lock`: khoá chống chạy chồng (so PID, chỉ có tác dụng trong cùng một máy/container)

Thiết kế ban đầu: `docs/superpowers/specs/2026-10-15-batch-lark-flat-design.md`.
