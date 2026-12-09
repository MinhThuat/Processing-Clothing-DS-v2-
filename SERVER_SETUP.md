# Flat Studio trên server Ubuntu (Docker, chỉ dòng lệnh)

Server: `thuat@192.168.1.95` (Ubuntu 24.04, x86_64, Docker 29 + Compose 2.40, user `thuat` uid 1000, nhóm `docker`).
Thư mục trên server: `~/flat-studio` (đổi tuỳ ý, các lệnh dưới đều chạy trong thư mục này).

Container chỉ chạy `cron_gen.sh` / `batch.py`, không mở cổng, không web.
Đăng nhập lưu ở `auth/` + `studio/.env` trên server, mount vào container → **đổi tài khoản không cần build lại image**.

## 1. Lấy code + build

Repo public: `https://github.com/MinhThuat/Processing-Clothing-DS-v2-` (không chứa `.env`, `auth/`, data).

Trên server:
```bash
git clone https://github.com/MinhThuat/Processing-Clothing-DS-v2-.git ~/flat-studio
cd ~/flat-studio
mkdir -p flat_studio_data auth/{codex,openart,lark-cli,lark-cli-data}
```
Từ máy nhà, chép `.env` (ARK_API_KEY, LARK_WEBHOOK):
```bash
scp studio/.env thuat@192.168.1.95:~/flat-studio/studio/.env
```
Trên server:
```bash
docker compose build          # ~10 phút lần đầu
```
Cập nhật code về sau: `git pull && docker compose build && docker compose up -d queue`.

## 2. Đăng nhập từng CLI

| CLI | Dùng cho | Cách | Đổi tài khoản / hết hạn |
|---|---|---|---|
| codex | gen chính | đăng nhập **thẳng trên server** (device code) | chạy lại lệnh login |
| openart | gen dự phòng | đăng nhập ở máy nhà → `scp` file | login lại ở máy nhà → `scp` đè |
| claude | QA (`claude -p`) | token `setup-token` trong `studio/.env` | tạo token mới → thay dòng trong `.env` |
| lark-cli | đọc/ghi Lark Base | copy cấu hình app + `auth login` trên server | chạy lại `auth login` trên server |

### codex — trên server, KHÔNG copy auth.json
```bash
docker compose run --rm studio codex login --device-auth
```
In URL + mã → mở URL ở trình duyệt máy bất kỳ, nhập mã. Đổi tài khoản: chạy lại.

Không copy `~/.codex/auth.json` từ máy nhà: codex tự refresh token và ghi đè file, 2 máy dùng chung
1 bản sẽ thay nhau bị đăng xuất. Server phải có phiên riêng.

### openart — login ở máy nhà, copy lên
`openart login` nhận kết quả qua `localhost` của máy chạy lệnh → server không trình duyệt không login được.
```bash
# máy nhà
./studio/bin/openart login
scp ~/.openart/cli-credentials.json thuat@192.168.1.95:~/flat-studio/auth/openart/
# server: kiểm tra (in email + credit)
docker compose run --rm studio openart account
```

### claude — token, không mount ~/.claude
```bash
# máy nhà (mở trình duyệt), in ra sk-ant-oat01-...  — hạn 1 năm, tính vào gói Claude, không tính tiền API
claude setup-token
# server: thêm vào studio/.env
echo 'CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-...' >> ~/flat-studio/studio/.env
docker compose run --rm studio claude -p "ok?" --model sonnet
```
Token không tự refresh → dùng chung với máy nhà được. Hết hạn: tạo token mới, thay dòng trong `.env`.

