import json
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Blueprint, flash, render_template, request, redirect, session, url_for, jsonify
from app.database.db_connect import ket_noi_sqlserver, lay_du_lieu, thuc_thi
from app.email_utils import send_contact_reply_email, send_order_cancelled_email, send_order_delivered_email
from app.shipping_utils import generate_tracking_code

admin_bp = Blueprint('admin', __name__)



# Định nghĩa route dieuchinh_kho sau khi admin_bp đã được khởi tạo

import json
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Blueprint, flash, render_template, request, redirect, session, url_for, jsonify
from app.database.db_connect import ket_noi_sqlserver, lay_du_lieu, thuc_thi
from app.email_utils import send_contact_reply_email, send_order_cancelled_email, send_order_delivered_email
from app.shipping_utils import generate_tracking_code




def _require_admin():
    return 'admin' in session


def _get_chatbot_log_file_path():
    default_path = Path(__file__).resolve().parents[1] / 'chatbot_logs.jsonl'
    env_raw = (os.getenv('CHATBOT_LOG_FILE') or '').strip()
    if not env_raw:
        return default_path

    path = Path(env_raw)
    return path


import json
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Blueprint, flash, render_template, request, redirect, session, url_for, jsonify
from app.database.db_connect import ket_noi_sqlserver, lay_du_lieu, thuc_thi
from app.email_utils import send_contact_reply_email, send_order_cancelled_email, send_order_delivered_email
from app.shipping_utils import generate_tracking_code

admin_bp = Blueprint('admin', __name__)


def _require_admin():
    return 'admin' in session


def _get_chatbot_log_file_path():
    default_path = Path(__file__).resolve().parents[1] / 'chatbot_logs.jsonl'
    env_raw = (os.getenv('CHATBOT_LOG_FILE') or '').strip()
    if not env_raw:
        return default_path

    path = Path(env_raw)
    if path.is_absolute():
        return path
    return (Path.cwd() / path).resolve()


def _load_chatbot_logs(max_lines=1000):
    log_path = _get_chatbot_log_file_path()
    if not log_path.exists():
        return []

    try:
        lines = log_path.read_text(encoding='utf-8').splitlines()
    except OSError:
        return []

    rows = []
    for raw in lines[-max_lines:]:
        line = (raw or '').strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def _build_chatbot_insights(log_rows):
    if not log_rows:
        return {
            'total': 0,
            'external': 0,
            'internal': 0,
            'fallback': 0,
            'external_rate': 0.0,
            'avg_external_latency': 0,
            'top_questions': [],
            'latest': [],
        }

    total = len(log_rows)
    external = 0
    internal = 0
    fallback = 0
    latencies = []
    question_counter = Counter()

    for row in log_rows:
        source = (row.get('source') or '').strip().lower()
        if source == 'external':
            external += 1
        elif source == 'internal-fallback':
            fallback += 1
        else:
            internal += 1

        if row.get('external_attempted'):
            try:
                ms = int(row.get('external_latency_ms') or 0)
            except (TypeError, ValueError):
                ms = 0
            if ms > 0:
                latencies.append(ms)

        msg = (row.get('message') or '').strip()
        if msg:
            normalized = re.sub(r'\s+', ' ', msg).lower()
            question_counter[normalized[:120]] += 1

    top_questions = [
        {'question': question, 'count': count}
        for question, count in question_counter.most_common(8)
    ]

    latest = []
    for row in reversed(log_rows[-8:]):
        latest.append({
            'ts': row.get('ts_utc') or '',
            'source': row.get('source') or 'unknown',
            'message': (row.get('message') or '')[:140],
            'latency': int(row.get('external_latency_ms') or 0) if row.get('external_attempted') else 0,
        })

    return {
        'total': total,
        'external': external,
        'internal': internal,
        'fallback': fallback,
        'external_rate': round((external / total) * 100, 1) if total else 0.0,
        'avg_external_latency': int(sum(latencies) / len(latencies)) if latencies else 0,
        'top_questions': top_questions,
        'latest': latest,
    }


def _parse_chatbot_log_timestamp(value):
    raw = (value or '').strip()
    if not raw:
        return None

    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _filter_chatbot_logs_by_range(log_rows, range_key):
    key = (range_key or '').strip().lower()
    if key not in {'7', '30', 'all'}:
        key = '30'

    if key == 'all':
        return log_rows, key

    days = 7 if key == '7' else 30
    threshold = datetime.now(timezone.utc) - timedelta(days=days)

    filtered = []
    for row in log_rows:
        dt = _parse_chatbot_log_timestamp(row.get('ts_utc'))
        if not dt:
            continue
        if dt >= threshold:
            filtered.append(row)

    return filtered, key


def _mask_secret(value):
    raw = (value or '').strip()
    if not raw:
        return ''
    if len(raw) <= 8:
        return '*' * len(raw)
    return f"{raw[:4]}...{raw[-3:]}"


def _build_chatbot_config_status():
    groq_key = (os.getenv('GROQ_API_KEY') or '').strip()

    provider = (os.getenv('CHATBOT_EXTERNAL_PROVIDER') or os.getenv('CHATBOT_API_PROVIDER') or '').strip().lower() or 'auto'
    mode = (os.getenv('CHATBOT_EXTERNAL_MODE') or 'always').strip().lower()
    enabled_raw = (os.getenv('CHATBOT_EXTERNAL_ENABLED') or '1').strip().lower()
    enabled = enabled_raw not in {'0', 'false', 'off', 'no'}

    generic_model = (os.getenv('CHATBOT_API_MODEL') or '').strip()
    groq_model = (os.getenv('CHATBOT_GROQ_MODEL') or '').strip()
    api_url = (os.getenv('CHATBOT_API_URL') or '').strip()
    log_enabled_raw = (os.getenv('CHATBOT_LOG_ENABLED') or '1').strip().lower()
    log_enabled = log_enabled_raw not in {'0', 'false', 'off', 'no'}
    log_file = str(_get_chatbot_log_file_path())

    provider_selected = 'groq' if provider in {'auto', 'groq'} else provider
    has_provider_key = bool(groq_key)

    if groq_model:
        model = groq_model
    elif generic_model:
        model = generic_model
    else:
        model = ''

    issues = []
    if not model:
        issues.append('Chưa cấu hình model chatbot.')
    if provider_selected == 'groq' and not has_provider_key:
        issues.append('Chưa cấu hình GROQ_API_KEY.')

    return {
        'model': model,
        'generic_model': generic_model,
        'api_url': api_url,
        'log_enabled': log_enabled,
        'log_file': log_file,
        'groq_key_masked': _mask_secret(groq_key),
        'issues': issues,
        'is_ready': len(issues) == 0,
    }


def _get_sizes():
    sql = "SELECT SizeID, GiaTriSize FROM SIZE WHERE TrangThai = 1 ORDER BY GiaTriSize"
    return lay_du_lieu(sql)


def _parse_size_quantities(sizes):
    quantities = []
    for size in sizes:
        key = f"size_{size.SizeID}"
        raw_value = (request.form.get(key) or '0').strip()

        try:
            qty = int(raw_value)
        except ValueError:
            return None, f"Số lượng size {size.GiaTriSize} không hợp lệ."

        if qty < 0:
            return None, f"Số lượng size {size.GiaTriSize} không được âm."

        if qty > 0:
            quantities.append((size.SizeID, qty))

    return quantities, None


def _parse_secondary_image_urls(raw_text, main_url):
    if not raw_text:
        return []

    urls = []
    seen = set()
    main_norm = (main_url or '').strip()

    for line in raw_text.splitlines():
        url = line.strip()
        if not url:
            continue
        if main_norm and url == main_norm:
            continue
        if url in seen:
            continue

        seen.add(url)
        urls.append(url)

    return urls


def _get_admin_id_by_username(username):
    sql = "SELECT TOP 1 AdminID FROM ADMIN WHERE TenDangNhap = ?"
    rows = lay_du_lieu(sql, (username,))
    if len(rows) == 0:
        return None
    return int(rows[0].AdminID)


def _send_delivered_order_email_if_needed(donhang_id):
    rows = lay_du_lieu(
        """
        SELECT TOP 1
            dh.DonHangID,
            dh.DaGuiEmailGiaoHang,
            kh.Email,
            kh.HoTen,
            kh.EmailDaXacMinh
        FROM DONHANG dh
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dh.KhachHangID
        WHERE dh.DonHangID = ?
        """,
        (donhang_id,)
    )
    if len(rows) == 0:
        return False

    row = rows[0]
    if int(getattr(row, 'DaGuiEmailGiaoHang', 0) or 0) == 1:
        return False
    if int(getattr(row, 'EmailDaXacMinh', 0) or 0) != 1:
        return False
    if not getattr(row, 'Email', None):
        return False

    sent = send_order_delivered_email(row.Email, row.HoTen, row.DonHangID)
    if sent:
        thuc_thi(
            "UPDATE DONHANG SET DaGuiEmailGiaoHang = 1 WHERE DonHangID = ?",
            (donhang_id,)
        )
    return sent


def _send_cancelled_order_email_if_needed(donhang_id, reason=None):
    rows = lay_du_lieu(
        """
        SELECT TOP 1
            dh.DonHangID,
            dh.DaGuiEmailHuyDon,
            kh.Email,
            kh.HoTen,
            kh.EmailDaXacMinh
        FROM DONHANG dh
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dh.KhachHangID
        WHERE dh.DonHangID = ?
        """,
        (donhang_id,)
    )
    if len(rows) == 0:
        return False

    row = rows[0]
    if int(getattr(row, 'DaGuiEmailHuyDon', 0) or 0) == 1:
        return False
    if int(getattr(row, 'EmailDaXacMinh', 0) or 0) != 1:
        return False
    if not getattr(row, 'Email', None):
        return False

    sent = send_order_cancelled_email(row.Email, row.HoTen, row.DonHangID, reason=reason)
    if sent:
        thuc_thi(
            "UPDATE DONHANG SET DaGuiEmailHuyDon = 1 WHERE DonHangID = ?",
            (donhang_id,)
        )
    return sent


