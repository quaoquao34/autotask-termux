# AUTOTASK PRO — Termux Edition

Giao diện Termux (TUI) mô phỏng **AUTOTASK PRO** để chạy các nhiệm vụ trên **`https://pr.social/?ref=d41cd0a3`** thông qua **Shizuku (`rish`)** hoặc **ADB / Root**, không cần build hay cài thêm app Android APK riêng.

## Yêu cầu
- **Python 3** (có sẵn trên Termux, không cần cài thêm thư viện ngoài).
- Một trong các quyền điều khiển Android:
  - **Shizuku (`rish`)**: khuyến nghị (đã có sẵn lệnh `rish` trên môi trường AntiGem, hoặc cài từ app Shizuku).
  - **ADB không dây (`adb`)**: nếu muốn dùng ADB thay cho Shizuku, cần cài gói `android-tools` (`pkg install android-tools`).
  - **Root (`su`)**: nếu máy đã root.
- Trình duyệt **Chrome** (hoặc Kiwi/Brave) đã mở sẵn và bạn tự đăng nhập `https://pr.social/?ref=d41cd0a3`.

> **Lưu ý về bảo mật & Cloudflare Turnstile:**  
> Trang đăng nhập của `pr.social` dùng Cloudflare Turnstile. Bạn tự đăng nhập và xác minh trên Chrome một lần; tool sẽ tự dừng (`WAITING_LOGIN`) nếu phát hiện màn hình đăng nhập/Turnstile thay vì tự vượt xác minh.

## Cách chạy

```bash
cd ~/projects/autotask-termux
python3 main.py
```

Các tùy chọn dòng lệnh khác:
- `python3 main.py --hud` — Khởi động giao diện HUD siêu gọn (hợp khi thu nhỏ Termux thành cửa sổ nổi / chia đôi màn hình).
- `python3 main.py --demo` — Chạy thử chế độ DEMO mô phỏng luồng hoạt động (không chạm vào máy thật).
- `python3 main.py --check` — Kiểm tra nhanh kết nối Shizuku / ADB.
- `python3 main.py --open-web` — Mở `https://pr.social/?ref=d41cd0a3` trên trình duyệt.
- `python3 main.py --headless` — Chạy log dòng lệnh thuần không dùng TUI.

## Phím tắt trong giao diện Termux
- **`S`**: Bắt đầu / Dừng lại (`BẮT ĐẦU` / `DỪNG LẠI`)
- **`O`**: Mở `https://pr.social/?ref=d41cd0a3` trên trình duyệt
- **`K`**: Kiểm tra kết nối Shizuku / ADB
- **`1` / `2` / `3`**: Bật / tắt nền tảng **Instagram** / **TikTok** / **YouTube**
- **`H`**: Chuyển đổi nhanh giữa Giao diện đầy đủ và **HUD siêu gọn**
- **`D`**: Bật / tắt chế độ **DEMO**
- **`[` / `]`** hoặc **`Tab`** hoặc **`F1`–`F4`**: Đổi tab (`Trang chủ`, `Nhật ký`, `Cài đặt`, `Hướng dẫn`)
- **`Q`**: Thoát

## Lưu ý với nhiệm vụ TikTok
- Nhiệm vụ **Instagram** được `pr.social` tự kiểm tra nên không cần ảnh chụp màn hình.
- Nhiệm vụ **TikTok** yêu cầu ảnh chụp màn hình bằng chứng. Tool sẽ tự chụp ảnh lưu vào `/sdcard/Pictures/AutoTaskPro/`.
- Mặc định mục **Tự chọn ảnh proof TikTok** đang ở chế độ **TẮT** (tạm dừng để bạn chọn ảnh vừa chụp trên Chrome cho an toàn). Bạn có thể bật trong tab **Cài đặt** nếu muốn tool tự thao tác chọn ảnh mới nhất trên Android Photo Picker.
