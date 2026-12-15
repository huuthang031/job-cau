# Lọc Job Tàu (Standalone)

Ứng dụng Streamlit độc lập được tách từ module Lọc job tàu của TanVu Yard Planning.

## Deploy GitHub + Streamlit Community Cloud
1. Giải nén ZIP và tạo GitHub repository mới.
2. Upload toàn bộ nội dung thư mục này lên repo (không upload `.env`).
3. Trên Streamlit Community Cloud chọn repo, branch và `app.py` làm Main file.
4. Trong App Settings → Secrets, khai báo:

```toml
SUPABASE_VESSEL_PLANS_URL = "https://YOUR_PROJECT.supabase.co"
SUPABASE_VESSEL_PLANS_KEY = "YOUR_SUPABASE_KEY"
SUPABASE_VESSEL_PLANS_BUCKET = "tos-vessel-plans"
```

## Chạy local
```bash
pip install -r requirements.txt
cp .env.example .env
# điền URL/key vào .env
streamlit run app.py
```

Nguồn dữ liệu đọc từ `vessel_ops_feed.json` hoặc bảng `vessel_sessions`, sau đó lấy Jobs/Tentative theo session.
Bộ lọc giữ tiêu chí Jobs: IO=Export, Status khác C; Tentative bổ sung theo container.


## Chạy thử trên Windows
1. Cài Python 3.10 trở lên (Add Python to PATH).
2. Giải nén ZIP.
3. Điền URL/KEY vào `.env` (hoặc để trống rồi bổ sung sau).
4. Nhấp đúp `CHAY_TOOL_LOCAL.bat`; lần đầu tự tạo `.venv` và cài thư viện.
5. Streamlit sẽ mở trình duyệt tại `http://localhost:8501`.
