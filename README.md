# pdf2epub

Chuyển sách PDF (nhất là sách tiếng Việt, kể cả bản scan đã nhận dạng chữ) sang EPUB sạch. Sách dài được chia cho nhiều trợ lý soát lỗi song song, mỗi trợ lý dùng model bạn chọn.

## Cài đặt
```bash
sudo apt install poppler-utils pandoc fontconfig fonts-liberation   # macOS: brew install poppler pandoc
pip install anthropic          # chỉ cần khi soát qua API
python3 pdf2epub.py selftest
```

## Web app
1. **Tải lên** PDF, tên sách, tác giả → máy chủ tách chữ, sửa lỗi tự động, chia phần.
2. **Chọn model** (Haiku / Sonnet / Opus, chọn được nhiều), số trợ lý song song, xem **chi phí ước tính** cho từng model.
3. **Soát lỗi**: thanh tiến độ, token và chi phí thật cập nhật liên tục; **Dừng** bất cứ lúc nào, **Chạy tiếp** sau (phần đã soát được giữ).
4. **Duyệt chỗ sửa**: từng chỗ hiện chữ cũ (gạch đỏ) → chữ mới (xanh) kèm ngữ cảnh, nhóm theo chương; tìm kiếm, lọc, nhận/bỏ từng chỗ hoặc hàng loạt. Chỗ đổi số/ngày bị tự bỏ.
5. **EPUB**: tải về, **đọc thử ngay trên web** (mục lục, chỉnh cỡ chữ, nhớ vị trí), duyệt lại và xuất lại bao nhiêu lần cũng được.

Có **đăng nhập bằng mật khẩu** và **lịch sử** các sách đã chuyển (SQLite, không mất khi khởi động lại; việc đang soát dở chuyển sang "Tạm dừng" để chạy tiếp).

| Biến môi trường | Ý nghĩa |
|---|---|
| `APP_PASSWORD` | Mật khẩu trang. Bỏ trống = không cần đăng nhập (chỉ dùng trên máy cá nhân). |
| `ANTHROPIC_API_KEY` | Tùy chọn. Không đặt thì nhập key trên trang mỗi lần chạy (không lưu). |
| `SECRET_KEY` | Khóa ký phiên đăng nhập (mặc định tự tạo trong `DATA_DIR`). |
| `DATA_DIR` | Nơi lưu sách và lịch sử (mặc định `./data`, trong Docker là `/data`). |
| `COOKIE_SECURE=1` | Bật khi chạy qua HTTPS. |

### Chạy trên máy
```bash
pip install -r requirements.txt && APP_PASSWORD=matkhau python3 app.py      # http://localhost:8000
# hoặc Docker
docker build -t pdf2epub . && docker run -p 8000:8000 -e APP_PASSWORD=matkhau -v pdf2epub-data:/data pdf2epub
```

### Cài lên VPS bằng một lệnh (làm được từ điện thoại)
SSH vào VPS (app Termius trên iOS/Android, hoặc nút *Console* trên trang quản lý VPS) rồi dán:
```bash
curl -fsSL https://raw.githubusercontent.com/doquanganh/Pdf2epub/main/install.sh | sudo bash
```
Script tự cài Docker, build app, bật HTTPS miễn phí qua địa chỉ `https://<ip>.sslip.io` (hoặc tên miền riêng: `… | sudo DOMAIN=sach.tenmien.com bash`), tạo mật khẩu ngẫu nhiên và in ra địa chỉ + mật khẩu. Chạy lại đúng lệnh đó để cập nhật; sách, lịch sử và mật khẩu được giữ.

### Đưa lên mạng
- **Render**: Dashboard → *New* → *Blueprint* → chọn repo này (dùng `render.yaml`), nhập `APP_PASSWORD` (và `ANTHROPIC_API_KEY` nếu muốn). Cần gói *Starter* để có ổ đĩa lưu dữ liệu.
- **Fly.io**: làm theo các lệnh ghi ở đầu `fly.toml` (`fly launch --copy-config --no-deploy`, tạo volume, đặt secrets, `fly deploy`).
- **Railway**: *New Project* → *Deploy from GitHub repo* (tự nhận Dockerfile) → thêm *Volume* gắn vào `/data` → đặt biến `APP_PASSWORD`, `COOKIE_SECURE=1`.

Máy chủ chạy **một tiến trình** (`gunicorn -w 1 --threads 16`) vì việc đang soát là luồng trong tiến trình đó; đừng tăng số worker. Tắt chế độ tự ngủ (auto-stop) để việc đang soát không bị ngắt.

## Dùng trong Claude Code
Mở thư mục này bằng Claude Code rồi gõ:
```
/pdf2epub chuyển sach.pdf sang epub, tên "Bàn về Trung Quốc", tác giả Henry Kissinger, dùng sonnet và opus, 10 trợ lý
```
Claude Code sẽ: tách chữ → chia phần → mở nhiều trợ lý `epub-proofreader` song song (model chia vòng tròn) → ghép sửa → xuất EPUB.

## Dùng trực tiếp (Anthropic API)
```bash
export ANTHROPIC_API_KEY=...
python3 pdf2epub.py convert sach.pdf -o sach.epub \
  --title "Bàn về Trung Quốc" --author "Henry Kissinger" \
  --models claude-opus-5-5,claude-sonnet-5-5,claude-haiku-5-5 --workers 8
```
Chạy từng bước: `prepare` → `proofread` (chạy lại được, bỏ qua phần đã xong) → `build`. Thêm `--no-proofread` để chỉ sửa tự động, không dùng AI.

## Nguyên tắc sửa
- Chỉ sửa lỗi nhận dạng/gõ: dấu thanh, chữ sai, chữ dính, câu bị ngắt giữa trang, tên riêng viết hỏng.
- Giữ nguyên tác: không viết lại câu, không đổi từ, **không đổi số và ngày tháng** (các sửa có đổi số bị bỏ qua tự động, ghi ở `WORK/skipped.log`).
- EPUB nhúng font có đủ dấu tiếng Việt, tên sách ghi qua file UTF-8 (tránh lỗi "B��n v���").

## Giới hạn
- PDF không có lớp chữ: nhận dạng trước bằng `ocrmypdf -l vie --force-ocr in.pdf out.pdf`.
- Tiêu đề chương nhận theo mẫu "Chương/Phần/Chapter N", các mục như "Lời nói đầu", "Lời bạt"…; sách đặt tên chương kiểu khác thì mục lục sẽ thiếu.
