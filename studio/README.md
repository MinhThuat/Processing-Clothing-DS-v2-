# Flat Studio — ảnh trang phục → mảnh rập phẳng (dòng lệnh)

Lấy mẫu GEN chưa làm trên Lark Base → gen mảnh rập → QA → up lại Base. Chạy bằng dòng lệnh, không giao diện.

## Pipeline
`dola-seed` (ARK vision) nhìn + crop → `codex-imagegen` (codex) gen, lỗi → fallback OpenArt
(Ideogram 4.5; ảnh 18+ → nano-banana-2) → cắt nền + ghép → `claude -p` chấm QA. Xem `flat_pipeline.py`, `batch.py`.

## Chạy
```bash
./cron_gen.sh              # cron tối: batch.py tới hết, xong thì --fix-bad
./cron_gen.sh manual       # chạy tay: gen 1 lần, QA FAIL không gen lại
python3 batch.py --date 2026-11-20
python3 batch.py --regen <OrderID> --hint "..."
python3 batch.py --help
```

## Cần có
- `pip install -r requirements.txt`; `codex`, `claude`, `lark-cli` (npm), `openart` (PATH hoặc `bin/`).
- `.env` cạnh file này: `ARK_API_KEY=...`, `LARK_WEBHOOK=...` (server Docker thêm `CLAUDE_CODE_OAUTH_TOKEN=...`).
- Đã đăng nhập codex, openart, lark-cli (profile `tool_ds`), claude.

Chạy trên server bằng Docker: xem `../SERVER_SETUP.md`.
Hàng đợi gen đơn qua LAN (dán mã đơn, xem log trực tiếp): `python3 queue_server.py` → http://<máy>:8771.

## Dữ liệu (ngoài folder studio)
`../flat_studio_data/` (đổi bằng biến `STUDIO_DATA`):
- `batch/<ngày>/<nhóm>/` — mỗi đợt, `batch.log` chi tiết
- `cron_gen.log` — log mỗi lượt cron
