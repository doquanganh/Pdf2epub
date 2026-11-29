# pdf2epub

Chuyển sách PDF (nhất là sách tiếng Việt, kể cả bản scan đã nhận dạng chữ) sang EPUB sạch. Sách dài được chia cho nhiều trợ lý soát lỗi song song, mỗi trợ lý dùng model bạn chọn.

## Cài đặt
```bash
sudo apt install poppler-utils pandoc fontconfig fonts-liberation   # macOS: brew install poppler pandoc
pip install anthropic          # chỉ cần khi soát qua API
python3 pdf2epub.py selftest
```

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