### lark-cli — copy cấu hình app, rồi đăng nhập user TRÊN SERVER (profile `tool_ds`)
Cấu hình app (appId + app secret) copy từ máy nhà được. **User token thì không**: token xoay vòng
(access ~2h, refresh 7 ngày) — máy nhà refresh là bản copy trên server mất hiệu lực và bị xoá
("no token in keychain"). Server phải có phiên đăng nhập riêng.
```bash
# máy nhà: chỉ cấu hình app
scp ~/.lark-cli/config.json thuat@192.168.1.95:~/flat-studio/auth/lark-cli/
scp -r ~/.local/share/lark-cli/. thuat@192.168.1.95:~/flat-studio/auth/lark-cli-data/
# server: đăng nhập user (in URL -> mở trình duyệt máy bất kỳ, duyệt; lệnh tự chờ tới khi xong)
# chỉ xin đúng các quyền app ĐÃ được duyệt (như token máy nhà) -> không phải chờ admin duyệt.
# --domain base,docs xin cả quyền mới -> Lark bắt chờ admin duyệt.
docker compose run --rm studio lark-cli auth login --profile tool_ds --scope "base:app:read base:table:read base:field:read base:view:read base:record:read base:record:update docs:document.media:download docs:document.media:upload offline_access"
docker compose run --rm studio lark-cli auth status --profile tool_ds   # user: "tokenStatus": "valid"
```
Server chạy ít nhất 1 lần / 7 ngày thì token tự refresh. Bỏ quá 7 ngày → login lại như trên.
Lark đôi khi trả 429 lúc refresh và lark-cli XOÁ luôn token → `lark_base.py` giữ bản sao ở
`auth/lark-cli-data/bak/`, mất token thì tự chép lại và thử lại sau 30s (cần ≥1 lệnh OK sau khi login).
User token có hạn: hết hạn thì login lại ở máy nhà rồi copy đè như trên.

### Quyền file
Container chạy uid 1000 (= `thuat`). File copy bằng `scp` đã đúng chủ. Nếu lỡ tạo bằng root:
```bash
sudo chown -R 1000:1000 ~/flat-studio/auth ~/flat-studio/flat_studio_data
```

## 3. Chạy

Container `queue` chạy thường trực (tự bật lại khi server khởi động). **Mọi lượt batch chạy qua nó bằng `exec`**:
`batch.lock` so PID, mà mỗi container có PID riêng → chạy ở container khác thì khoá không chặn được nhau.
```bash
docker compose up -d queue                                   # bật 1 lần (sau mỗi lần build: chạy lại)
docker compose exec -T queue ./cron_gen.sh                   # = cron tối: batch.py, xong thì --fix-bad
docker compose exec -T queue ./cron_gen.sh manual            # chạy tay, QA FAIL không gen lại
docker compose exec -T queue python3 batch.py --date 2026-11-20
docker compose exec -T queue python3 batch.py --regen <OrderID> --hint "..."
```
Log: `flat_studio_data/cron_gen.log`, chi tiết từng đợt `flat_studio_data/batch/<ngày>/batch.log`.

### Hàng đợi gen đơn qua LAN — http://192.168.1.95:8771
Máy bất kỳ trong LAN mở trang, dán mã đơn (mỗi dòng 1 mã) → **Thêm vào hàng đợi**.
- Chạy lần lượt từ dòng đầu xuống, mỗi đơn `batch.py --regen <mã> --no-retry` (gen lại cả đơn, thay file trên Base).
- Bấm 1 dòng để xem log đơn đó trực tiếp; trạng thái: Đang chờ / Đang chạy / Xong / Xong · QA FAIL / Lỗi; huỷ được đơn đang chờ.
- Mã đã có trong hàng đợi (đang chờ/đang chạy) bị bỏ qua; cron 21h đang chạy thì đơn tự đợi rồi chạy sau.
- Hàng đợi + log: `flat_studio_data/queue/` (khởi động lại không mất, đơn đang chạy dở sẽ chạy lại).
- Không có đăng nhập: ai trong LAN cũng gửi được → **không mở port 8771 ra internet**.

Cron 21:00 trên server (`crontab -e`):
```
0 21 * * * cd ~/flat-studio && docker compose exec -T queue ./cron_gen.sh >/dev/null 2>&1 # flat-gen
```
Server chạy cron thì **tắt cron trên máy nhà** (`crontab -e`, xoá dòng `# flat-gen`) — 2 máy cùng chạy sẽ gen trùng
(khoá `batch.lock` chỉ chặn trong cùng 1 container).

Cập nhật code: `git pull && docker compose build && docker compose up -d queue`
(đơn đang chạy dở bị dừng và sẽ chạy lại từ đầu khi container lên lại).

## 4. Khi lỗi

- Batch báo lỗi đăng nhập (`AuthError`) → xem lỗi của CLI nào trong log, làm lại mục tương ứng ở phần 2.
- Kiểm tra nhanh cả 4:
  ```bash
  docker compose run --rm studio sh -c 'codex login status; openart account; lark-cli auth status --profile tool_ds; claude -p hi --model haiku'
  ```
- codex dùng chung 1 tài khoản với máy nhà: tối đa ~4 lệnh cùng lúc trên toàn tài khoản → tránh 2 máy gen cùng giờ.
