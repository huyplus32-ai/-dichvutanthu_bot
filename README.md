# ĐỔI CODE MAX789 — Telegram Bot đổi code + giới thiệu bạn bè

Bot mẫu Telegram dùng Python + SQLite, giao diện menu nút bấm tương tự ảnh tham khảo.

## Chức năng
- `/start`: tạo tài khoản và nhận link giới thiệu qua deep-link `?start=ref_ID`.
- Số dư: xem số dư nội bộ.
- Đổi code: mỗi code có mức thưởng và giới hạn lượt sử dụng; mỗi tài khoản chỉ đổi một lần/code.
- Điểm danh: nhận thưởng sau mỗi 24 giờ.
- Mời bạn bè: thưởng giới thiệu chỉ phát sinh khi người được mời đổi code thành công lần đầu.
- Rút tiền: từ mức tối thiểu cấu hình; tiền được giữ lại trong lúc chờ duyệt.
- Admin: thêm code, xem yêu cầu rút, duyệt hoặc từ chối (từ chối sẽ hoàn số dư).

## Cài đặt
Yêu cầu Python 3.10 trở lên.

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate
pip install -r requirements.txt
```

Sao chép `.env.example` thành `.env`, điền token và Telegram user ID của admin. Cài biến môi trường theo hướng dẫn bên dưới; chạy trực tiếp bằng biến môi trường hoặc dùng `python-dotenv` (đã có trong requirements).

```bash
python main.py
```

Chương trình tự đọc file `.env` nhờ `python-dotenv`.

## Thông tin bot
- Tên hiển thị: `ĐỔI CODE MAX789`
- Username dự kiến: `@botdoicodemax789_bot` (username được đặt/xác nhận trong BotFather; phải còn khả dụng).

## Tạo bot Telegram
1. Mở `@BotFather` trên Telegram.
2. Gửi `/newbot`, đặt tên và username.
3. Sao chép token BotFather cấp.
4. Lấy Telegram numeric user ID của tài khoản admin bằng bot tra ID đáng tin cậy hoặc log cập nhật bot.
5. Điền `BOT_TOKEN` và `ADMIN_IDS` trong `.env`.

## Cấu hình
- `BOT_TOKEN`: token từ BotFather.
- `ADMIN_IDS`: một hoặc nhiều user ID, phân cách bằng dấu phẩy.
- `MIN_WITHDRAW_VND`: mặc định 20000.
- `CHECKIN_REWARD_VND`: mặc định 1000.
- `REFERRAL_REWARD_VND`: mặc định 5000.
- `GAME_URL`: link game hiển thị ở nút Link game.

## Lệnh quản trị
- `/addcode CODE SO_TIEN SO_LUOT` — ví dụ `/addcode KAFI2026 5000 100`
- `/pending` — danh sách yêu cầu rút đang chờ.
- `/approve ID` — dùng sau khi admin đã chuyển khoản ngoài bot; đánh dấu yêu cầu đã thanh toán.
- `/reject ID` — từ chối và hoàn lại số dư.
- `/adminstats` — thống kê.

## Lưu ý vận hành quan trọng
- Đây là bản khởi đầu chạy được, chưa phải hệ thống thanh toán tự động hay dịch vụ tài chính hoàn chỉnh.
- Số dư là số dư nội bộ; chỉ ghi nhận tiền thưởng có nguồn chi trả thực tế và điều khoản rõ ràng.
- Khi `/approve`, bot chỉ đổi trạng thái yêu cầu; quản trị viên phải tự chuyển khoản rồi mới duyệt.
- Không gửi token bot cho người khác. Không đưa token vào mã nguồn công khai.
- Trước khi chạy thật: dùng máy chủ/VPS ổn định, sao lưu `bot.sqlite3`, bổ sung giới hạn spam, nhật ký admin, chính sách bảo mật và điều khoản sử dụng.
- Không yêu cầu người dùng tham gia nhóm/kênh không liên quan hoặc cung cấp mật khẩu/OTP.
