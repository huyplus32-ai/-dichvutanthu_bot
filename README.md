# HỆ THỐNG DỊCH VỤ TỰ ĐỘNG

Bot Telegram cho @btdangkytudong_bot.

## Chạy local
1. Cài Python 3.10+
2. `pip install -r requirements.txt`
3. Đặt biến môi trường:
   - `BOT_TOKEN`: token lấy từ @BotFather (giữ bí mật)
   - `ADMIN_ID`: `8991047966`
4. Chạy: `python main.py`

## Deploy Railway
1. Đưa 3 file trong ZIP lên GitHub.
2. Kết nối repository với Railway.
3. Thêm biến `BOT_TOKEN` trong Railway > Variables.
4. Đặt `ADMIN_ID=8991047966`.
5. Nếu dùng SQLite lâu dài, cấu hình Railway Volume và đặt `DB_PATH` vào đường dẫn volume.

## Chức năng hiện có
- Menu chính tiếng Việt dạng bàn phím.
- Đăng ký người dùng tự động.
- Tạo yêu cầu và lưu lịch sử.
- Gửi thông báo yêu cầu mới cho Admin.
- Trang Admin xem tổng thành viên và yêu cầu gần đây.
- Danh mục chọn nhiều mục dạng 3 cột; xác nhận sẽ gửi yêu cầu tư vấn cho Admin.

## Chưa cấu hình
Nạp tiền SePay tự động, cộng tiền, bảng giá, thưởng giới thiệu, broadcast và quản lý trạng thái đơn cần cấu hình riêng.
Không gửi Bot Token trong chat hoặc đưa token vào mã nguồn.
