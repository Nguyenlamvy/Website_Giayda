import os
from pathlib import Path

from flask import Flask, redirect, url_for
from app.controllers.admin_controller import admin_bp
from app.controllers.user_controller import user_bp
from app.database.db_connect import thuc_thi


def _load_env_file():
    env_path = Path(__file__).resolve().parent / '.env'
    if not env_path.exists():
        return

    for line in env_path.read_text(encoding='utf-8').splitlines():
        raw = line.strip()
        if not raw or raw.startswith('#') or '=' not in raw:
            continue
        key, value = raw.split('=', 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ[key] = value


_load_env_file()

# ====================================
# KHỞI TẠO FLASK
# ====================================

app = Flask(
    __name__,
    template_folder="app/templates",   # đường dẫn tới thư mục HTML
    static_folder="app/static"         # nếu sau này có css/js
)

# ====================================
# SECRET KEY (dùng cho session)
# ====================================

app.secret_key = os.getenv('SECRET_KEY', 'dev-secret-key-change-me')


def _ensure_customer_auth_schema():
    # Keep old databases compatible with new auth fields.
    thuc_thi(
        """
        IF COL_LENGTH('KHACHHANG', 'TaiKhoan') IS NULL
        BEGIN
            ALTER TABLE KHACHHANG ADD TaiKhoan NVARCHAR(100) NULL;
        END
        """
    )
    thuc_thi(
        """
        IF COL_LENGTH('KHACHHANG', 'NgaySinh') IS NULL
        BEGIN
            ALTER TABLE KHACHHANG ADD NgaySinh DATE NULL;
        END
        """
    )
    thuc_thi(
        """
        IF COL_LENGTH('KHACHHANG', 'EmailDaXacMinh') IS NULL
        BEGIN
            ALTER TABLE KHACHHANG ADD EmailDaXacMinh BIT NOT NULL CONSTRAINT DF_KHACHHANG_EmailDaXacMinh DEFAULT 1;
        END
        """
    )
    thuc_thi(
        """
        IF COL_LENGTH('KHACHHANG', 'MaXacMinhEmail') IS NULL
        BEGIN
            ALTER TABLE KHACHHANG ADD MaXacMinhEmail NVARCHAR(10) NULL;
        END
        """
    )
    thuc_thi(
        """
        IF COL_LENGTH('KHACHHANG', 'MaXacMinhHetHan') IS NULL
        BEGIN
            ALTER TABLE KHACHHANG ADD MaXacMinhHetHan DATETIME NULL;
        END
        """
    )
    thuc_thi(
        """
        IF COL_LENGTH('DONHANG', 'DaGuiEmailGiaoHang') IS NULL
        BEGIN
            ALTER TABLE DONHANG ADD DaGuiEmailGiaoHang BIT NOT NULL CONSTRAINT DF_DONHANG_DaGuiEmailGiaoHang DEFAULT 0;
        END
        """
    )
    thuc_thi(
        """
        IF COL_LENGTH('DONHANG', 'DaGuiEmailHuyDon') IS NULL
        BEGIN
            ALTER TABLE DONHANG ADD DaGuiEmailHuyDon BIT NOT NULL CONSTRAINT DF_DONHANG_DaGuiEmailHuyDon DEFAULT 0;
        END
        """
    )
    thuc_thi(
        """
        IF COL_LENGTH('THANHTOAN', 'LyDoTuChoi') IS NULL
        BEGIN
            ALTER TABLE THANHTOAN ADD LyDoTuChoi NVARCHAR(255) NULL;
        END
        """
    )
    thuc_thi(
        """
        UPDATE KHACHHANG
        SET TaiKhoan = LOWER(Email)
        WHERE TaiKhoan IS NULL OR LTRIM(RTRIM(TaiKhoan)) = '';
        """
    )
    thuc_thi(
        """
        UPDATE KHACHHANG
        SET EmailDaXacMinh = 1
        WHERE EmailDaXacMinh IS NULL;
        """
    )
    thuc_thi(
        """
        IF NOT EXISTS (
            SELECT 1 FROM sys.indexes
            WHERE name = 'UX_KHACHHANG_TaiKhoan' AND object_id = OBJECT_ID('KHACHHANG')
        )
        BEGIN
            CREATE UNIQUE INDEX UX_KHACHHANG_TaiKhoan ON KHACHHANG(TaiKhoan);
        END
        """
    )


_ensure_customer_auth_schema()


# ====================================
# ĐĂNG KÝ BLUEPRINT
# ====================================

app.register_blueprint(admin_bp)
app.register_blueprint(user_bp)


# ====================================
# TRAN  G CHỦ (test)
# ====================================

@app.route("/")
def home():
    return redirect(url_for('user.home'))


# ====================================
# CHẠY SERVER
# ====================================

if __name__ == "__main__":
    app.run(
        debug=True,
        host="127.0.0.1",
        port=5000
    )