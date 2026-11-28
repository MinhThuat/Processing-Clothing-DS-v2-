#!/usr/bin/env bash
# Cron: kiểm tra mẫu GEN chưa làm trên Base và chạy batch.py tới hết (gen + up).
# Lịch (crontab, tag # flat-gen): chỉ 21:00 mỗi ngày. Ban ngày KHÔNG cron — USER nhờ Claude chạy tay
# (`./cron_gen.sh manual`) khi cần.
# batch.py tự khoá (batch.lock); lượt khác / hàng đợi LAN đang chạy thì script này chờ tới lượt (xem dưới).
# Log theo dõi: flat_studio_data/cron_gen.log (mỗi lượt 1 khối, kèm output batch).
cd "$(dirname "$0")" || exit 1
# node bản mới nhất của nvm (claude, lark-cli, codex nằm ở đó) — không ghi cứng số phiên bản
NODE_BIN=$(ls -d "$HOME"/.nvm/versions/node/*/bin 2>/dev/null | sort -V | tail -1)
export PATH="$NODE_BIN:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
DATA="${STUDIO_DATA:-../flat_studio_data}"     # cùng chỗ với batch.py / queue_server.py
LOG="$DATA/cron_gen.log"
# log > 5MB -> đổi sang cron_gen.log.1 (giữ 1 bản cũ)
[ -f "$LOG" ] && [ "$(stat -c %s "$LOG")" -gt 5000000 ] && mv -f "$LOG" "$LOG.1"
# Hàng đợi LAN (queue_server.py) đang chạy 1 đơn -> đặt cờ batch.wait để nó không nhận đơn mới,
# chờ lock trống (tối đa 3h) rồi mới chạy, khỏi mất lượt tối. Phải chạy cùng container với hàng đợi (lock so PID).
LOCK="$DATA/batch.lock"; WAIT="$DATA/batch.wait.$$"     # mỗi lần chạy 1 cờ riêng: chạy chồng không xoá cờ của nhau
echo $$ > "$WAIT"; trap 'rm -f "$WAIT"' EXIT
{
  echo "=== $(date '+%F %T') [${1:-cron}] ==="
  for _ in $(seq 180); do
    { [ -f "$LOCK" ] && kill -0 "$(cat "$LOCK" 2>/dev/null)" 2>/dev/null; } || break
    echo "[$(date '+%T')] batch khác đang chạy (PID $(cat "$LOCK" 2>/dev/null)) — chờ 60s"; sleep 60
  done
  # manual (USER nhờ chạy tay): không retry mảnh QA FAIL
  if [ "${1:-cron}" = manual ]; then python3 batch.py --no-retry; else python3 batch.py; fi; rc=$?
  # cron tối: xong hết mẫu -> soát lại 1 lượt, gen lại riêng các mảnh QA FAIL quá tệ (batch.py BAD_SCORE)
  [ "${1:-cron}" = cron ] && [ "$rc" = 0 ] && { python3 batch.py --fix-bad; rc=$?; }
  echo "--- xong $(date '+%T') (exit $rc)"
} >> "$LOG" 2>&1
exit "${rc:-0}"