def _restore_stock_for_cancelled_order(donhang_id):
    conn = ket_noi_sqlserver()
    if not conn:
        return False

    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT SanPhamID, SizeID, SoLuong
            FROM CHITIET_DONHANG
            WHERE DonHangID = ?
            """,
            (donhang_id,)
        )
        items = cursor.fetchall()

        for item in items:
            sanpham_id = int(item.SanPhamID)
            size_id = int(item.SizeID)
            so_luong = int(item.SoLuong or 0)

            cursor.execute(
                """
                UPDATE TONKHO
                SET SoLuong = SoLuong + ?, NgayCapNhat = GETDATE()
                WHERE SanPhamID = ? AND SizeID = ?
                """,
                (so_luong, sanpham_id, size_id)
            )

            if cursor.rowcount == 0:
                cursor.execute(
                    """
                    INSERT INTO TONKHO (SanPhamID, SizeID, SoLuong, NgayCapNhat)
                    VALUES (?, ?, ?, GETDATE())
                    """,
                    (sanpham_id, size_id, so_luong)
                )

        conn.commit()
        return True
    except Exception as exc:
        print('Khong the hoan ton kho khi huy don:', exc)
        conn.rollback()
        return False
    finally:
        conn.close()


def _sync_shipping_cancel_for_order(donhang_id):
    vc_rows = lay_du_lieu(
        "SELECT VanChuyenID, TrangThaiHienTai FROM VANCHUYEN WHERE DonHangID = ?",
        (donhang_id,)
    )
    for vc in vc_rows:
        current_status = (getattr(vc, 'TrangThaiHienTai', '') or '').strip()
        if current_status == 'Đã hủy':
            continue

        thuc_thi(
            """
            UPDATE VANCHUYEN
            SET TrangThaiHienTai = N'Đã hủy', NgayCapNhat = GETDATE()
            WHERE VanChuyenID = ?
            """,
            (int(vc.VanChuyenID),)
        )
        thuc_thi(
            """
            INSERT INTO VANCHUYEN_LICHSU (VanChuyenID, TrangThai, GhiChu)
            VALUES (?, N'Đã hủy', N'Đơn hàng đã bị hủy')
            """,
            (int(vc.VanChuyenID),)
        )


def _normalize_payment_method(method):
    normalized = (method or '').strip().lower()
    if normalized in {'chuyển khoản', 'chuyen khoan', 'bank_transfer', 'transfer'}:
        return 'Chuyển khoản'
    return 'COD'


def _get_payment_status_label(status, method):
    normalized_status = (status or '').strip()
    normalized_method = _normalize_payment_method(method)
    if normalized_status == 'Chưa thanh toán':
        return 'Chờ chuyển khoản' if normalized_method == 'Chuyển khoản' else 'Chờ thu COD'
    if normalized_status == 'Chờ xác nhận':
        return 'Đang đối soát'
    if normalized_status == 'Từ chối đối soát':
        return 'Đối soát bị từ chối'
    return normalized_status or 'N/A'


def _sync_payment_status_for_cancelled_order(donhang_id):
    rows = lay_du_lieu(
        """
        SELECT TOP 1 TrangThai
        FROM THANHTOAN
        WHERE DonHangID = ?
        """,
        (donhang_id,)
    )
    if len(rows) == 0:
        return False

    current_status = (rows[0].TrangThai or '').strip()
    new_status = 'Hoàn tiền' if current_status == 'Đã thanh toán' else 'Thất bại'
    thuc_thi(
        "UPDATE THANHTOAN SET TrangThai = ? WHERE DonHangID = ?",
        (new_status, donhang_id)
    )
    return True


def _mark_order_payment_as_paid(donhang_id, payment_reference=None):
    rows = lay_du_lieu(
        """
        SELECT TOP 1 PhuongThuc, TrangThai, MaGiaoDich
        FROM THANHTOAN
        WHERE DonHangID = ?
        """,
        (donhang_id,)
    )
    if len(rows) == 0:
        return False

    current = rows[0]
    if (current.TrangThai or '').strip() == 'Đã thanh toán':
        return True

    phuong_thuc = _normalize_payment_method(getattr(current, 'PhuongThuc', ''))
    current_reference = (current.MaGiaoDich or '').strip()
    provided_reference = (payment_reference or '').strip()

    if phuong_thuc == 'Chuyển khoản':
        if (current.TrangThai or '').strip() != 'Chờ xác nhận':
            return False
        if not current_reference:
            return False
        if not provided_reference or provided_reference.lower() != current_reference.lower():
            return False
        final_reference = current_reference
    else:
        final_reference = provided_reference or (current_reference or None)

    thuc_thi(
        """
        UPDATE THANHTOAN
        SET TrangThai = N'Đã thanh toán',
            NgayThanhToan = GETDATE(),
            MaGiaoDich = ?,
            LyDoTuChoi = NULL
        WHERE DonHangID = ?
        """,
        (final_reference, donhang_id)
    )
    return True


def _reject_order_payment_reconciliation(donhang_id, rejection_reason):
    reason = (rejection_reason or '').strip()
    if not reason:
        return False

    rows = lay_du_lieu(
        """
        SELECT TOP 1 PhuongThuc, TrangThai
        FROM THANHTOAN
        WHERE DonHangID = ?
        """,
        (donhang_id,)
    )
    if len(rows) == 0:
        return False

    if _normalize_payment_method(rows[0].PhuongThuc) != 'Chuyển khoản':
        return False

    current_status = (rows[0].TrangThai or '').strip()
    if current_status != 'Chờ xác nhận':
        return False

    thuc_thi(
        """
        UPDATE THANHTOAN
        SET TrangThai = N'Từ chối đối soát',
            LyDoTuChoi = ?,
            NgayThanhToan = NULL
        WHERE DonHangID = ?
        """,
        (reason[:255], donhang_id)
    )
    return True


def _mark_cod_payment_as_paid_if_needed(donhang_id):
    rows = lay_du_lieu(
        """
        SELECT TOP 1 PhuongThuc, TrangThai
        FROM THANHTOAN
        WHERE DonHangID = ?
        """,
        (donhang_id,)
    )
    if len(rows) == 0:
        return False
    if _normalize_payment_method(rows[0].PhuongThuc) != 'COD':
        return False
    if (rows[0].TrangThai or '').strip() == 'Đã thanh toán':
        return False
    return _mark_order_payment_as_paid(donhang_id)


def _cap_nhat_hang_thanh_vien(khachhang_id):
    """
    Tự động cập nhật hạng thành viên dựa vào tổng chi tiêu và số đơn hàng
    - Thường: < 5 triệu
    - VIP: >= 5 triệu và < 20 triệu
    - Kim cương: >= 20 triệu
    """
    sql = """
    SELECT 
        ISNULL(SUM(TongTien), 0) AS TongChiTieu,
        COUNT(DonHangID) AS SoDonHang
    FROM DONHANG
    WHERE KhachHangID = ? AND TrangThai != N'Đã hủy'
    """
    result = lay_du_lieu(sql, (khachhang_id,))
    
    if len(result) == 0:
        return
    
    tong_chi_tieu = float(result[0].TongChiTieu)
    
    # Xác định hạng thành viên
    if tong_chi_tieu >= 20000000:  # >= 20 triệu
        hang_tv = 'Kim cương'
    elif tong_chi_tieu >= 5000000:  # >= 5 triệu
        hang_tv = 'VIP'
    else:
        hang_tv = 'Thường'
    
    # Cập nhật vào database
    sql_update = "UPDATE KHACHHANG SET HangThanhVien = ? WHERE KhachHangID = ?"
    thuc_thi(sql_update, (hang_tv, khachhang_id))


def _parse_nhapkho_items(form):
    sanpham_values = form.getlist('sanpham[]')
    size_values = form.getlist('size[]')
    soluong_values = form.getlist('soluong[]')

    if not sanpham_values or not size_values or not soluong_values:
        return None, 'Vui long them it nhat 1 dong chi tiet nhap kho.'

    if not (len(sanpham_values) == len(size_values) == len(soluong_values)):
        return None, 'Du lieu chi tiet nhap kho khong hop le.'

    items = []
    seen_pairs = set()

    for idx, (sanpham_raw, size_raw, soluong_raw) in enumerate(
        zip(sanpham_values, size_values, soluong_values),
        start=1
    ):
        try:
            sanpham_id = int((sanpham_raw or '').strip())
            size_id = int((size_raw or '').strip())
            so_luong = int((soluong_raw or '').strip())
        except ValueError:
            return None, f'Dong {idx}: du lieu khong hop le.'

        if sanpham_id <= 0:
            return None, f'Dong {idx}: vui long chon san pham.'
        if size_id <= 0:
            return None, f'Dong {idx}: vui long chon size.'
        if so_luong <= 0:
            return None, f'Dong {idx}: so luong nhap phai lon hon 0.'

        pair_key = (sanpham_id, size_id)
        if pair_key in seen_pairs:
            return None, f'Dong {idx}: san pham va size bi trung trong cung phieu nhap.'

        seen_pairs.add(pair_key)
        items.append({
            'sanpham_id': sanpham_id,
            'size_id': size_id,
            'so_luong': so_luong,
        })

    return items, None


def _get_order_statuses():
    return [
        'Chờ xác nhận',
        'Đã xác nhận',
        'Đang giao',
        'Đã giao',
        'Đã hủy',
    ]


def _get_allowed_next_statuses(current_status):
    transitions = {
        'Chờ xác nhận': ['Chờ xác nhận', 'Đã xác nhận', 'Đã hủy'],
        'Đã xác nhận': ['Đã xác nhận', 'Đang giao', 'Đã hủy'],
        'Đang giao': ['Đang giao', 'Đã giao', 'Đã hủy'],
        'Đã giao': ['Đã giao'],
        'Đã hủy': ['Đã hủy'],
    }
    return transitions.get((current_status or '').strip(), ['Chờ xác nhận'])


def _is_valid_order_transition(current_status, new_status):
    return (new_status or '').strip() in _get_allowed_next_statuses(current_status)


def _is_valid_shipping_info(phone, address):
    raw_phone = (phone or '').strip()
    normalized_phone = re.sub(r'\D', '', raw_phone)
    if normalized_phone.startswith('84') and len(normalized_phone) >= 11:
        normalized_phone = '0' + normalized_phone[2:]
    phone_ok = re.fullmatch(r'0\d{9,10}', normalized_phone) is not None

    normalized_address = ' '.join((address or '').strip().split())
    has_digit = any(ch.isdigit() for ch in normalized_address)
    has_alpha = any(ch.isalpha() for ch in normalized_address)
    words = [part for part in normalized_address.split(' ') if part]
    word_count = len(words)
    lower_address = normalized_address.lower()
    address_keywords = [
        'đường', 'duong', 'ấp', 'ap', 'xã', 'xa', 'phường', 'phuong',
        'quận', 'quan', 'huyện', 'huyen', 'tỉnh', 'tinh', 'tp', 'thành phố',
        'thanh pho', 'thôn', 'thon', 'khu phố', 'khu pho'
    ]
    has_keyword = any(keyword in lower_address for keyword in address_keywords)

    address_ok = (
        len(normalized_address) >= 6
        and has_alpha
        and (has_digit or has_keyword or word_count >= 2)
    )
    return phone_ok, address_ok


def _evaluate_order_for_admin(donhang, chi_tiets):
    phone_ok, address_ok = _is_valid_shipping_info(getattr(donhang, 'SoDienThoaiNhan', ''), getattr(donhang, 'DiaChiGiao', ''))

    stock_issues = []
    unusual_items = []
    for row in chi_tiets:
        ton_hien_tai = int(getattr(row, 'TonKhoHienTai', 0) or 0)
        so_luong = int(getattr(row, 'SoLuong', 0) or 0)

        if ton_hien_tai < 0:
            stock_issues.append(f"{row.TenSanPham} - size {row.GiaTriSize}: tồn kho âm ({ton_hien_tai})")

        if so_luong >= 10:
            unusual_items.append(f"{row.TenSanPham} - size {row.GiaTriSize}: số lượng lớn ({so_luong})")

    checks = {
        'shipping_ok': phone_ok and address_ok,
        'phone_ok': phone_ok,
        'address_ok': address_ok,
        'stock_ok': len(stock_issues) == 0,
        'stock_issues': stock_issues,
        'unusual_items': unusual_items,
    }
    return checks


def _get_admin_order_with_items(donhang_id):
    donhang_rows = lay_du_lieu(
        """
        SELECT
            dh.DonHangID,
            dh.KhachHangID,
            dh.NgayDat,
            dh.TongTien,
            dh.TrangThai,
            dh.DiaChiGiao,
            dh.SoDienThoaiNhan,
            kh.HoTen,
            kh.Email,
            kh.DienThoai,
            kh.DiaChi,
            tt.PhuongThuc,
            tt.TrangThai AS TrangThaiThanhToan,
            tt.MaGiaoDich,
            tt.NgayThanhToan,
            tt.LyDoTuChoi
        FROM DONHANG dh
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dh.KhachHangID
        LEFT JOIN THANHTOAN tt ON tt.DonHangID = dh.DonHangID
        WHERE dh.DonHangID = ?
        """,
        (donhang_id,)
    )
    if len(donhang_rows) == 0:
        return None, []

    chi_tiets = lay_du_lieu(
        """
        SELECT
            ct.ChiTietDonHangID,
            ct.SanPhamID,
            ct.SizeID,
            ct.SoLuong,
            ct.DonGia,
            sp.TenSanPham,
            sz.GiaTriSize,
            (ct.SoLuong * ct.DonGia) AS ThanhTien,
            ISNULL(tk.SoLuong, 0) AS TonKhoHienTai
        FROM CHITIET_DONHANG ct
        INNER JOIN SANPHAM sp ON sp.SanPhamID = ct.SanPhamID
        INNER JOIN SIZE sz ON sz.SizeID = ct.SizeID
        LEFT JOIN TONKHO tk ON tk.SanPhamID = ct.SanPhamID AND tk.SizeID = ct.SizeID
        WHERE ct.DonHangID = ?
        ORDER BY ct.ChiTietDonHangID ASC
        """,
        (donhang_id,)
    )
    return donhang_rows[0], chi_tiets


def _render_admin_order_detail(donhang, chi_tiets, error=None):
    checks = _evaluate_order_for_admin(donhang, chi_tiets)
    allowed_statuses = _get_allowed_next_statuses(getattr(donhang, 'TrangThai', ''))
    payment_status_label = _get_payment_status_label(getattr(donhang, 'TrangThaiThanhToan', ''), getattr(donhang, 'PhuongThuc', ''))
    return render_template(
        'admin/donhang/chitiet.html',
        donhang=donhang,
        chi_tiets=chi_tiets,
        statuses=_get_order_statuses(),
        allowed_statuses=allowed_statuses,
        payment_status_label=payment_status_label,
        checks=checks,
        error=error
    )


@admin_bp.before_request
def _admin_guard():
    # Public admin page: login only.
    if request.endpoint in ('admin.login', 'admin.static'):
        return None

    if not _require_admin():
        return redirect(url_for('admin.login'))

    return None


@admin_bp.context_processor
def _inject_admin_template_context():
    return {
        'admin_username': session.get('admin', 'Admin')
    }


@admin_bp.route('/admin')
def admin_root():

    if _require_admin():
        return redirect(url_for('admin.dashboard'))

    return redirect(url_for('admin.login'))


# =============================
# TRANG LOGIN ADMIN
# =============================
@admin_bp.route('/admin/login', methods=['GET', 'POST'])
def login():

    # Nếu đã đăng nhập rồi thì vào dashboard
    if 'admin' in session:
        return redirect(url_for('admin.dashboard'))

    if request.method == 'POST':

        username = (request.form.get('username') or '').strip()
        password = (request.form.get('password') or '').strip()

        # SỬA ĐÚNG TÊN CỘT SQL
        sql = "SELECT * FROM ADMIN WHERE TenDangNhap=? AND MatKhau=?"
        admin = lay_du_lieu(sql, (username, password))

        if len(admin) > 0:
            session['admin'] = username
            return redirect(url_for('admin.dashboard'))

        return render_template(
            "admin/login.html",
            error="Sai tài khoản hoặc mật khẩu"
        )

    return render_template("admin/login.html")


# =============================
# DASHBOARD
# =============================
@admin_bp.route('/admin/dashboard')
def dashboard():
    if not _require_admin():
        return redirect(url_for('admin.login'))

    from datetime import date as _date

    # 1. Summary stats
    s_rows = lay_du_lieu("""
        SELECT
            ISNULL(SUM(CASE WHEN TrangThai != N'Đã hủy' THEN TongTien ELSE 0 END), 0) AS TongDoanhThu,
            COUNT(*) AS TongDonHang,
            SUM(CASE WHEN TrangThai = N'Đang giao' THEN 1 ELSE 0 END) AS DangGiao,
            SUM(CASE WHEN TrangThai = N'Đã giao' THEN 1 ELSE 0 END) AS DaGiao,
            SUM(CASE WHEN TrangThai != N'Đã hủy' THEN 1 ELSE 0 END) AS DonKhongHuy
        FROM DONHANG
    """)
    s = s_rows[0] if s_rows else None
    tong_doanh_thu = int(s.TongDoanhThu) if s else 0
    tong_don_hang = s.TongDonHang if s else 0
    dang_giao = s.DangGiao if s else 0
    ty_le = round(s.DaGiao / s.DonKhongHuy * 100, 1) if s and s.DonKhongHuy and s.DonKhongHuy > 0 else 0.0

    # 2. Revenue chart — last 6 months (non-cancelled orders)
    rev_rows = lay_du_lieu("""
        SELECT
            YEAR(NgayDat) AS Nam,
            MONTH(NgayDat) AS Thang,
            ISNULL(SUM(TongTien), 0) AS DoanhThu
        FROM DONHANG
        WHERE TrangThai != N'Đã hủy'
          AND NgayDat >= DATEADD(MONTH, -5, DATEFROMPARTS(YEAR(GETDATE()), MONTH(GETDATE()), 1))
        GROUP BY YEAR(NgayDat), MONTH(NgayDat)
        ORDER BY Nam ASC, Thang ASC
    """)
    rev_map = {(int(r.Nam), int(r.Thang)): float(r.DoanhThu) for r in rev_rows}

    today = _date.today()
    chart_months = []
    chart_data = []
    for i in range(5, -1, -1):
        m = today.month - i
        y = today.year
        while m <= 0:
            m += 12
            y -= 1
        chart_months.append(f'Tháng {m}')
        chart_data.append(rev_map.get((y, m), 0))

    # 3. Top 5 best-selling products
    san_pham_ban_chay = lay_du_lieu("""
        SELECT TOP 5
            sp.SanPhamID,
            sp.TenSanPham,
            sp.Gia,
            SUM(ct.SoLuong) AS TongBan,
            (
                SELECT TOP 1 ha.UrlAnh
                FROM HINHANH_SANPHAM ha
                WHERE ha.SanPhamID = sp.SanPhamID AND ha.LaAnhChinh = 1
                ORDER BY ha.HinhAnhID DESC
            ) AS UrlAnh
        FROM CHITIET_DONHANG ct
        INNER JOIN SANPHAM sp ON sp.SanPhamID = ct.SanPhamID
        INNER JOIN DONHANG dh ON dh.DonHangID = ct.DonHangID
        WHERE dh.TrangThai != N'Đã hủy'
        GROUP BY sp.SanPhamID, sp.TenSanPham, sp.Gia
        ORDER BY TongBan DESC
    """)

    # 4. Latest 10 orders
    don_hang_moi = lay_du_lieu("""
        SELECT TOP 10
            dh.DonHangID,
            dh.NgayDat,
            dh.TongTien,
            dh.TrangThai,
            kh.HoTen,
            kh.Email
        FROM DONHANG dh
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dh.KhachHangID
        ORDER BY dh.DonHangID DESC
    """)

    selected_chat_range = (request.args.get('chat_range') or '30').strip().lower()
    chatbot_logs = _load_chatbot_logs(max_lines=3000)
    chatbot_logs, selected_chat_range = _filter_chatbot_logs_by_range(chatbot_logs, selected_chat_range)
    chatbot_insights = _build_chatbot_insights(chatbot_logs)

    return render_template(
        "admin/dashboard.html",
        tong_doanh_thu=tong_doanh_thu,
        tong_don_hang=tong_don_hang,
        dang_giao=dang_giao,
        ty_le_chuyen_doi=ty_le,
        chart_months=chart_months,
        chart_data=chart_data,
        san_pham_ban_chay=san_pham_ban_chay,
        don_hang_moi=don_hang_moi,
        chatbot_insights=chatbot_insights,
        selected_chat_range=selected_chat_range,
        now=today.strftime('%d/%m/%Y'),
        admin_username=session.get('admin', 'Admin'),
    )


@admin_bp.route('/admin/dashboard/chatbot-insights')
def dashboard_chatbot_insights():
    if not _require_admin():
        return jsonify({'error': 'unauthorized'}), 401

    selected_chat_range = (request.args.get('chat_range') or '30').strip().lower()
    chatbot_logs = _load_chatbot_logs(max_lines=3000)
    chatbot_logs, selected_chat_range = _filter_chatbot_logs_by_range(chatbot_logs, selected_chat_range)
    chatbot_insights = _build_chatbot_insights(chatbot_logs)

    return render_template(
        'admin/_chatbot_insights.html',
        chatbot_insights=chatbot_insights,
        selected_chat_range=selected_chat_range,
    )


@admin_bp.route('/admin/chatbot/config-check')
def chatbot_config_check():
    if not _require_admin():
        return redirect(url_for('admin.login'))

    status = _build_chatbot_config_status()
    return render_template(
        'admin/chatbot_config_check.html',
        status=status,
        admin_username=session.get('admin', 'Admin'),
    )


@admin_bp.route('/admin/sanpham')
def sanpham_root():

    return redirect(url_for('admin.danhsach_sanpham'))


# =============================
# DANH SÁCH SẢN PHẨM
# =============================
@admin_bp.route('/admin/sanpham/danhsach')
def danhsach_sanpham():

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql = """
    SELECT
        sp.SanPhamID,
        sp.TenSanPham,
        sp.MoTa,
        sp.Gia,
        sp.DanhMucID,
        sp.TrangThai,
        sp.NgayTao,
        dm.TenDanhMuc,
        (
            SELECT TOP 1 ha.UrlAnh
            FROM HINHANH_SANPHAM ha
            WHERE ha.SanPhamID = sp.SanPhamID AND ha.LaAnhChinh = 1
            ORDER BY ha.HinhAnhID DESC
        ) AS UrlAnhChinh,
        ISNULL((
            SELECT SUM(tk.SoLuong)
            FROM TONKHO tk
            WHERE tk.SanPhamID = sp.SanPhamID
        ), 0) AS TongTonKho
    FROM SANPHAM sp
    INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
    ORDER BY sp.SanPhamID DESC
    """
    sanphams = lay_du_lieu(sql)

    return render_template(
        "admin/sanpham/danhsach.html",
        sanphams=sanphams
    )


@admin_bp.route('/admin/sanpham/them', methods=['GET', 'POST'])
def them_sanpham():

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql_danhmuc = "SELECT DanhMucID, TenDanhMuc FROM DANHMUC WHERE TrangThai = 1 ORDER BY TenDanhMuc"
    danhmucs = lay_du_lieu(sql_danhmuc)

    if request.method == 'POST':
        ten = (request.form.get('ten') or '').strip()
        mota = (request.form.get('mota') or '').strip()
        gia_raw = (request.form.get('gia') or '').strip()
        danhmuc_raw = (request.form.get('danhmuc') or '').strip()
        url_anh = (request.form.get('url_anh') or '').strip()
        url_anh_phu_raw = (request.form.get('url_anh_phu') or '').strip()
        url_anh_phu_list = _parse_secondary_image_urls(url_anh_phu_raw, url_anh)

        error = None
        try:
            gia = float(gia_raw)
        except ValueError:
            gia = 0
            error = 'Giá sản phẩm không hợp lệ.'

        try:
            danhmuc_id = int(danhmuc_raw)
        except ValueError:
            danhmuc_id = 0
            error = 'Danh mục không hợp lệ.'

        if not ten:
            error = 'Tên sản phẩm không được để trống.'
        elif gia <= 0:
            error = 'Giá sản phẩm phải lớn hơn 0.'
        elif danhmuc_id <= 0:
            error = 'Danh mục không hợp lệ.'

        if error:
            return render_template(
                'admin/sanpham/them.html',
                danhmucs=danhmucs,
                error=error,
                form_data={
                    'ten': ten,
                    'mota': mota,
                    'gia': gia_raw,
                    'danhmuc': danhmuc_raw,
                    'url_anh': url_anh,
                    'url_anh_phu': url_anh_phu_raw,
                }
            )

        sql_insert = """
        INSERT INTO SANPHAM (TenSanPham, MoTa, Gia, DanhMucID, TrangThai)
        OUTPUT INSERTED.SanPhamID
        VALUES (?, ?, ?, ?, 1)
        """
        insert_result = lay_du_lieu(sql_insert, (ten, mota, gia, danhmuc_id))

        if len(insert_result) == 0:
            return render_template(
                'admin/sanpham/them.html',
                danhmucs=danhmucs,
                error='Không thể tạo sản phẩm mới.',
                form_data={
                    'ten': ten,
                    'mota': mota,
                    'gia': gia_raw,
                    'danhmuc': danhmuc_raw,
                    'url_anh': url_anh,
                    'url_anh_phu': url_anh_phu_raw,
                }
            )

        sanpham_id = int(insert_result[0][0])

        if url_anh:
            sql_insert_anh = """
            INSERT INTO HINHANH_SANPHAM (SanPhamID, UrlAnh, LaAnhChinh)
            VALUES (?, ?, 1)
            """
            thuc_thi(sql_insert_anh, (sanpham_id, url_anh))

        for url_anh_phu in url_anh_phu_list:
            thuc_thi(
                "INSERT INTO HINHANH_SANPHAM (SanPhamID, UrlAnh, LaAnhChinh) VALUES (?, ?, 0)",
                (sanpham_id, url_anh_phu)
            )

        return redirect(url_for('admin.danhsach_sanpham'))

    return render_template(
        'admin/sanpham/them.html',
        danhmucs=danhmucs,
        error=None,
        form_data={'url_anh_phu': ''}
    )


@admin_bp.route('/admin/sanpham/sua/<int:sanpham_id>', methods=['GET', 'POST'])
def sua_sanpham(sanpham_id):

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql_sp = """
    SELECT
        sp.SanPhamID,
        sp.TenSanPham,
        sp.MoTa,
        sp.Gia,
        sp.DanhMucID,
        sp.TrangThai,
        (
            SELECT TOP 1 ha.UrlAnh
            FROM HINHANH_SANPHAM ha
            WHERE ha.SanPhamID = sp.SanPhamID AND ha.LaAnhChinh = 1
            ORDER BY ha.HinhAnhID DESC
        ) AS UrlAnhChinh
    FROM SANPHAM sp
    WHERE SanPhamID = ?
    """
    sanphams = lay_du_lieu(sql_sp, (sanpham_id,))
    if len(sanphams) == 0:
        return redirect(url_for('admin.danhsach_sanpham'))

    sp = sanphams[0]
    sql_danhmuc = "SELECT DanhMucID, TenDanhMuc FROM DANHMUC ORDER BY TenDanhMuc"
    danhmucs = lay_du_lieu(sql_danhmuc)

    hinh_anh_phu_rows = lay_du_lieu(
        """
        SELECT UrlAnh
        FROM HINHANH_SANPHAM
        WHERE SanPhamID = ? AND LaAnhChinh = 0
        ORDER BY HinhAnhID ASC
        """,
        (sanpham_id,)
    )
    hinh_anh_phu_text = "\n".join([row.UrlAnh for row in hinh_anh_phu_rows])

    if request.method == 'POST':
        ten = (request.form.get('ten') or '').strip()
        mota = (request.form.get('mota') or '').strip()
        gia_raw = (request.form.get('gia') or '').strip()
        danhmuc_raw = (request.form.get('danhmuc') or '').strip()
        url_anh = (request.form.get('url_anh') or '').strip()
        url_anh_phu_raw = (request.form.get('url_anh_phu') or '').strip()
        url_anh_phu_list = _parse_secondary_image_urls(url_anh_phu_raw, url_anh)
        trangthai = 1 if request.form.get('trangthai') == '1' else 0

        error = None
        try:
            gia = float(gia_raw)
        except ValueError:
            gia = 0
            error = 'Giá sản phẩm không hợp lệ.'

        try:
            danhmuc_id = int(danhmuc_raw)
        except ValueError:
            danhmuc_id = 0
            error = 'Danh mục không hợp lệ.'

        if not ten:
            error = 'Tên sản phẩm không được để trống.'
        elif gia <= 0:
            error = 'Giá sản phẩm phải lớn hơn 0.'
        elif danhmuc_id <= 0:
            error = 'Danh mục không hợp lệ.'

        if error:
            return render_template(
                'admin/sanpham/sua.html',
                sp=sp,
                danhmucs=danhmucs,
                error=error,
                form_data={
                    'ten': ten,
                    'mota': mota,
                    'gia': gia_raw,
                    'danhmuc': danhmuc_raw,
                    'url_anh': url_anh,
                    'url_anh_phu': url_anh_phu_raw,
                    'trangthai': str(trangthai),
                }
            )

        conn = ket_noi_sqlserver()
        if conn is None:
            return render_template(
                'admin/sanpham/sua.html',
                sp=sp,
                danhmucs=danhmucs,
                error='Không thể kết nối cơ sở dữ liệu để lưu sản phẩm.',
                form_data={
                    'ten': ten,
                    'mota': mota,
                    'gia': gia_raw,
                    'danhmuc': danhmuc_raw,
                    'url_anh': url_anh,
                    'url_anh_phu': url_anh_phu_raw,
                    'trangthai': str(trangthai),
                }
            )

        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                UPDATE SANPHAM
                SET TenSanPham = ?,
                    MoTa = ?,
                    Gia = ?,
                    DanhMucID = ?,
                    TrangThai = ?
                WHERE SanPhamID = ?
                """,
                (ten, mota, gia, danhmuc_id, trangthai, sanpham_id)
            )

            if url_anh:
                cursor.execute(
                    """
                    SELECT TOP 1 HinhAnhID
                    FROM HINHANH_SANPHAM
                    WHERE SanPhamID = ? AND LaAnhChinh = 1
                    ORDER BY HinhAnhID DESC
                    """,
                    (sanpham_id,)
                )
                current_main_image = cursor.fetchone()

                if current_main_image:
                    cursor.execute(
                        "UPDATE HINHANH_SANPHAM SET UrlAnh = ?, LaAnhChinh = 1 WHERE HinhAnhID = ?",
                        (url_anh, int(current_main_image.HinhAnhID))
                    )
                else:
                    cursor.execute(
                        "INSERT INTO HINHANH_SANPHAM (SanPhamID, UrlAnh, LaAnhChinh) VALUES (?, ?, 1)",
                        (sanpham_id, url_anh)
                    )

            cursor.execute("DELETE FROM HINHANH_SANPHAM WHERE SanPhamID = ? AND LaAnhChinh = 0", (sanpham_id,))
            for url_anh_phu in url_anh_phu_list:
                cursor.execute(
                    "INSERT INTO HINHANH_SANPHAM (SanPhamID, UrlAnh, LaAnhChinh) VALUES (?, ?, 0)",
                    (sanpham_id, url_anh_phu)
                )

            conn.commit()
        except Exception:
            conn.rollback()
            return render_template(
                'admin/sanpham/sua.html',
                sp=sp,
                danhmucs=danhmucs,
                error='Lưu sản phẩm thất bại. Vui lòng kiểm tra lại dữ liệu và thử lại.',
                form_data={
                    'ten': ten,
                    'mota': mota,
                    'gia': gia_raw,
                    'danhmuc': danhmuc_raw,
                    'url_anh': url_anh,
                    'url_anh_phu': url_anh_phu_raw,
                    'trangthai': str(trangthai),
                }
            )
        finally:
            conn.close()

        return redirect(url_for('admin.danhsach_sanpham'))

    return render_template(
        'admin/sanpham/sua.html',
        sp=sp,
        danhmucs=danhmucs,
        error=None,
        form_data={
            'url_anh': sp.UrlAnhChinh or '',
            'url_anh_phu': hinh_anh_phu_text,
        }
    )


