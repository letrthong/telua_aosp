# Telua AOSP Toolkit — Release Notes

- **Version:** `v2.11.0`
- **Release Date:** `2026-11-29`
- **Author & Maintainer:** Thong Le (`<letrthong@gmail.com>`)
- **License:** Apache License 2.0
- **Contribution History:**
  - Architecture & Domain Design: Thong Le (`<letrthong@gmail.com>`)
  - Implementation & Refactoring: Gemini 3.8 Pro & Gemini 4 Neon (Medium) — Google DeepMind

---

## Tổng quan dự án

**`telua_aosp` (`tel` / `telua`)** là nền tảng phát triển & vận hành tất-cả-trong-một (**All-in-One Workbench**) cho kỹ sư **AOSP / Android Automotive (AAOS) / Embedded (QSSI, QNX, Yocto)**:
- **Quy mô:** ~99,178 dòng source code (`102,846` dòng gồm config/docs) across Python, JavaScript, CSS, Shell, HTML.
- **Kiến trúc Human-First:** Toàn bộ 13 tab Web UI và CLI đều hoạt động **100% thủ công** ngay cả khi tắt AI Agent; khi bật AI Agent (30 tools), mọi quy trình được tự động hóa sâu và thông minh hơn.

---

## Điểm nổi bật trong bản phát hành `v2.11.0` (2026-11-29)

### 1. Tích hợp Doanh nghiệp & Cá nhân cho AI Agent (30 Tools)
- **📧 Email (2 tab con trong `⚙ Config → 📧 Email`):**
  - **Gmail (IMAP / SMTP):** kết nối qua Google App Password 16 ký tự (không cần Google Cloud API key), có nút hướng dẫn chi tiết, Test Connection, Preview Inbox, Read-Only mặc định & Safe Mode.
  - **Corporate Outlook (Microsoft 365):** hỗ trợ cả **Microsoft Graph API** (Linux/Windows qua HTTPS 443) lẫn **Windows Outlook Desktop COM** (không cần token), bật sẵn **Draft-Only Mode** & **Safe Mode**.
- **🔔 Messaging & Lịch họp:**
  - **Telegram:** bổ sung nút **`🔍 Get Chat ID`** (tự gọi `getUpdates`, tự điền Chat ID và hiển thị raw JSON, chỉ enable khi có Bot Token).
  - **Microsoft Teams:** tab con **💬 MS Teams** ngay trong `🔔 Notify`, hỗ trợ cả **Workflows/Incoming Webhook** lẫn **Microsoft Graph API** (tự tái dùng Graph Token từ Outlook), kèm tool `read_teams_messages` & `send_teams_message`.
  - **📅 Meetings Calendar trong Tab Tasks:** hiển thị lịch họp Today / 7 / 14 ngày từ Teams/Outlook, nút **`🎥 Join`**, nút **`➕ To Task`** 1-click, và tool `read_calendar_events`.
- **📦 MCP & Knowledge (GitHub Private & Gerrit HTTPS):**
  - **GitHub Private Repo (PAT):** quản lý token tại `config/overlay/github_token.json` (git-ignored), nút **`⬇ Clone` / `🔄 Pull`** trên từng nguồn, xác thực qua `http.extraHeader` tạm thời (không lưu vào `.git/config`).
  - **Gerrit HTTPS:** xác thực HTTP Credentials (`/a/accounts/self`), hỗ trợ bỏ qua Verify SSL cho CA nội bộ, tự xác thực Git HTTPS khi Clone/Pull, kèm 2 tool `gerrit_list_changes` & `gerrit_get_change_detail` (đọc file sửa, điểm CR/Verified & review comments `[UNRESOLVED]`).
  - **Export / Import ZIP Bundle:** bổ sung validate chặt chẽ `manifest.json`, danh sách file bắt buộc, schema từng file JSON và đối chiếu `counts`.
- **📊 BI Studio ↔ AI Agent:**
  - Thêm checkbox **`🤖 AI Analyze`** + nút **`→ AI Agent`** trên toolbar BI Studio (giữ nguyên 100% cấu hình vẽ chart thủ công).
  - Thêm 2 tool `bi_get_active_data` và `bi_add_chart` để AI phân tích dữ liệu đang lọc và tự vẽ thêm biểu đồ lên dashboard.

### 2. Giao diện Web UI, Theme & Trải nghiệm
- **Bộ 7 Theme dịu mắt:**
  - Thêm **`💻 VS Code (Dark Modern)`** và đặt làm **mặc định** cho lần mở đầu tiên.
  - Thêm **`☕ Warm Cream (Cozy Winter)`** (tông vàng kem ấm áp cho mùa đông).
  - Hạ độ chói / bão hòa cho **Light (Warm Paper)**, **Ocean (Muted Slate Blue)** và **Amethyst (Muted Twilight Purple)**.
- **Hiệu ứng 3D thích ứng theo theme:** đồng bộ kiểu nút 3D nhẹ có viền ngoài tự đổi trắng (nền tối) / nâu-đen (nền sáng) cho toàn bộ thanh tab điều hướng và các nút thao tác chính ở AI Agent.
- **Tối ưu Tab Tasks & Schedule:**
  - Đưa tab **`📋 Tasks`** lên vị trí đầu tiên (trước `🤖 AI Agent`).
  - Chuẩn hóa hiển thị thời gian **`dd/mm hh:mm:ss`** trên Schedule, card Tasks, chi tiết Task và comments.
  - Tự động chèn ngày giờ hiện tại của máy vào System Prompt & Context của AI Agent (khắc phục lỗi AI đoán sai `due_date` khi tạo task).

### 3. CLI, Bảo mật & Chuẩn hóa mã nguồn
- **CLI Web LAN Mode:** `tel web start -public` / `tel web restart -public` bind `0.0.0.0` và hiển thị sẵn **LAN URL** (mặc định không có `-public` vẫn giữ an toàn ở `127.0.0.1`), kèm tab-completion.
- **Bảo mật & An toàn NDA:** toàn bộ secret (PAT, App Password, Graph Token, Gerrit HTTP Password, Bot Token) lưu trong `config/overlay/` (git-ignored); mặc định **Read-Only**, **Draft-Only**, **Safe Mode** che code/đường dẫn và duyệt diff trước khi AI ghi file.
- **Chuẩn hóa License Header:** đồng bộ `Copyright (C) 2026 Thong Le`, `Author & Maintainer` và `Contribution History` trên toàn bộ file `.py`, `.sh`, `.js`.

---

## Nâng cấp / Khởi động nhanh

```bash
# Khởi động lại Web Control Center (local only: 127.0.0.1:8788)
tel web restart

# Hoặc mở trên tất cả interface (LAN)
tel web restart -public
```
*(Sau khi restart, nhấn `Ctrl + Shift + R` trên trình duyệt để tải đầy đủ giao diện & theme mới.)*