@admin_bp.route('/admin/sanpham/xoa/<int:sanpham_id>', methods=['POST'])
def xoa_sanpham(sanpham_id):

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql_delete = "DELETE FROM SANPHAM WHERE SanPhamID = ?"
    thuc_thi(sql_delete, (sanpham_id,))

    return redirect(url_for('admin.danhsach_sanpham'))


# =============================
# DANH SÁCH DANH MỤC
# =============================
@admin_bp.route('/admin/danhmuc')
@admin_bp.route('/admin/danhmuc/danhsach')
def danhsach_danhmuc():

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql = """
    SELECT
        dm.DanhMucID,
        dm.TenDanhMuc,
        dm.TrangThai,
        COUNT(sp.SanPhamID) AS SoLuongSanPham
    FROM DANHMUC dm
    LEFT JOIN SANPHAM sp ON sp.DanhMucID = dm.DanhMucID
    GROUP BY dm.DanhMucID, dm.TenDanhMuc, dm.TrangThai
    ORDER BY dm.DanhMucID DESC
    """
    danhmucs = lay_du_lieu(sql)

    return render_template(
        "admin/danhmuc/danhsach.html",
        danhmucs=danhmucs
    )


@admin_bp.route('/admin/danhmuc/them', methods=['GET', 'POST'])
def them_danhmuc():

    if not _require_admin():
        return redirect(url_for('admin.login'))

    if request.method == 'POST':
        ten = (request.form.get('ten') or '').strip()

        error = None
        if not ten:
            error = 'Tên danh mục không được để trống.'

        if error:
            return render_template(
                'admin/danhmuc/them.html',
                error=error,
                form_data={'ten': ten}
            )

        sql_insert = "INSERT INTO DANHMUC (TenDanhMuc, TrangThai) VALUES (?, 1)"
        thuc_thi(sql_insert, (ten,))

        return redirect(url_for('admin.danhsach_danhmuc'))

    return render_template('admin/danhmuc/them.html', error=None, form_data={})


@admin_bp.route('/admin/danhmuc/sua/<int:danhmuc_id>', methods=['GET', 'POST'])
def sua_danhmuc(danhmuc_id):

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql_dm = "SELECT DanhMucID, TenDanhMuc, TrangThai FROM DANHMUC WHERE DanhMucID = ?"
    danhmucs = lay_du_lieu(sql_dm, (danhmuc_id,))
    if len(danhmucs) == 0:
        return redirect(url_for('admin.danhsach_danhmuc'))

    dm = danhmucs[0]

    if request.method == 'POST':
        ten = (request.form.get('ten') or '').strip()
        trangthai = 1 if request.form.get('trangthai') == '1' else 0

        error = None
        if not ten:
            error = 'Tên danh mục không được để trống.'

        if error:
            return render_template(
                'admin/danhmuc/sua.html',
                dm=dm,
                error=error,
                form_data={
                    'ten': ten,
                    'trangthai': str(trangthai)
                }
            )

        sql_update = "UPDATE DANHMUC SET TenDanhMuc = ?, TrangThai = ? WHERE DanhMucID = ?"
        thuc_thi(sql_update, (ten, trangthai, danhmuc_id))

        return redirect(url_for('admin.danhsach_danhmuc'))

    return render_template(
        'admin/danhmuc/sua.html',
        dm=dm,
        error=None,
        form_data={}
    )


@admin_bp.route('/admin/danhmuc/xoa/<int:danhmuc_id>', methods=['POST'])
def xoa_danhmuc(danhmuc_id):

    if not _require_admin():
        return redirect(url_for('admin.login'))

    # Kiểm tra xem danh mục có sản phẩm không
    sql_check = "SELECT COUNT(*) AS SoLuong FROM SANPHAM WHERE DanhMucID = ?"
    result = lay_du_lieu(sql_check, (danhmuc_id,))
    
    if len(result) > 0 and result[0].SoLuong > 0:
        # Có sản phẩm -> không cho xóa, chuyển về danh sách với thông báo
        return redirect(url_for('admin.danhsach_danhmuc') + '?error=Không thể xóa danh mục đang có sản phẩm')

    sql_delete = "DELETE FROM DANHMUC WHERE DanhMucID = ?"
    thuc_thi(sql_delete, (danhmuc_id,))

    return redirect(url_for('admin.danhsach_danhmuc'))


# =============================
# NHAP KHO
# =============================
@admin_bp.route('/admin/nhapkho')
@admin_bp.route('/admin/nhapkho/danhsach')
def danhsach_nhapkho():

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql = """
    SELECT
        nk.NhapKhoID,
        nk.NgayNhap,
        nk.GhiChu,
        ad.TenDangNhap,
        ISNULL(SUM(ct.SoLuongNhap), 0) AS TongSoLuongNhap,
        COUNT(ct.ChiTietNhapID) AS SoDongChiTiet
    FROM NHAPKHO nk
    INNER JOIN ADMIN ad ON ad.AdminID = nk.AdminID
    LEFT JOIN NHAPKHO_CHITIET ct ON ct.NhapKhoID = nk.NhapKhoID
    GROUP BY nk.NhapKhoID, nk.NgayNhap, nk.GhiChu, ad.TenDangNhap
    ORDER BY nk.NhapKhoID DESC
    """
    phieu_nhaps = lay_du_lieu(sql)

    return render_template(
        'admin/nhapkho/danhsach.html',
        phieu_nhaps=phieu_nhaps
    )


@admin_bp.route('/admin/nhapkho/them', methods=['GET', 'POST'])
def them_nhapkho():

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sanphams = lay_du_lieu(
        "SELECT SanPhamID, TenSanPham FROM SANPHAM WHERE TrangThai = 1 ORDER BY TenSanPham"
    )
    sizes = _get_sizes()

    if request.method == 'POST':
        ghi_chu = (request.form.get('ghichu') or '').strip()
        items, item_error = _parse_nhapkho_items(request.form)

        if item_error:
            tonkho_rows = lay_du_lieu("SELECT SanPhamID, SizeID, SoLuong FROM TONKHO")
            tonkho_map = {}
            for tk in tonkho_rows:
                tonkho_map[f"{int(tk.SanPhamID)}_{int(tk.SizeID)}"] = int(tk.SoLuong or 0)
            return render_template(
                'admin/nhapkho/them.html',
                sanphams=sanphams,
                sizes=sizes,
                error=item_error,
                form_data={'ghichu': ghi_chu},
                tonkho_map=tonkho_map
            )

        admin_username = session.get('admin')
        admin_id = _get_admin_id_by_username(admin_username)
        if admin_id is None:
            session.pop('admin', None)
            return redirect(url_for('admin.login'))

        sql_insert_nhapkho = """
        INSERT INTO NHAPKHO (NgayNhap, AdminID, GhiChu)
        OUTPUT INSERTED.NhapKhoID
        VALUES (GETDATE(), ?, ?)
        """
        inserted_nhapkho = lay_du_lieu(sql_insert_nhapkho, (admin_id, ghi_chu or None))
        if len(inserted_nhapkho) == 0:
            return render_template(
                'admin/nhapkho/them.html',
                sanphams=sanphams,
                sizes=sizes,
                error='Khong the tao phieu nhap kho.',
                form_data={'ghichu': ghi_chu}
            )

        nhapkho_id = int(inserted_nhapkho[0][0])

        for item in items:
            thuc_thi(
                """
                INSERT INTO NHAPKHO_CHITIET (NhapKhoID, SanPhamID, SizeID, SoLuongNhap)
                VALUES (?, ?, ?, ?)
                """,
                (nhapkho_id, item['sanpham_id'], item['size_id'], item['so_luong'])
            )

            sql_check_tonkho = "SELECT TonKhoID FROM TONKHO WHERE SanPhamID = ? AND SizeID = ?"
            tonkho_rows = lay_du_lieu(sql_check_tonkho, (item['sanpham_id'], item['size_id']))
            if len(tonkho_rows) > 0:
                thuc_thi(
                    """
                    UPDATE TONKHO
                    SET SoLuong = SoLuong + ?,
                        NgayCapNhat = GETDATE()
                    WHERE TonKhoID = ?
                    """,
                    (item['so_luong'], int(tonkho_rows[0].TonKhoID))
                )
            else:
                thuc_thi(
                    """
                    INSERT INTO TONKHO (SanPhamID, SizeID, SoLuong, NgayCapNhat)
                    VALUES (?, ?, ?, GETDATE())
                    """,
                    (item['sanpham_id'], item['size_id'], item['so_luong'])
                )

        return redirect(url_for('admin.chitiet_nhapkho', nhapkho_id=nhapkho_id))

    tonkho_rows = lay_du_lieu("SELECT SanPhamID, SizeID, SoLuong FROM TONKHO")
    tonkho_map = {}
    for tk in tonkho_rows:
        tonkho_map[f"{int(tk.SanPhamID)}_{int(tk.SizeID)}"] = int(tk.SoLuong or 0)

    return render_template(
        'admin/nhapkho/them.html',
        sanphams=sanphams,
        sizes=sizes,
        error=None,
        form_data={},
        tonkho_map=tonkho_map
    )


@admin_bp.route('/admin/nhapkho/chitiet/<int:nhapkho_id>')
def chitiet_nhapkho(nhapkho_id):

    if not _require_admin():
        return redirect(url_for('admin.login'))

    phieu_rows = lay_du_lieu(
        """
        SELECT
            nk.NhapKhoID,
            nk.NgayNhap,
            nk.GhiChu,
            ad.TenDangNhap
        FROM NHAPKHO nk
        INNER JOIN ADMIN ad ON ad.AdminID = nk.AdminID
        WHERE nk.NhapKhoID = ?
        """,
        (nhapkho_id,)
    )
    if len(phieu_rows) == 0:
        return redirect(url_for('admin.danhsach_nhapkho'))

    chi_tiets = lay_du_lieu(
        """
        SELECT
            ct.ChiTietNhapID,
            ct.SanPhamID,
            ct.SizeID,
            ct.SoLuongNhap,
            sp.TenSanPham,
            sz.GiaTriSize
        FROM NHAPKHO_CHITIET ct
        INNER JOIN SANPHAM sp ON sp.SanPhamID = ct.SanPhamID
        INNER JOIN SIZE sz ON sz.SizeID = ct.SizeID
        WHERE ct.NhapKhoID = ?
        ORDER BY ct.ChiTietNhapID ASC
        """,
        (nhapkho_id,)
    )

    return render_template(
        'admin/nhapkho/chitiet.html',
        phieu=phieu_rows[0],
        chi_tiets=chi_tiets
    )


# =============================
# DON HANG
# =============================
@admin_bp.route('/admin/donhang')
@admin_bp.route('/admin/donhang/danhsach')
def danhsach_donhang():

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql = """
    SELECT
        dh.DonHangID,
        dh.KhachHangID,
        dh.NgayDat,
        dh.TongTien,
        dh.TrangThai,
        dh.DiaChiGiao,
        dh.SoDienThoaiNhan,
        kh.HoTen,
        kh.Email,
        tt.PhuongThuc,
        tt.TrangThai AS TrangThaiThanhToan,
        ISNULL(SUM(ct.SoLuong), 0) AS TongSanPham,
        COUNT(ct.ChiTietDonHangID) AS SoDongChiTiet
    FROM DONHANG dh
    INNER JOIN KHACHHANG kh ON kh.KhachHangID = dh.KhachHangID
    LEFT JOIN THANHTOAN tt ON tt.DonHangID = dh.DonHangID
    LEFT JOIN CHITIET_DONHANG ct ON ct.DonHangID = dh.DonHangID
    GROUP BY
        dh.DonHangID,
        dh.KhachHangID,
        dh.NgayDat,
        dh.TongTien,
        dh.TrangThai,
        dh.DiaChiGiao,
        dh.SoDienThoaiNhan,
        kh.HoTen,
        kh.Email,
        tt.PhuongThuc,
        tt.TrangThai
    ORDER BY dh.DonHangID DESC
    """
    donhangs = lay_du_lieu(sql)

    return render_template(
        'admin/donhang/danhsach.html',
        donhangs=donhangs
    )


@admin_bp.route('/admin/donhang/chitiet/<int:donhang_id>')
def chitiet_donhang(donhang_id):

    if not _require_admin():
        return redirect(url_for('admin.login'))

    donhang, chi_tiets = _get_admin_order_with_items(donhang_id)
    if not donhang:
        return redirect(url_for('admin.danhsach_donhang'))

    return _render_admin_order_detail(donhang, chi_tiets, error=None)


@admin_bp.route('/admin/donhang/capnhat-trangthai/<int:donhang_id>', methods=['POST'])
def capnhat_trangthai_donhang(donhang_id):

    if not _require_admin():
        return redirect(url_for('admin.login'))

    trang_thai = (request.form.get('trangthai') or '').strip()
    valid_statuses = _get_order_statuses()

    donhang, chi_tiets = _get_admin_order_with_items(donhang_id)
    if not donhang:
        return redirect(url_for('admin.danhsach_donhang'))

    if trang_thai not in valid_statuses:
        return _render_admin_order_detail(donhang, chi_tiets, error='Trạng thái đơn hàng không hợp lệ.')

    current_status = (donhang.TrangThai or '').strip()
    if not _is_valid_order_transition(current_status, trang_thai):
        return _render_admin_order_detail(
            donhang,
            chi_tiets,
            error=f"Không thể chuyển trạng thái từ '{current_status}' sang '{trang_thai}'."
        )

    checks = _evaluate_order_for_admin(donhang, chi_tiets)
    if trang_thai == 'Đã xác nhận' and not (checks['shipping_ok'] and checks['stock_ok']):
        return _render_admin_order_detail(
            donhang,
            chi_tiets,
            error='Đơn hàng chưa đủ điều kiện xác nhận. Vui lòng kiểm tra thông tin giao hàng và tồn kho.'
        )

    if trang_thai == 'Đã xác nhận' and _normalize_payment_method(getattr(donhang, 'PhuongThuc', '')) == 'Chuyển khoản':
        current_payment_status = (getattr(donhang, 'TrangThaiThanhToan', '') or '').strip()
        if current_payment_status != 'Đã thanh toán':
            return _render_admin_order_detail(
                donhang,
                chi_tiets,
                error='Đơn chuyển khoản chưa được xác nhận thanh toán.'
            )

    if trang_thai == 'Đã hủy' and current_status != 'Đã hủy':
        if not _restore_stock_for_cancelled_order(donhang_id):
            return _render_admin_order_detail(
                donhang,
                chi_tiets,
                error='Không thể hoàn tồn kho khi hủy đơn. Vui lòng thử lại.'
            )

    thuc_thi(
        "UPDATE DONHANG SET TrangThai = ? WHERE DonHangID = ?",
        (trang_thai, donhang_id)
    )

    if trang_thai == 'Đã giao' and current_status != 'Đã giao':
        _mark_cod_payment_as_paid_if_needed(donhang_id)
        _send_delivered_order_email_if_needed(donhang_id)
    if trang_thai == 'Đã hủy' and current_status != 'Đã hủy':
        _sync_payment_status_for_cancelled_order(donhang_id)
        _sync_shipping_cancel_for_order(donhang_id)
        _send_cancelled_order_email_if_needed(donhang_id)

    # Lấy KhachHangID để cập nhật hạng thành viên
    kh_rows = lay_du_lieu("SELECT KhachHangID FROM DONHANG WHERE DonHangID = ?", (donhang_id,))
    if len(kh_rows) > 0:
        _cap_nhat_hang_thanh_vien(kh_rows[0].KhachHangID)

    # Tự động tạo vận chuyển khi đơn hàng được xác nhận
    if trang_thai == 'Đã xác nhận':
        # Kiểm tra đã tồn tại vận chuyển chưa
        existing_vc = lay_du_lieu("SELECT VanChuyenID FROM VANCHUYEN WHERE DonHangID = ?", (donhang_id,))
        
        if len(existing_vc) == 0:
            # Tạo mới vận chuyển với thông tin mặc định
            thuc_thi(
                """
                INSERT INTO VANCHUYEN (DonHangID, DonViVanChuyen, MaVanDon, TrangThaiHienTai)
                VALUES (?, N'WEBGIAYDA Express', ?, N'Chờ lấy hàng')
                """,
                (donhang_id, generate_tracking_code(donhang_id))
            )
            
            # Lấy VanChuyenID vừa tạo và thêm lịch sử
            new_vc = lay_du_lieu("SELECT VanChuyenID FROM VANCHUYEN WHERE DonHangID = ?", (donhang_id,))
            if len(new_vc) > 0:
                thuc_thi(
                    """
                    INSERT INTO VANCHUYEN_LICHSU (VanChuyenID, TrangThai, GhiChu)
                    VALUES (?, N'Chờ lấy hàng', N'Đơn hàng đã được xác nhận')
                    """,
                    (new_vc[0].VanChuyenID,)
                )

    return redirect(url_for('admin.chitiet_donhang', donhang_id=donhang_id))


@admin_bp.route('/admin/donhang/capnhat-thanhtoan/<int:donhang_id>', methods=['POST'])
def capnhat_thanhtoan_donhang(donhang_id):

    if not _require_admin():
        return redirect(url_for('admin.login'))

    donhang, chi_tiets = _get_admin_order_with_items(donhang_id)
    if not donhang:
        return redirect(url_for('admin.danhsach_donhang'))

    if (getattr(donhang, 'TrangThai', '') or '').strip() == 'Đã hủy':
        return _render_admin_order_detail(donhang, chi_tiets, error='Không thể cập nhật thanh toán cho đơn đã hủy.')

    phuong_thuc = _normalize_payment_method(getattr(donhang, 'PhuongThuc', ''))
    ma_giao_dich = (request.form.get('ma_giao_dich') or '').strip()
    ma_tham_chieu_he_thong = (getattr(donhang, 'MaGiaoDich', '') or '').strip()

    if phuong_thuc == 'Chuyển khoản':
        trang_thai_hien_tai = (getattr(donhang, 'TrangThaiThanhToan', '') or '').strip()
        if trang_thai_hien_tai != 'Chờ xác nhận':
            return _render_admin_order_detail(donhang, chi_tiets, error='Khách chưa xác nhận đã chuyển khoản. Vui lòng chờ khách bấm "Tôi đã chuyển khoản".')
        if not ma_tham_chieu_he_thong:
            return _render_admin_order_detail(donhang, chi_tiets, error='Đơn chuyển khoản thiếu mã tham chiếu hệ thống.')
        if not ma_giao_dich:
            return _render_admin_order_detail(donhang, chi_tiets, error='Vui lòng nhập mã tham chiếu nhận từ giao dịch ngân hàng để đối soát.')
        if ma_giao_dich.lower() != ma_tham_chieu_he_thong.lower():
            return _render_admin_order_detail(donhang, chi_tiets, error='Mã đối soát không khớp mã tham chiếu của đơn hàng.')

    if not _mark_order_payment_as_paid(donhang_id, ma_giao_dich):
        return _render_admin_order_detail(donhang, chi_tiets, error='Không thể cập nhật trạng thái thanh toán.')

    flash('Đã xác nhận thanh toán cho đơn hàng.', 'success')
    return redirect(url_for('admin.chitiet_donhang', donhang_id=donhang_id))


@admin_bp.route('/admin/donhang/tuchoi-thanhtoan/<int:donhang_id>', methods=['POST'])
def tuchoi_thanhtoan_donhang(donhang_id):

    if not _require_admin():
        return redirect(url_for('admin.login'))

    donhang, chi_tiets = _get_admin_order_with_items(donhang_id)
    if not donhang:
        return redirect(url_for('admin.danhsach_donhang'))

    if (getattr(donhang, 'TrangThai', '') or '').strip() == 'Đã hủy':
        return _render_admin_order_detail(donhang, chi_tiets, error='Không thể từ chối thanh toán cho đơn đã hủy.')

    if _normalize_payment_method(getattr(donhang, 'PhuongThuc', '')) != 'Chuyển khoản':
        return _render_admin_order_detail(donhang, chi_tiets, error='Chỉ áp dụng từ chối đối soát cho đơn chuyển khoản.')

    rejection_reason = (request.form.get('ly_do_tu_choi') or '').strip()
    if not rejection_reason:
        return _render_admin_order_detail(donhang, chi_tiets, error='Vui lòng nhập lý do từ chối đối soát.')

    if not _reject_order_payment_reconciliation(donhang_id, rejection_reason):
        return _render_admin_order_detail(donhang, chi_tiets, error='Không thể cập nhật trạng thái từ chối đối soát ở bước hiện tại.')

    flash(f'Đã từ chối đối soát. Lý do: {rejection_reason}', 'success')
    return redirect(url_for('admin.chitiet_donhang', donhang_id=donhang_id))


# =============================
# DANH SÁCH TỒN KHO
# =============================
@admin_bp.route('/admin/tonkho')
@admin_bp.route('/admin/tonkho/danhsach')
def danhsach_tonkho():

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql = """
    SELECT
        tk.TonKhoID,
        tk.SanPhamID,
        tk.SizeID,
        tk.SoLuong,
        tk.NgayCapNhat,
        sp.TenSanPham,
        sz.GiaTriSize,
        dm.TenDanhMuc
    FROM TONKHO tk
    INNER JOIN SANPHAM sp ON sp.SanPhamID = tk.SanPhamID
    INNER JOIN SIZE sz ON sz.SizeID = tk.SizeID
    INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
    ORDER BY tk.NgayCapNhat DESC, sp.TenSanPham ASC, sz.GiaTriSize ASC
    """
    tonkhos = lay_du_lieu(sql)

    return render_template(
        "admin/tonkho/danhsach.html",
        tonkhos=tonkhos
    )


@admin_bp.route('/admin/tonkho/them', methods=['GET', 'POST'])
def them_tonkho():

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql_sanpham = "SELECT SanPhamID, TenSanPham FROM SANPHAM WHERE TrangThai = 1 ORDER BY TenSanPham"
    sanphams = lay_du_lieu(sql_sanpham)
    sizes = _get_sizes()

    if request.method == 'POST':
        sanpham_raw = (request.form.get('sanpham') or '').strip()
        size_raw = (request.form.get('size') or '').strip()
        soluong_raw = (request.form.get('soluong') or '').strip()

        error = None
        try:
            sanpham_id = int(sanpham_raw)
        except ValueError:
            sanpham_id = 0
            error = 'Sản phẩm không hợp lệ.'

        try:
            size_id = int(size_raw)
        except ValueError:
            size_id = 0
            error = 'Size không hợp lệ.'

        try:
            soluong = int(soluong_raw)
        except ValueError:
            soluong = -1
            error = 'Số lượng không hợp lệ.'

        if sanpham_id <= 0:
            error = 'Vui lòng chọn sản phẩm.'
        elif size_id <= 0:
            error = 'Vui lòng chọn size.'
        elif soluong < 0:
            error = 'Số lượng phải >= 0.'

        if error:
            return render_template(
                'admin/tonkho/them.html',
                sanphams=sanphams,
                sizes=sizes,
                error=error,
                form_data={
                    'sanpham': sanpham_raw,
                    'size': size_raw,
                    'soluong': soluong_raw
                }
            )

        # Kiểm tra xem đã tồn tại chưa
        sql_check = "SELECT COUNT(*) AS SoLuong FROM TONKHO WHERE SanPhamID = ? AND SizeID = ?"
        result = lay_du_lieu(sql_check, (sanpham_id, size_id))
        
        if len(result) > 0 and result[0].SoLuong > 0:
            return render_template(
                'admin/tonkho/them.html',
                sanphams=sanphams,
                sizes=sizes,
                error='Tồn kho cho sản phẩm và size này đã tồn tại. Vui lòng sửa thay vì thêm mới.',
                form_data={
                    'sanpham': sanpham_raw,
                    'size': size_raw,
                    'soluong': soluong_raw
                }
            )

        sql_insert = """
        INSERT INTO TONKHO (SanPhamID, SizeID, SoLuong, NgayCapNhat)
        VALUES (?, ?, ?, GETDATE())
        """
        thuc_thi(sql_insert, (sanpham_id, size_id, soluong))

        return redirect(url_for('admin.danhsach_tonkho'))

    return render_template(
        'admin/tonkho/them.html',
        sanphams=sanphams,
        sizes=sizes,
        error=None,
        form_data={}
    )


@admin_bp.route('/admin/tonkho/sua/<int:tonkho_id>', methods=['GET', 'POST'])
def sua_tonkho(tonkho_id):

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql_tk = """
    SELECT
        tk.TonKhoID,
        tk.SanPhamID,
        tk.SizeID,
        tk.SoLuong,
        sp.TenSanPham,
        sz.GiaTriSize
    FROM TONKHO tk
    INNER JOIN SANPHAM sp ON sp.SanPhamID = tk.SanPhamID
    INNER JOIN SIZE sz ON sz.SizeID = tk.SizeID
    WHERE tk.TonKhoID = ?
    """
    tonkhos = lay_du_lieu(sql_tk, (tonkho_id,))
    if len(tonkhos) == 0:
        return redirect(url_for('admin.danhsach_tonkho'))

    tk = tonkhos[0]

    if request.method == 'POST':
        soluong_raw = (request.form.get('soluong') or '').strip()

        error = None
        try:
            soluong = int(soluong_raw)
        except ValueError:
            soluong = -1
            error = 'Số lượng không hợp lệ.'

        if soluong < 0:
            error = 'Số lượng phải >= 0.'

        if error:
            return render_template(
                'admin/tonkho/sua.html',
                tk=tk,
                error=error,
                form_data={'soluong': soluong_raw}
            )

        sql_update = """
        UPDATE TONKHO
        SET SoLuong = ?,
            NgayCapNhat = GETDATE()
        WHERE TonKhoID = ?
        """
        thuc_thi(sql_update, (soluong, tonkho_id))

        return redirect(url_for('admin.danhsach_tonkho'))

    return render_template(
        'admin/tonkho/sua.html',
        tk=tk,
        error=None,
        form_data={}
    )


@admin_bp.route('/admin/tonkho/xoa/<int:tonkho_id>', methods=['POST'])
def xoa_tonkho(tonkho_id):

    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql_delete = "DELETE FROM TONKHO WHERE TonKhoID = ?"
    thuc_thi(sql_delete, (tonkho_id,))

    return redirect(url_for('admin.danhsach_tonkho'))


# =============================
# KHÁCH HÀNG
# =============================
@admin_bp.route('/admin/khachhang')
@admin_bp.route('/admin/khachhang/danhsach')
def danhsach_khachhang():
    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql = """
    SELECT 
        kh.KhachHangID,
        kh.Email,
        kh.HoTen,
        kh.DienThoai,
        kh.DiaChi,
        kh.HangThanhVien,
        kh.NgayDangKy,
        kh.TrangThai,
        COUNT(DISTINCT dh.DonHangID) AS SoDonHang,
        ISNULL(SUM(CASE WHEN dh.TrangThai != N'Đã hủy' THEN dh.TongTien ELSE 0 END), 0) AS TongChiTieu
    FROM KHACHHANG kh
    LEFT JOIN DONHANG dh ON dh.KhachHangID = kh.KhachHangID
    GROUP BY 
        kh.KhachHangID,
        kh.Email,
        kh.HoTen,
        kh.DienThoai,
        kh.DiaChi,
        kh.HangThanhVien,
        kh.NgayDangKy,
        kh.TrangThai
    ORDER BY kh.KhachHangID DESC
    """
    khachhangs = lay_du_lieu(sql)

    return render_template(
        'admin/khachhang/danhsach.html',
        khachhangs=khachhangs
    )


@admin_bp.route('/admin/khachhang/sua/<int:khachhang_id>', methods=['GET', 'POST'])
def sua_khachhang(khachhang_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql_kh = """
    SELECT KhachHangID, Email, MatKhau, HoTen, DienThoai, DiaChi, HangThanhVien, TrangThai
    FROM KHACHHANG
    WHERE KhachHangID = ?
    """
    khachhangs = lay_du_lieu(sql_kh, (khachhang_id,))
    if len(khachhangs) == 0:
        return redirect(url_for('admin.danhsach_khachhang'))

    kh = khachhangs[0]

    if request.method == 'POST':
        email = (request.form.get('email') or '').strip()
        matkhau = (request.form.get('matkhau') or '').strip()
        hoten = (request.form.get('hoten') or '').strip()
        dienthoai = (request.form.get('dienthoai') or '').strip()
        diachi = (request.form.get('diachi') or '').strip()
        trangthai = 1 if request.form.get('trangthai') == '1' else 0

        error = None
        if not email:
            error = 'Email không được để trống.'
        elif not hoten:
            error = 'Họ tên không được để trống.'
        else:
            # Kiểm tra email trùng (ngoài chính nó)
            check_sql = "SELECT KhachHangID FROM KHACHHANG WHERE Email = ? AND KhachHangID != ?"
            existing = lay_du_lieu(check_sql, (email, khachhang_id))
            if len(existing) > 0:
                error = 'Email đã được sử dụng bởi khách hàng khác.'

        if error:
            return render_template(
                'admin/khachhang/sua.html',
                kh=kh,
                error=error,
                form_data={
                    'email': email,
                    'matkhau': matkhau,
                    'hoten': hoten,
                    'dienthoai': dienthoai,
                    'diachi': diachi,
                    'trangthai': str(trangthai)
                }
            )

        # Cập nhật thông tin (không bao gồm HangThanhVien - tự động tính)
        if matkhau:
            sql_update = """
            UPDATE KHACHHANG 
            SET Email = ?, MatKhau = ?, HoTen = ?, DienThoai = ?, DiaChi = ?, TrangThai = ?
            WHERE KhachHangID = ?
            """
            thuc_thi(sql_update, (email, matkhau, hoten, dienthoai, diachi, trangthai, khachhang_id))
        else:
            sql_update = """
            UPDATE KHACHHANG 
            SET Email = ?, HoTen = ?, DienThoai = ?, DiaChi = ?, TrangThai = ?
            WHERE KhachHangID = ?
            """
            thuc_thi(sql_update, (email, hoten, dienthoai, diachi, trangthai, khachhang_id))

        # Tự động cập nhật hạng thành viên
        _cap_nhat_hang_thanh_vien(khachhang_id)

        return redirect(url_for('admin.danhsach_khachhang'))

    return render_template(
        'admin/khachhang/sua.html',
        kh=kh,
        error=None,
        form_data={}
    )


@admin_bp.route('/admin/khachhang/xoa/<int:khachhang_id>', methods=['POST'])
def xoa_khachhang(khachhang_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    # Kiểm tra khách hàng có đơn hàng không
    sql_check = "SELECT COUNT(*) AS SoLuong FROM DONHANG WHERE KhachHangID = ?"
    result = lay_du_lieu(sql_check, (khachhang_id,))
    
    if len(result) > 0 and result[0].SoLuong > 0:
        return redirect(url_for('admin.danhsach_khachhang') + '?error=Không thể xóa khách hàng đã có đơn hàng')

    sql_delete = "DELETE FROM KHACHHANG WHERE KhachHangID = ?"
    thuc_thi(sql_delete, (khachhang_id,))

    return redirect(url_for('admin.danhsach_khachhang'))


@admin_bp.route('/admin/khachhang/chitiet/<int:khachhang_id>')
def chitiet_khachhang(khachhang_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    # Lấy thông tin khách hàng
    kh_rows = lay_du_lieu(
        """
        SELECT 
            KhachHangID,
            Email,
            HoTen,
            DienThoai,
            DiaChi,
            HangThanhVien,
            NgayDangKy,
            TrangThai
        FROM KHACHHANG
        WHERE KhachHangID = ?
        """,
        (khachhang_id,)
    )

    if len(kh_rows) == 0:
        return redirect(url_for('admin.danhsach_khachhang'))

    # Lấy danh sách đơn hàng
    donhangs = lay_du_lieu(
        """
        SELECT 
            DonHangID,
            NgayDat,
            TongTien,
            TrangThai,
            DiaChiGiao
        FROM DONHANG
        WHERE KhachHangID = ?
        ORDER BY NgayDat DESC
        """,
        (khachhang_id,)
    )

    return render_template(
        'admin/khachhang/chitiet.html',
        khachhang=kh_rows[0],
        donhangs=donhangs
    )


@admin_bp.route('/admin/khachhang/capnhat-trangthai/<int:khachhang_id>', methods=['POST'])
def capnhat_trangthai_khachhang(khachhang_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    trang_thai = request.form.get('trangthai')
    
    if trang_thai not in ['0', '1']:
        return redirect(url_for('admin.chitiet_khachhang', khachhang_id=khachhang_id))

    sql = "UPDATE KHACHHANG SET TrangThai = ? WHERE KhachHangID = ?"
    thuc_thi(sql, (int(trang_thai), khachhang_id))

    return redirect(url_for('admin.chitiet_khachhang', khachhang_id=khachhang_id))


# =============================
# KHUYẾN MÃI
# =============================
@admin_bp.route('/admin/khuyenmai')
@admin_bp.route('/admin/khuyenmai/danhsach')
def danhsach_khuyenmai():
    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql = """
    SELECT 
        km.KhuyenMaiID,
        km.TenKhuyenMai,
        km.LoaiGiam,
        km.GiaTriGiam,
        km.NgayBatDau,
        km.NgayKetThuc,
        km.TrangThai,
        COUNT(spkm.SanPhamID) AS SoSanPham
    FROM KHUYENMAI km
    LEFT JOIN SANPHAM_KHUYENMAI spkm ON spkm.KhuyenMaiID = km.KhuyenMaiID
    GROUP BY 
        km.KhuyenMaiID,
        km.TenKhuyenMai,
        km.LoaiGiam,
        km.GiaTriGiam,
        km.NgayBatDau,
        km.NgayKetThuc,
        km.TrangThai
    ORDER BY km.KhuyenMaiID DESC
    """
    khuyenmais = lay_du_lieu(sql)

    return render_template(
        'admin/khuyenmai/danhsach.html',
        khuyenmais=khuyenmais
    )


@admin_bp.route('/admin/khuyenmai/them', methods=['GET', 'POST'])
def them_khuyenmai():
    if not _require_admin():
        return redirect(url_for('admin.login'))

    if request.method == 'POST':
        ten = (request.form.get('ten') or '').strip()
        loai_giam = (request.form.get('loai_giam') or '').strip()
        gia_tri = (request.form.get('gia_tri') or '').strip()
        ngay_bat_dau = (request.form.get('ngay_bat_dau') or '').strip()
        ngay_ket_thuc = (request.form.get('ngay_ket_thuc') or '').strip()

        error = None
        if not ten:
            error = 'Tên khuyến mãi không được để trống.'
        elif loai_giam not in ['PhanTram', 'TienMat']:
            error = 'Loại giảm không hợp lệ.'
        elif not gia_tri:
            error = 'Giá trị giảm không được để trống.'
        elif not ngay_bat_dau or not ngay_ket_thuc:
            error = 'Vui lòng chọn thời gian khuyến mãi.'
        else:
            try:
                gia_tri_float = float(gia_tri)
                if gia_tri_float <= 0:
                    error = 'Giá trị giảm phải lớn hơn 0.'
                elif loai_giam == 'PhanTram' and gia_tri_float > 100:
                    error = 'Phần trăm giảm không được vượt quá 100%.'
            except ValueError:
                error = 'Giá trị giảm không hợp lệ.'

        if error:
            return render_template(
                'admin/khuyenmai/them.html',
                error=error,
                form_data={
                    'ten': ten,
                    'loai_giam': loai_giam,
                    'gia_tri': gia_tri,
                    'ngay_bat_dau': ngay_bat_dau,
                    'ngay_ket_thuc': ngay_ket_thuc
                }
            )

        sql_insert = """
        INSERT INTO KHUYENMAI (TenKhuyenMai, LoaiGiam, GiaTriGiam, NgayBatDau, NgayKetThuc, TrangThai)
        VALUES (?, ?, ?, ?, ?, 1)
        """
        thuc_thi(sql_insert, (ten, loai_giam, gia_tri_float, ngay_bat_dau, ngay_ket_thuc))

        return redirect(url_for('admin.danhsach_khuyenmai'))

    return render_template('admin/khuyenmai/them.html', error=None, form_data={})


@admin_bp.route('/admin/khuyenmai/sua/<int:khuyenmai_id>', methods=['GET', 'POST'])
def sua_khuyenmai(khuyenmai_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    sql_km = """
    SELECT KhuyenMaiID, TenKhuyenMai, LoaiGiam, GiaTriGiam, NgayBatDau, NgayKetThuc, TrangThai
    FROM KHUYENMAI
    WHERE KhuyenMaiID = ?
    """
    khuyenmais = lay_du_lieu(sql_km, (khuyenmai_id,))
    if len(khuyenmais) == 0:
        return redirect(url_for('admin.danhsach_khuyenmai'))

    km = khuyenmais[0]

    if request.method == 'POST':
        ten = (request.form.get('ten') or '').strip()
        loai_giam = (request.form.get('loai_giam') or '').strip()
        gia_tri = (request.form.get('gia_tri') or '').strip()
        ngay_bat_dau = (request.form.get('ngay_bat_dau') or '').strip()
        ngay_ket_thuc = (request.form.get('ngay_ket_thuc') or '').strip()
        trangthai = 1 if request.form.get('trangthai') == '1' else 0

        error = None
        if not ten:
            error = 'Tên khuyến mãi không được để trống.'
        elif loai_giam not in ['PhanTram', 'TienMat']:
            error = 'Loại giảm không hợp lệ.'
        elif not gia_tri:
            error = 'Giá trị giảm không được để trống.'
        elif not ngay_bat_dau or not ngay_ket_thuc:
            error = 'Vui lòng chọn thời gian khuyến mãi.'
        else:
            try:
                gia_tri_float = float(gia_tri)
                if gia_tri_float <= 0:
                    error = 'Giá trị giảm phải lớn hơn 0.'
                elif loai_giam == 'PhanTram' and gia_tri_float > 100:
                    error = 'Phần trăm giảm không được vượt quá 100%.'
            except ValueError:
                error = 'Giá trị giảm không hợp lệ.'

        if error:
            return render_template(
                'admin/khuyenmai/sua.html',
                km=km,
                error=error,
                form_data={
                    'ten': ten,
                    'loai_giam': loai_giam,
                    'gia_tri': gia_tri,
                    'ngay_bat_dau': ngay_bat_dau,
                    'ngay_ket_thuc': ngay_ket_thuc,
                    'trangthai': str(trangthai)
                }
            )

        sql_update = """
        UPDATE KHUYENMAI 
        SET TenKhuyenMai = ?, LoaiGiam = ?, GiaTriGiam = ?, NgayBatDau = ?, NgayKetThuc = ?, TrangThai = ?
        WHERE KhuyenMaiID = ?
        """
        thuc_thi(sql_update, (ten, loai_giam, gia_tri_float, ngay_bat_dau, ngay_ket_thuc, trangthai, khuyenmai_id))

        return redirect(url_for('admin.danhsach_khuyenmai'))

    return render_template(
        'admin/khuyenmai/sua.html',
        km=km,
        error=None,
        form_data={}
    )


@admin_bp.route('/admin/khuyenmai/xoa/<int:khuyenmai_id>', methods=['POST'])
def xoa_khuyenmai(khuyenmai_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    # Xóa khuyến mãi (cascade sẽ tự động xóa SANPHAM_KHUYENMAI)
    sql_delete = "DELETE FROM KHUYENMAI WHERE KhuyenMaiID = ?"
    thuc_thi(sql_delete, (khuyenmai_id,))

    return redirect(url_for('admin.danhsach_khuyenmai'))


@admin_bp.route('/admin/khuyenmai/sanpham/<int:khuyenmai_id>', methods=['GET', 'POST'])
def sanpham_khuyenmai(khuyenmai_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    # Lấy thông tin khuyến mãi
    km_rows = lay_du_lieu(
        "SELECT KhuyenMaiID, TenKhuyenMai, LoaiGiam, GiaTriGiam, NgayBatDau, NgayKetThuc FROM KHUYENMAI WHERE KhuyenMaiID = ?",
        (khuyenmai_id,)
    )
    if len(km_rows) == 0:
        return redirect(url_for('admin.danhsach_khuyenmai'))

    km = km_rows[0]

    if request.method == 'POST':
        # Thêm sản phẩm vào khuyến mãi
        sanpham_ids = request.form.getlist('sanpham_ids[]')
        
        for sp_id in sanpham_ids:
            try:
                sp_id_int = int(sp_id)
                # Kiểm tra chưa tồn tại
                check_sql = "SELECT ID FROM SANPHAM_KHUYENMAI WHERE SanPhamID = ? AND KhuyenMaiID = ?"
                existing = lay_du_lieu(check_sql, (sp_id_int, khuyenmai_id))
                if len(existing) == 0:
                    sql_insert = "INSERT INTO SANPHAM_KHUYENMAI (SanPhamID, KhuyenMaiID) VALUES (?, ?)"
                    thuc_thi(sql_insert, (sp_id_int, khuyenmai_id))
            except:
                pass

        return redirect(url_for('admin.sanpham_khuyenmai', khuyenmai_id=khuyenmai_id))

    # Danh sách sản phẩm đã áp dụng
    sp_ap_dung = lay_du_lieu(
        """
        SELECT sp.SanPhamID, sp.TenSanPham, sp.Gia, dm.TenDanhMuc, spkm.ID AS LinkID
        FROM SANPHAM_KHUYENMAI spkm
        INNER JOIN SANPHAM sp ON sp.SanPhamID = spkm.SanPhamID
        INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
        WHERE spkm.KhuyenMaiID = ?
        ORDER BY sp.TenSanPham
        """,
        (khuyenmai_id,)
    )

    # Danh sách sản phẩm chưa áp dụng
    sp_chua_ap_dung = lay_du_lieu(
        """
        SELECT sp.SanPhamID, sp.TenSanPham, sp.Gia, dm.TenDanhMuc
        FROM SANPHAM sp
        INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
        WHERE sp.TrangThai = 1 
        AND sp.SanPhamID NOT IN (
            SELECT SanPhamID FROM SANPHAM_KHUYENMAI WHERE KhuyenMaiID = ?
        )
        ORDER BY sp.TenSanPham
        """,
        (khuyenmai_id,)
    )

    return render_template(
        'admin/khuyenmai/sanpham.html',
        km=km,
        sp_ap_dung=sp_ap_dung,
        sp_chua_ap_dung=sp_chua_ap_dung
    )


@admin_bp.route('/admin/khuyenmai/xoa-sanpham/<int:link_id>', methods=['POST'])
def xoa_sanpham_khuyenmai(link_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    # Lấy KhuyenMaiID trước khi xóa
    link_rows = lay_du_lieu("SELECT KhuyenMaiID FROM SANPHAM_KHUYENMAI WHERE ID = ?", (link_id,))
    
    sql_delete = "DELETE FROM SANPHAM_KHUYENMAI WHERE ID = ?"
    thuc_thi(sql_delete, (link_id,))

    if len(link_rows) > 0:
        return redirect(url_for('admin.sanpham_khuyenmai', khuyenmai_id=link_rows[0].KhuyenMaiID))
    
    return redirect(url_for('admin.danhsach_khuyenmai'))


# =============================
# QUẢN LÝ VẬN CHUYỂN
# =============================

@admin_bp.route('/admin/vanchuyen/danhsach')
def danhsach_vanchuyen():
    if not _require_admin():
        return redirect(url_for('admin.login'))

    # Lấy danh sách vận chuyển với thông tin đơn hàng
    vanchuyen_list = lay_du_lieu(
        """
        SELECT
            vc.VanChuyenID,
            vc.DonHangID,
            vc.DonViVanChuyen,
            vc.MaVanDon,
            vc.TrangThaiHienTai,
            vc.NgayTao,
            vc.NgayCapNhat,
            dh.TongTien,
            dh.TrangThai AS TrangThaiDonHang,
            dh.DiaChiGiao,
            dh.SoDienThoaiNhan,
            kh.HoTen AS TenKhachHang,
            kh.Email AS EmailKhachHang
        FROM VANCHUYEN vc
        INNER JOIN DONHANG dh ON dh.DonHangID = vc.DonHangID
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dh.KhachHangID
        ORDER BY vc.NgayCapNhat DESC, vc.VanChuyenID DESC
        """
    )

    return render_template('admin/vanchuyen/danhsach.html', vanchuyen_list=vanchuyen_list)


@admin_bp.route('/admin/vanchuyen/chitiet/<int:vanchuyen_id>')
def chitiet_vanchuyen(vanchuyen_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    # Lấy thông tin vận chuyển
    vc_rows = lay_du_lieu(
        """
        SELECT
            vc.VanChuyenID,
            vc.DonHangID,
            vc.DonViVanChuyen,
            vc.MaVanDon,
            vc.TrangThaiHienTai,
            vc.NgayTao,
            vc.NgayCapNhat,
            dh.TongTien,
            dh.TrangThai AS TrangThaiDonHang,
            dh.DiaChiGiao,
            dh.SoDienThoaiNhan,
            dh.NgayDat,
            kh.KhachHangID,
            kh.HoTen AS TenKhachHang,
            kh.Email AS EmailKhachHang,
            kh.DienThoai AS DienThoaiKhachHang
        FROM VANCHUYEN vc
        INNER JOIN DONHANG dh ON dh.DonHangID = vc.DonHangID
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dh.KhachHangID
        WHERE vc.VanChuyenID = ?
        """,
        (vanchuyen_id,)
    )

    if len(vc_rows) == 0:
        return redirect(url_for('admin.danhsach_vanchuyen'))

    # Lấy lịch sử vận chuyển
    lich_su_list = lay_du_lieu(
        """
        SELECT
            LichSuID,
            TrangThai,
            DiaDiem,
            GhiChu,
            ThoiGian
        FROM VANCHUYEN_LICHSU
        WHERE VanChuyenID = ?
        ORDER BY ThoiGian DESC
        """,
        (vanchuyen_id,)
    )

    return render_template(
        'admin/vanchuyen/chitiet.html',
        vc=vc_rows[0],
        lich_su_list=lich_su_list
    )


@admin_bp.route('/admin/vanchuyen/capnhat/<int:vanchuyen_id>', methods=['GET', 'POST'])
def capnhat_vanchuyen(vanchuyen_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    valid_statuses = [
        'Chờ lấy hàng',
        'Đang vận chuyển',
        'Đã giao',
        'Giao thất bại',
        'Đã hủy'
    ]

    if request.method == 'POST':
        trang_thai = (request.form.get('trangthai') or '').strip()
        don_vi = (request.form.get('donvi') or '').strip()
        ma_van_don = (request.form.get('mavandon') or '').strip()
        dia_diem = (request.form.get('diadiem') or '').strip()
        ghi_chu = (request.form.get('ghichu') or '').strip()
        current_vc_rows = lay_du_lieu(
            "SELECT TOP 1 DonHangID, TrangThaiHienTai FROM VANCHUYEN WHERE VanChuyenID = ?",
            (vanchuyen_id,)
        )

        if len(current_vc_rows) == 0:
            return redirect(url_for('admin.danhsach_vanchuyen'))

        current_vc = current_vc_rows[0]

        if not trang_thai or trang_thai not in valid_statuses:
            vc_rows = lay_du_lieu("SELECT * FROM VANCHUYEN WHERE VanChuyenID = ?", (vanchuyen_id,))
            
            if len(vc_rows) == 0:
                return redirect(url_for('admin.danhsach_vanchuyen'))
            
            return render_template(
                'admin/vanchuyen/capnhat.html',
                vc=vc_rows[0],
                statuses=valid_statuses,
                form_data=request.form,
                error='Vui lòng chọn trạng thái hợp lệ.'
            )

        if not don_vi:
            vc_rows = lay_du_lieu(
                """
                SELECT
                    vc.*,
                    dh.DonHangID,
                    dh.DiaChiGiao,
                    kh.HoTen AS TenKhachHang
                FROM VANCHUYEN vc
                INNER JOIN DONHANG dh ON dh.DonHangID = vc.DonHangID
                INNER JOIN KHACHHANG kh ON kh.KhachHangID = dh.KhachHangID
                WHERE vc.VanChuyenID = ?
                """,
                (vanchuyen_id,)
            )

            if len(vc_rows) == 0:
                return redirect(url_for('admin.danhsach_vanchuyen'))

            return render_template(
                'admin/vanchuyen/capnhat.html',
                vc=vc_rows[0],
                statuses=valid_statuses,
                form_data=request.form,
                error='Vui lòng nhập đơn vị vận chuyển.'
            )

        need_cancel_order = False
        is_cancel_trigger = trang_thai in ('Đã hủy', 'Giao thất bại')
        current_vc_status = (current_vc.TrangThaiHienTai or '').strip()
        if is_cancel_trigger and current_vc_status not in ('Đã hủy', 'Giao thất bại'):
            dh_rows = lay_du_lieu(
                "SELECT TOP 1 TrangThai FROM DONHANG WHERE DonHangID = ?",
                (int(current_vc.DonHangID),)
            )
            if len(dh_rows) > 0 and (dh_rows[0].TrangThai or '').strip() != 'Đã hủy':
                if not _restore_stock_for_cancelled_order(int(current_vc.DonHangID)):
                    vc_rows = lay_du_lieu("SELECT * FROM VANCHUYEN WHERE VanChuyenID = ?", (vanchuyen_id,))
                    if len(vc_rows) == 0:
                        return redirect(url_for('admin.danhsach_vanchuyen'))
                    return render_template(
                        'admin/vanchuyen/capnhat.html',
                        vc=vc_rows[0],
                        statuses=valid_statuses,
                        form_data=request.form,
                        error='Không thể hoàn tồn kho khi hủy đơn. Vui lòng thử lại.'
                    )
                need_cancel_order = True

        # Cập nhật trạng thái vận chuyển
        thuc_thi(
            """
            UPDATE VANCHUYEN
            SET DonViVanChuyen = ?,
                MaVanDon = ?,
                TrangThaiHienTai = ?,
                NgayCapNhat = GETDATE()
            WHERE VanChuyenID = ?
            """,
            (don_vi, ma_van_don, trang_thai, vanchuyen_id)
        )

        # Thêm vào lịch sử vận chuyển
        thuc_thi(
            """
            INSERT INTO VANCHUYEN_LICHSU (VanChuyenID, TrangThai, DiaDiem, GhiChu)
            VALUES (?, ?, ?, ?)
            """,
            (vanchuyen_id, trang_thai, dia_diem, ghi_chu)
        )

        if trang_thai == 'Đã giao' and (current_vc.TrangThaiHienTai or '').strip() != 'Đã giao':
            thuc_thi(
                "UPDATE DONHANG SET TrangThai = N'Đã giao' WHERE DonHangID = ?",
                (int(current_vc.DonHangID),)
            )
            _mark_cod_payment_as_paid_if_needed(int(current_vc.DonHangID))
            _send_delivered_order_email_if_needed(int(current_vc.DonHangID))
            kh_rows = lay_du_lieu("SELECT KhachHangID FROM DONHANG WHERE DonHangID = ?", (int(current_vc.DonHangID),))
            if len(kh_rows) > 0:
                _cap_nhat_hang_thanh_vien(kh_rows[0].KhachHangID)
        if need_cancel_order:
            thuc_thi(
                "UPDATE DONHANG SET TrangThai = N'Đã hủy' WHERE DonHangID = ?",
                (int(current_vc.DonHangID),)
            )
            reason = 'Giao hàng thất bại' if trang_thai == 'Giao thất bại' else None
            _send_cancelled_order_email_if_needed(int(current_vc.DonHangID), reason=reason)
            _sync_payment_status_for_cancelled_order(int(current_vc.DonHangID))
            kh_rows = lay_du_lieu("SELECT KhachHangID FROM DONHANG WHERE DonHangID = ?", (int(current_vc.DonHangID),))
            if len(kh_rows) > 0:
                _cap_nhat_hang_thanh_vien(kh_rows[0].KhachHangID)

        return redirect(url_for('admin.chitiet_vanchuyen', vanchuyen_id=vanchuyen_id))

    # GET: hiển thị form
    vc_rows = lay_du_lieu(
        """
        SELECT
            vc.*,
            dh.DonHangID,
            dh.DiaChiGiao,
            kh.HoTen AS TenKhachHang
        FROM VANCHUYEN vc
        INNER JOIN DONHANG dh ON dh.DonHangID = vc.DonHangID
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dh.KhachHangID
        WHERE vc.VanChuyenID = ?
        """,
        (vanchuyen_id,)
    )

    if len(vc_rows) == 0:
        return redirect(url_for('admin.danhsach_vanchuyen'))

    return render_template(
        'admin/vanchuyen/capnhat.html',
        vc=vc_rows[0],
        statuses=valid_statuses,
        form_data=None,
        error=None
    )


@admin_bp.route('/admin/vanchuyen/them/<int:donhang_id>', methods=['GET', 'POST'])
def them_vanchuyen(donhang_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    if request.method == 'POST':
        don_vi = (request.form.get('donvi') or '').strip()
        ma_van_don = (request.form.get('mavandon') or '').strip()

        if not don_vi:
            dh_rows = lay_du_lieu(
                """
                SELECT dh.*, kh.HoTen AS TenKhachHang
                FROM DONHANG dh
                INNER JOIN KHACHHANG kh ON kh.KhachHangID = dh.KhachHangID
                WHERE dh.DonHangID = ?
                """,
                (donhang_id,)
            )
            
            if len(dh_rows) == 0:
                return redirect(url_for('admin.danhsach_donhang'))
            
            return render_template(
                'admin/vanchuyen/them.html',
                donhang=dh_rows[0],
                form_data=request.form,
                error='Vui lòng nhập đơn vị vận chuyển.'
            )

        # Kiểm tra đã tồn tại vận chuyển chưa
        existing = lay_du_lieu("SELECT VanChuyenID FROM VANCHUYEN WHERE DonHangID = ?", (donhang_id,))
        
        if len(existing) > 0:
            return redirect(url_for('admin.chitiet_vanchuyen', vanchuyen_id=existing[0].VanChuyenID))

        # Tạo mới vận chuyển
        tracking_code = ma_van_don or generate_tracking_code(donhang_id)
        thuc_thi(
            """
            INSERT INTO VANCHUYEN (DonHangID, DonViVanChuyen, MaVanDon)
            VALUES (?, ?, ?)
            """,
            (donhang_id, don_vi, tracking_code)
        )

        # Lấy VanChuyenID vừa tạo
        new_vc = lay_du_lieu("SELECT VanChuyenID FROM VANCHUYEN WHERE DonHangID = ?", (donhang_id,))
        
        if len(new_vc) > 0:
            # Thêm lịch sử ban đầu
            thuc_thi(
                """
                INSERT INTO VANCHUYEN_LICHSU (VanChuyenID, TrangThai, GhiChu)
                VALUES (?, N'Chờ lấy hàng', N'Tạo đơn vận chuyển')
                """,
                (new_vc[0].VanChuyenID,)
            )
            
            return redirect(url_for('admin.chitiet_vanchuyen', vanchuyen_id=new_vc[0].VanChuyenID))

        return redirect(url_for('admin.danhsach_vanchuyen'))

    # GET: hiển thị form
    dh_rows = lay_du_lieu(
        """
        SELECT
            dh.DonHangID,
            dh.TongTien,
            dh.TrangThai,
            dh.DiaChiGiao,
            dh.SoDienThoaiNhan,
            kh.HoTen AS TenKhachHang,
            kh.Email AS EmailKhachHang
        FROM DONHANG dh
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dh.KhachHangID
        WHERE dh.DonHangID = ?
        """,
        (donhang_id,)
    )

    if len(dh_rows) == 0:
        return redirect(url_for('admin.danhsach_donhang'))

    # Kiểm tra đã tồn tại vận chuyển chưa
    existing = lay_du_lieu("SELECT VanChuyenID FROM VANCHUYEN WHERE DonHangID = ?", (donhang_id,))
    
    if len(existing) > 0:
        return redirect(url_for('admin.chitiet_vanchuyen', vanchuyen_id=existing[0].VanChuyenID))

    return render_template(
        'admin/vanchuyen/them.html',
        donhang=dh_rows[0],
        form_data=None,
        error=None
    )


# =============================
# QUẢN LÝ ĐÁNH GIÁ
# =============================

@admin_bp.route('/admin/danhgia/danhsach')
def danhsach_danhgia():
    if not _require_admin():
        return redirect(url_for('admin.login'))

    # Lấy filter từ query string
    rating_filter = request.args.get('rating', '')
    product_filter = request.args.get('product', '')
    sort_by = request.args.get('sort', 'newest')  # newest, oldest, highest, lowest

    # Base query
    sql = """
        SELECT
            dg.DanhGiaID,
            dg.DonHangID,
            dg.SanPhamID,
            dg.SizeID,
            dg.KhachHangID,
            dg.SoSao,
            dg.NoiDung,
            dg.NgayDanhGia,
            sp.TenSanPham,
            sz.GiaTriSize,
            kh.HoTen AS TenKhachHang,
            kh.Email AS EmailKhachHang
        FROM DANHGIA dg
        INNER JOIN SANPHAM sp ON sp.SanPhamID = dg.SanPhamID
        INNER JOIN SIZE sz ON sz.SizeID = dg.SizeID
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dg.KhachHangID
        WHERE 1=1
    """
    params = []

    # Add filters
    if rating_filter and rating_filter.isdigit():
        sql += " AND dg.SoSao = ?"
        params.append(int(rating_filter))

    if product_filter and product_filter.isdigit():
        sql += " AND dg.SanPhamID = ?"
        params.append(int(product_filter))

    # Add sorting
    if sort_by == 'oldest':
        sql += " ORDER BY dg.NgayDanhGia ASC"
    elif sort_by == 'highest':
        sql += " ORDER BY dg.SoSao DESC, dg.NgayDanhGia DESC"
    elif sort_by == 'lowest':
        sql += " ORDER BY dg.SoSao ASC, dg.NgayDanhGia DESC"
    else:  # newest (default)
        sql += " ORDER BY dg.NgayDanhGia DESC"

    danhgia_list = lay_du_lieu(sql, tuple(params))

    # Lấy danh sách sản phẩm để filter
    sanpham_list = lay_du_lieu(
        "SELECT SanPhamID, TenSanPham FROM SANPHAM WHERE TrangThai = 1 ORDER BY TenSanPham"
    )

    # Tính thống kê
    stats = lay_du_lieu(
        """
        SELECT
            COUNT(*) AS TongDanhGia,
            AVG(CAST(SoSao AS FLOAT)) AS DiemTrungBinh,
            SUM(CASE WHEN SoSao = 5 THEN 1 ELSE 0 END) AS So5Sao,
            SUM(CASE WHEN SoSao = 4 THEN 1 ELSE 0 END) AS So4Sao,
            SUM(CASE WHEN SoSao = 3 THEN 1 ELSE 0 END) AS So3Sao,
            SUM(CASE WHEN SoSao = 2 THEN 1 ELSE 0 END) AS So2Sao,
            SUM(CASE WHEN SoSao = 1 THEN 1 ELSE 0 END) AS So1Sao
        FROM DANHGIA
        """
    )

    return render_template(
        'admin/danhgia/danhsach.html',
        danhgia_list=danhgia_list,
        sanpham_list=sanpham_list,
        stats=stats[0] if len(stats) > 0 else None,
        rating_filter=rating_filter,
        product_filter=product_filter,
        sort_by=sort_by
    )


@admin_bp.route('/admin/danhgia/chitiet/<int:danhgia_id>')
def chitiet_danhgia(danhgia_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    # Lấy thông tin đánh giá chi tiết
    dg_rows = lay_du_lieu(
        """
        SELECT
            dg.DanhGiaID,
            dg.DonHangID,
            dg.SanPhamID,
            dg.SizeID,
            dg.KhachHangID,
            dg.SoSao,
            dg.NoiDung,
            dg.NgayDanhGia,
            sp.TenSanPham,
            sp.MoTa AS MoTaSanPham,
            sz.GiaTriSize,
            kh.HoTen AS TenKhachHang,
            kh.Email AS EmailKhachHang,
            kh.DienThoai AS DienThoaiKhachHang,
            kh.HangThanhVien,
            dh.NgayDat,
            dh.TongTien,
            dh.TrangThai AS TrangThaiDonHang
        FROM DANHGIA dg
        INNER JOIN SANPHAM sp ON sp.SanPhamID = dg.SanPhamID
        INNER JOIN SIZE sz ON sz.SizeID = dg.SizeID
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dg.KhachHangID
        INNER JOIN DONHANG dh ON dh.DonHangID = dg.DonHangID
        WHERE dg.DanhGiaID = ?
        """,
        (danhgia_id,)
    )

    if len(dg_rows) == 0:
        return redirect(url_for('admin.danhsach_danhgia'))

    # Lấy hình ảnh sản phẩm
    hinh_anh = lay_du_lieu(
        "SELECT UrlAnh FROM HINHANH_SANPHAM WHERE SanPhamID = ? AND LaAnhChinh = 1",
        (dg_rows[0].SanPhamID,)
    )

    # Lấy các đánh giá khác của khách hàng này
    other_reviews = lay_du_lieu(
        """
        SELECT
            dg.DanhGiaID,
            dg.SoSao,
            dg.NgayDanhGia,
            sp.TenSanPham
        FROM DANHGIA dg
        INNER JOIN SANPHAM sp ON sp.SanPhamID = dg.SanPhamID
        WHERE dg.KhachHangID = ? AND dg.DanhGiaID != ?
        ORDER BY dg.NgayDanhGia DESC
        """,
        (dg_rows[0].KhachHangID, danhgia_id)
    )

    return render_template(
        'admin/danhgia/chitiet.html',
        dg=dg_rows[0],
        hinh_anh=hinh_anh[0].UrlAnh if len(hinh_anh) > 0 else None,
        other_reviews=other_reviews
    )


@admin_bp.route('/admin/danhgia/xoa/<int:danhgia_id>', methods=['POST'])
def xoa_danhgia(danhgia_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    # Xóa đánh giá
    thuc_thi("DELETE FROM DANHGIA WHERE DanhGiaID = ?", (danhgia_id,))

    return redirect(url_for('admin.danhsach_danhgia'))


# =============================
# QUẢN LÝ TIN TỨC
# =============================
@admin_bp.route('/admin/tintuc/danhsach')
def danhsach_tintuc():
    if not _require_admin():
        return redirect(url_for('admin.login'))
    
    # Lấy filter từ query string
    status_filter = request.args.get('status', '')
    search = request.args.get('search', '')
    
    # Build query
    query = "SELECT TinTucID, TieuDe, TomTat, HinhAnh, NgayDang, TrangThai FROM TINTUC WHERE 1=1"
    params = []
    
    if status_filter != '':
        query += " AND TrangThai = ?"
        params.append(int(status_filter))
    
    if search:
        query += " AND (TieuDe LIKE ? OR TomTat LIKE ?)"
        params.extend([f'%{search}%', f'%{search}%'])
    
    query += " ORDER BY NgayDang DESC"
    
    tintuc_list = lay_du_lieu(query, tuple(params))
    
    # Đếm thống kê
    stats = {
        'total': lay_du_lieu("SELECT COUNT(*) as cnt FROM TINTUC")[0].cnt,
        'active': lay_du_lieu("SELECT COUNT(*) as cnt FROM TINTUC WHERE TrangThai = 1")[0].cnt,
        'hidden': lay_du_lieu("SELECT COUNT(*) as cnt FROM TINTUC WHERE TrangThai = 0")[0].cnt
    }
    
    return render_template('admin/tintuc/danhsach.html', 
                         tintuc_list=tintuc_list,
                         stats=stats,
                         status_filter=status_filter,
                         search=search)


@admin_bp.route('/admin/tintuc/them', methods=['GET', 'POST'])
def them_tintuc():
    if not _require_admin():
        return redirect(url_for('admin.login'))
    
    if request.method == 'POST':
        tieu_de = request.form.get('tieu_de', '').strip()
        tom_tat = request.form.get('tom_tat', '').strip()
        noi_dung = request.form.get('noi_dung', '').strip()
        hinh_anh = request.form.get('hinh_anh', '').strip()
        trang_thai = int(request.form.get('trang_thai', 1))
        
        # Validate
        error = None
        if not tieu_de:
            error = 'Tiêu đề không được để trống.'
        elif not noi_dung:
            error = 'Nội dung không được để trống.'

        if error:
            return render_template('admin/tintuc/them.html', error=error, form_data=request.form)

        thuc_thi("""
            INSERT INTO TINTUC (TieuDe, TomTat, NoiDung, HinhAnh, TrangThai)
            VALUES (?, ?, ?, ?, ?)
        """, (tieu_de, tom_tat, noi_dung, hinh_anh, trang_thai))
        
        return redirect(url_for('admin.danhsach_tintuc'))
    
    return render_template('admin/tintuc/them.html')


@admin_bp.route('/admin/tintuc/sua/<int:tintuc_id>', methods=['GET', 'POST'])
def sua_tintuc(tintuc_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))
    
    if request.method == 'POST':
        tieu_de = request.form.get('tieu_de', '').strip()
        tom_tat = request.form.get('tom_tat', '').strip()
        noi_dung = request.form.get('noi_dung', '').strip()
        hinh_anh = request.form.get('hinh_anh', '').strip()
        trang_thai = int(request.form.get('trang_thai', 1))
        
        # Validate
        error = None
        if not tieu_de:
            error = 'Tiêu đề không được để trống.'
        elif not noi_dung:
            error = 'Nội dung không được để trống.'

        if error:
            tintuc = lay_du_lieu("SELECT * FROM TINTUC WHERE TinTucID = ?", (tintuc_id,))
            if not tintuc:
                return redirect(url_for('admin.danhsach_tintuc'))
            return render_template('admin/tintuc/sua.html', tintuc=tintuc[0], error=error)
        
        # Update
        thuc_thi("""
            UPDATE TINTUC 
            SET TieuDe = ?, TomTat = ?, NoiDung = ?, HinhAnh = ?, TrangThai = ?
            WHERE TinTucID = ?
        """, (tieu_de, tom_tat, noi_dung, hinh_anh, trang_thai, tintuc_id))
        
        return redirect(url_for('admin.danhsach_tintuc'))
    
    # GET - Load data
    tintuc = lay_du_lieu("SELECT * FROM TINTUC WHERE TinTucID = ?", (tintuc_id,))
    if not tintuc:
        return redirect(url_for('admin.danhsach_tintuc'))
    
    return render_template('admin/tintuc/sua.html', tintuc=tintuc[0], error=None)


@admin_bp.route('/admin/tintuc/xoa/<int:tintuc_id>', methods=['POST'])
def xoa_tintuc(tintuc_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))
    
    # Xóa tin tức
    thuc_thi("DELETE FROM TINTUC WHERE TinTucID = ?", (tintuc_id,))
    
    return redirect(url_for('admin.danhsach_tintuc'))


@admin_bp.route('/admin/tintuc/toggle/<int:tintuc_id>', methods=['POST'])
def toggle_tintuc(tintuc_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))
    
    # Toggle trạng thái
    thuc_thi("""
        UPDATE TINTUC 
        SET TrangThai = CASE WHEN TrangThai = 1 THEN 0 ELSE 1 END
        WHERE TinTucID = ?
    """, (tintuc_id,))
    
    return redirect(url_for('admin.danhsach_tintuc'))


# =============================
# QUẢN LÝ LIÊN HỆ
# =============================
@admin_bp.route('/admin/lienhe')
@admin_bp.route('/admin/lienhe/danhsach')
def danhsach_lienhe():
    if not _require_admin():
        return redirect(url_for('admin.login'))

    status_filter = (request.args.get('status') or '').strip()
    keyword = (request.args.get('q') or '').strip()

    sql = """
        SELECT
            LienHeID,
            HoTen,
            Email,
            DienThoai,
            NoiDung,
            NgayGui,
            TrangThai
        FROM LIENHE
        WHERE 1 = 1
    """
    params = []

    valid_statuses = ['Chưa xử lý', 'Đã phản hồi', 'Đã đóng']
    if status_filter in valid_statuses:
        sql += " AND TrangThai = ?"
        params.append(status_filter)

    if keyword:
        sql += """
            AND (
                HoTen LIKE ?
                OR Email LIKE ?
                OR ISNULL(DienThoai, '') LIKE ?
                OR NoiDung LIKE ?
            )
        """
        like_keyword = f"%{keyword}%"
        params.extend([like_keyword, like_keyword, like_keyword, like_keyword])

    sql += " ORDER BY NgayGui DESC, LienHeID DESC"
    lienhe_list = lay_du_lieu(sql, tuple(params))

    stats_rows = lay_du_lieu(
        """
        SELECT
            COUNT(*) AS TongSo,
            SUM(CASE WHEN TrangThai = N'Chưa xử lý' THEN 1 ELSE 0 END) AS ChuaXuLy,
            SUM(CASE WHEN TrangThai = N'Đã phản hồi' THEN 1 ELSE 0 END) AS DaPhanHoi,
            SUM(CASE WHEN TrangThai = N'Đã đóng' THEN 1 ELSE 0 END) AS DaDong
        FROM LIENHE
        """
    )

    stats = {
        'tong_so': 0,
        'chua_xu_ly': 0,
        'da_phan_hoi': 0,
        'da_dong': 0,
    }

    if len(stats_rows) > 0:
        row = stats_rows[0]
        stats = {
            'tong_so': int(row.TongSo or 0),
            'chua_xu_ly': int(row.ChuaXuLy or 0),
            'da_phan_hoi': int(row.DaPhanHoi or 0),
            'da_dong': int(row.DaDong or 0),
        }

    return render_template(
        'admin/lienhe/danhsach.html',
        lienhe_list=lienhe_list,
        stats=stats,
        status_filter=status_filter,
        keyword=keyword
    )


@admin_bp.route('/admin/lienhe/chitiet/<int:lienhe_id>')
def chitiet_lienhe(lienhe_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    lienhe_rows = lay_du_lieu(
        """
        SELECT
            LienHeID,
            HoTen,
            Email,
            DienThoai,
            NoiDung,
            NgayGui,
            TrangThai
        FROM LIENHE
        WHERE LienHeID = ?
        """,
        (lienhe_id,)
    )

    if len(lienhe_rows) == 0:
        return redirect(url_for('admin.danhsach_lienhe'))

    return render_template(
        'admin/lienhe/chitiet.html',
        lienhe=lienhe_rows[0],
        statuses=['Chưa xử lý', 'Đã phản hồi', 'Đã đóng']
    )


@admin_bp.route('/admin/lienhe/capnhat-trangthai/<int:lienhe_id>', methods=['POST'])
def capnhat_trangthai_lienhe(lienhe_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    trang_thai = (request.form.get('trang_thai') or '').strip()
    valid_statuses = ['Chưa xử lý', 'Đã phản hồi', 'Đã đóng']

    if trang_thai not in valid_statuses:
        return redirect(url_for('admin.chitiet_lienhe', lienhe_id=lienhe_id))

    thuc_thi(
        "UPDATE LIENHE SET TrangThai = ? WHERE LienHeID = ?",
        (trang_thai, lienhe_id)
    )

    return redirect(url_for('admin.chitiet_lienhe', lienhe_id=lienhe_id))


@admin_bp.route('/admin/lienhe/phanhoi/<int:lienhe_id>', methods=['POST'])
def phanhoi_lienhe(lienhe_id):
    if not _require_admin():
        return redirect(url_for('admin.login'))

    noi_dung_phan_hoi = (request.form.get('noi_dung_phan_hoi') or '').strip()
    if not noi_dung_phan_hoi:
        flash('Vui lòng nhập nội dung phản hồi trước khi gửi email.', 'error')
        return redirect(url_for('admin.chitiet_lienhe', lienhe_id=lienhe_id))

    lienhe_rows = lay_du_lieu(
        """
        SELECT TOP 1 LienHeID, HoTen, Email
        FROM LIENHE
        WHERE LienHeID = ?
        """,
        (lienhe_id,)
    )

    if len(lienhe_rows) == 0:
        flash('Không tìm thấy liên hệ để phản hồi.', 'error')
        return redirect(url_for('admin.danhsach_lienhe'))

    lienhe = lienhe_rows[0]
    recipient = (getattr(lienhe, 'Email', None) or '').strip()
    if not recipient:
        flash('Liên hệ không có email hợp lệ để gửi phản hồi.', 'error')
        return redirect(url_for('admin.chitiet_lienhe', lienhe_id=lienhe_id))

    sent = send_contact_reply_email(recipient, getattr(lienhe, 'HoTen', ''), noi_dung_phan_hoi)
    if not sent:
        flash('Không thể gửi email phản hồi lúc này. Vui lòng kiểm tra cấu hình email.', 'error')
        return redirect(url_for('admin.chitiet_lienhe', lienhe_id=lienhe_id))

    thuc_thi(
        "UPDATE LIENHE SET TrangThai = N'Đã phản hồi' WHERE LienHeID = ?",
        (lienhe_id,)
    )
    flash('Đã gửi phản hồi cho khách hàng và cập nhật trạng thái.', 'success')
    return redirect(url_for('admin.chitiet_lienhe', lienhe_id=lienhe_id))


# =============================
# LOGOUT
# =============================
@admin_bp.route('/admin/logout')
def logout():

    session.pop('admin', None)

    return redirect(url_for('admin.login'))