import json
import os
import re
import secrets
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, flash, jsonify, render_template, request, redirect, url_for, session
from app.database.db_connect import ket_noi_sqlserver, lay_du_lieu, thuc_thi
from app.email_utils import generate_email_verification_code, is_email_delivery_configured, send_contact_received_email, send_registration_verification_email
from app.shipping_utils import generate_tracking_code


user_bp = Blueprint('user', __name__)

# Route: Theo dõi vận chuyển cho đơn hàng (user)
@user_bp.route('/donhang/<int:don_hang_id>/theo-doi-van-chuyen')
def theo_doi_van_chuyen(don_hang_id):
    khachhang = _current_customer()
    if not khachhang:
        return redirect(url_for('user.login', next=url_for('user.theo_doi_van_chuyen', don_hang_id=don_hang_id)))
    order = _get_order_detail(khachhang.KhachHangID, don_hang_id)
    if not order:
        flash('Không tìm thấy đơn hàng.', 'danger')
        return redirect(url_for('user.donhang_index'))
    return render_template('user/donhang/theodoivanchuyen.html', order=order)

GOOGLE_AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
GOOGLE_TOKEN_URL = 'https://oauth2.googleapis.com/token'
GOOGLE_USERINFO_URL = 'https://openidconnect.googleapis.com/v1/userinfo'
_external_backoff_until_ts = 0.0
_external_backoff_error = ''
_PENDING_CART_ACTION_KEY = 'pending_cart_action'


def _google_oauth_configured():
    client_id = (os.getenv('GOOGLE_CLIENT_ID') or '').strip()
    client_secret = (os.getenv('GOOGLE_CLIENT_SECRET') or '').strip()
    placeholder_values = {
        'your_google_client_id',
        'your_google_client_secret',
    }
    if client_id in placeholder_values or client_secret in placeholder_values:
        return '', '', False
    return client_id, client_secret, bool(client_id and client_secret)


def _is_gmail_email(email):
    normalized = (email or '').strip().lower()
    return normalized.endswith('@gmail.com') and '@' in normalized and ' ' not in normalized


def _is_valid_phone(phone):
    if not phone:
        return False
    return re.fullmatch(r'0\d{9,10}', phone.strip()) is not None


def _sanitize_username(username):
    return (username or '').strip().lower()


def _build_unique_username_from_email(email):
    local_part = (email or '').split('@')[0].strip().lower()
    cleaned = ''.join(ch for ch in local_part if ch.isalnum() or ch in ['.', '_'])
    base = (cleaned[:40] or 'user')
    candidate = base
    suffix = 1
    while True:
        exists = lay_du_lieu("SELECT TOP 1 KhachHangID FROM KHACHHANG WHERE TaiKhoan = ?", (candidate,))
        if len(exists) == 0:
            return candidate
        suffix += 1
        candidate = f"{base[:35]}{suffix}"


def _safe_next_url(raw_next):
    next_url = (raw_next or '').strip()
    if next_url.startswith('/'):
        return next_url
    return ''


def _set_pending_cart_action(action, sanpham_id, size_id_raw=None, so_luong_raw=None):
    try:
        parsed_sanpham_id = int(sanpham_id)
    except (ValueError, TypeError):
        return

    size_id = None
    if size_id_raw is not None and str(size_id_raw).strip() != '':
        try:
            size_id = int(str(size_id_raw).strip())
        except (ValueError, TypeError):
            size_id = None

    try:
        so_luong = max(1, int(so_luong_raw or 1))
    except (ValueError, TypeError):
        so_luong = 1

    session[_PENDING_CART_ACTION_KEY] = {
        'action': (action or '').strip().lower(),
        'sanpham_id': parsed_sanpham_id,
        'size_id': size_id,
        'so_luong': so_luong,
        'created_at': int(time.time()),
    }


def _consume_pending_cart_action(khachhang_id):
    payload = session.pop(_PENDING_CART_ACTION_KEY, None)
    if not isinstance(payload, dict):
        return ''

    if int(time.time()) - int(payload.get('created_at') or 0) > 900:
        return ''

    action = str(payload.get('action') or '').strip().lower()
    if action not in {'add_to_cart', 'buy_now'}:
        return ''

    try:
        sanpham_id = int(payload.get('sanpham_id'))
    except (ValueError, TypeError):
        return ''

    size_id_raw = payload.get('size_id')
    try:
        size_id = None if size_id_raw is None else int(size_id_raw)
    except (ValueError, TypeError):
        size_id = None
    try:
        so_luong = max(1, int(payload.get('so_luong') or 1))
    except (ValueError, TypeError):
        so_luong = 1

    ok, message = _add_product_to_cart(int(khachhang_id), sanpham_id, so_luong, size_id=size_id)
    flash(message, 'cart_success' if ok else 'cart_error')
    return url_for('user.xem_san_pham', sanpham_id=sanpham_id)


def _normalize_chat_text(text):
    raw = (text or '').strip().lower()
    if not raw:
        return ''
    normalized = ''.join(
        ch for ch in unicodedata.normalize('NFD', raw)
        if unicodedata.category(ch) != 'Mn'
    )
    return re.sub(r'\s+', ' ', normalized).strip()


def _parse_price_amount(raw_value, unit=''):
    digits = re.sub(r'[^0-9]', '', (raw_value or '').strip())
    if not digits:
        return None

    amount = int(digits)
    normalized_unit = (unit or '').strip().lower()
    if normalized_unit in {'k', 'ngan', 'nghin'}:
        amount *= 1000
    elif normalized_unit in {'tr', 'trieu', 'm'}:
        amount *= 1000000
    return amount


def _format_vnd(amount):
    return f"{int(amount or 0):,}đ"


def _extract_budget_hint(message, normalized):
    text = (message or '').strip().lower()
    normalized_text = normalized or _normalize_chat_text(text)

    range_match = re.search(
        r'(?:tu|khoang\s*tu)\s*(\d[\d\.,]*)\s*(k|ngan|nghin|tr|trieu|m|d|đ)?\s*(?:den|toi|-)\s*(\d[\d\.,]*)\s*(k|ngan|nghin|tr|trieu|m|d|đ)?',
        normalized_text,
    )
    if range_match:
        start_amount = _parse_price_amount(range_match.group(1), range_match.group(2))
        end_amount = _parse_price_amount(range_match.group(3), range_match.group(4))
        if start_amount is not None and end_amount is not None:
            min_price = min(start_amount, end_amount)
            max_price = max(start_amount, end_amount)
            return {
                'min_price': min_price,
                'max_price': max_price,
                'target_price': int((min_price + max_price) / 2),
                'label': f"từ {_format_vnd(min_price)} đến {_format_vnd(max_price)}",
            }

    amount_match = re.search(r'(\d[\d\.,]*)\s*(k|ngan|nghin|tr|trieu|m|d|đ)?', text)
    if not amount_match:
        return None

    target_price = _parse_price_amount(amount_match.group(1), amount_match.group(2))
    if target_price is None:
        return None

    if any(token in normalized_text for token in ['duoi', 'toi da', 'khong qua', 're hon']):
        return {
            'min_price': None,
            'max_price': target_price,
            'target_price': target_price,
            'label': f"dưới {_format_vnd(target_price)}",
        }

    if any(token in normalized_text for token in ['tren', 'toi thieu']):
        return {
            'min_price': target_price,
            'max_price': None,
            'target_price': target_price,
            'label': f"từ {_format_vnd(target_price)} trở lên",
        }

    delta = max(50000, min(300000, int(target_price * 0.15)))
    min_price = max(0, target_price - delta)
    max_price = target_price + delta
    return {
        'min_price': min_price,
        'max_price': max_price,
        'target_price': target_price,
        'label': f"tầm {_format_vnd(target_price)}",
    }


def _chat_find_products(keyword, min_price=None, max_price=None, target_price=None, limit=5):
    params = []
    safe_limit = max(1, min(int(limit or 5), 20))
    sql = """
    SELECT TOP {limit}
        sp.SanPhamID,
        sp.TenSanPham,
        sp.Gia,
        dm.TenDanhMuc
    FROM SANPHAM sp
    INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
    WHERE sp.TrangThai = 1
    """.format(limit=safe_limit)

    cleaned = (keyword or '').strip()
    if cleaned:
        sql += " AND (sp.TenSanPham LIKE ? OR dm.TenDanhMuc LIKE ?)"
        like_value = f"%{cleaned}%"
        params.extend([like_value, like_value])

    if min_price is not None:
        sql += " AND sp.Gia >= ?"
        params.append(int(min_price))

    if max_price is not None:
        sql += " AND sp.Gia <= ?"
        params.append(int(max_price))

    if target_price is not None:
        sql += " ORDER BY ABS(sp.Gia - ?) ASC, sp.SanPhamID DESC"
        params.append(int(target_price))
    else:
        sql += " ORDER BY sp.SanPhamID DESC"

    return lay_du_lieu(sql, tuple(params))


def _chat_get_active_promotions():
    return lay_du_lieu(
        """
        SELECT TOP 3
            TenKhuyenMai,
            LoaiGiam,
            GiaTriGiam,
            NgayKetThuc
        FROM KHUYENMAI
        WHERE TrangThai = 1
          AND GETDATE() BETWEEN NgayBatDau AND NgayKetThuc
        ORDER BY NgayKetThuc ASC, KhuyenMaiID DESC
        """
    )


def _chat_get_order_summary(khachhang_id, donhang_id=None):
    params = [int(khachhang_id)]
    sql = """
    SELECT TOP 1
        dh.DonHangID,
        dh.NgayDat,
        dh.TongTien,
        dh.TrangThai,
        tt.TrangThai AS TrangThaiThanhToan,
        tt.PhuongThuc,
        vc.TrangThaiHienTai,
        vc.MaVanDon
    FROM DONHANG dh
    LEFT JOIN THANHTOAN tt ON tt.DonHangID = dh.DonHangID
    LEFT JOIN VANCHUYEN vc ON vc.DonHangID = dh.DonHangID
    WHERE dh.KhachHangID = ?
    """
    if donhang_id:
        sql += " AND dh.DonHangID = ?"
        params.append(int(donhang_id))
    sql += " ORDER BY dh.DonHangID DESC"
    rows = lay_du_lieu(sql, tuple(params))
    if len(rows) == 0:
        return None
    return rows[0]


def _external_chatbot_config(provider_override=None):
    provider = 'groq'
    generic_model = (os.getenv('CHATBOT_API_MODEL') or '').strip()
    groq_model = (os.getenv('CHATBOT_GROQ_MODEL') or '').strip()
    api_key = (os.getenv('GROQ_API_KEY') or '').strip()
    if groq_model:
        model = groq_model
    elif generic_model:
        model = generic_model
    else:
        model = 'llama-3.1-8b-instant'

    default_url = 'https://api.groq.com/openai/v1/chat/completions'
    api_url = (os.getenv('CHATBOT_API_URL') or default_url).strip() or default_url

    enabled_raw = (os.getenv('CHATBOT_EXTERNAL_ENABLED') or '1').strip().lower()
    enabled = enabled_raw not in {'0', 'false', 'off', 'no'}
    configured = bool(enabled and api_key and api_url and model)
    return {
        'configured': configured,
        'provider': provider,
        'api_key': api_key,
        'api_url': api_url,
        'model': model,
    }


def _external_chatbot_candidates():
    primary = _external_chatbot_config()
    if not primary.get('configured'):
        return []

    return [primary]


def _humanize_external_error(error_code):
    code = (error_code or '').lower().strip()
    if not code:
        return 'Xin lỗi, hệ thống AI bên ngoài đang bận. Bạn thử lại sau ít phút giúp mình nhé.'

    if 'no_configured_provider' in code or 'not_configured' in code:
        return (
            'Hệ thống AI ngoài chưa được cấu hình đầy đủ. Vui lòng kiểm tra API key và model '
            '(GROQ_API_KEY, CHATBOT_GROQ_MODEL/CHATBOT_API_MODEL).'
        )
    if '_http_401' in code or '_http_403' in code:
        return 'Kết nối AI ngoài bị từ chối (sai hoặc thiếu API key). Vui lòng kiểm tra lại key đang cấu hình.'
    if '_http_429' in code:
        return 'AI ngoài đang quá tải hoặc đã chạm giới hạn quota. Bạn thử lại sau ít phút giúp mình nhé.'
    if '_http_5' in code:
        return 'AI ngoài đang lỗi máy chủ tạm thời. Bạn thử lại sau ít phút giúp mình nhé.'
    if 'timeout' in code or 'url_error' in code:
        return 'Kết nối tới AI ngoài đang chậm hoặc gián đoạn. Bạn thử lại sau vài giây giúp mình nhé.'

    return 'Xin lỗi, hệ thống AI bên ngoài đang bận hoặc tạm lỗi. Bạn thử lại sau ít phút giúp mình nhé.'


def _is_external_config_error(error_code):
    code = (error_code or '').lower().strip()
    if not code:
        return False
    if 'no_configured_provider' in code or 'not_configured' in code:
        return True
    if '_http_401' in code or '_http_403' in code:
        return True
    return False


def _chatbot_should_use_external():
    mode = (os.getenv('CHATBOT_EXTERNAL_MODE') or 'always').strip().lower()
    if mode in {'off', '0', 'false', 'no'}:
        return False
    return True


def _chatbot_external_cooldown_seconds():
    raw_value = (os.getenv('CHATBOT_EXTERNAL_COOLDOWN_SECONDS') or '180').strip()
    try:
        return max(30, min(int(raw_value), 3600))
    except ValueError:
        return 180


def _chatbot_external_is_backoff_active():
    now_ts = time.time()
    if _external_backoff_until_ts > now_ts:
        remaining = int(_external_backoff_until_ts - now_ts)
        return True, max(1, remaining)
    return False, 0


def _chatbot_external_mark_failure(error_code):
    global _external_backoff_until_ts, _external_backoff_error
    code = (error_code or '').lower().strip()
    if '_http_429' in code:
        cooldown_seconds = _chatbot_external_cooldown_seconds()
        _external_backoff_until_ts = time.time() + cooldown_seconds
        _external_backoff_error = code


def _chatbot_external_clear_backoff():
    global _external_backoff_until_ts, _external_backoff_error
    _external_backoff_until_ts = 0.0
    _external_backoff_error = ''


def _log_chatbot_event(event_data):
    enabled_raw = (os.getenv('CHATBOT_LOG_ENABLED') or '1').strip().lower()
    if enabled_raw in {'0', 'false', 'off', 'no'}:
        return

    default_path = Path(__file__).resolve().parents[1] / 'chatbot_logs.jsonl'
    log_file_path = Path((os.getenv('CHATBOT_LOG_FILE') or str(default_path)).strip())
    if not log_file_path.is_absolute():
        log_file_path = (Path.cwd() / log_file_path).resolve()

    payload = dict(event_data or {})
    payload['ts_utc'] = datetime.now(timezone.utc).isoformat()

    try:
        log_file_path.parent.mkdir(parents=True, exist_ok=True)
        with log_file_path.open('a', encoding='utf-8') as log_file:
            log_file.write(json.dumps(payload, ensure_ascii=False) + '\n')
    except OSError:
        return


def _build_external_chatbot_system_prompt(khachhang):
    customer_name = (getattr(khachhang, 'HoTen', '') or '').strip() if khachhang else ''
    customer_context = f"Khách đang đăng nhập: {customer_name}." if customer_name else "Khách chưa đăng nhập."
    return (
        "Bạn là trợ lý chăm sóc khách hàng cho website WEBGIAYDA. "
        "Chỉ trả lời các nội dung liên quan hệ thống này: sản phẩm giày, danh mục, giá, khuyến mãi, giỏ hàng, thanh toán, vận chuyển, đơn hàng, liên hệ, đổi trả. "
        "Nếu câu hỏi ngoài phạm vi, từ chối nhẹ nhàng và hướng khách quay lại các nội dung website. "
        "Giọng điệu thân thiện, tâm lý, ngắn gọn, đúng trọng tâm câu hỏi của khách, dùng tiếng Việt tự nhiên. "
        "Không bịa thông tin không có trong ngữ cảnh website. "
        f"{customer_context}"
    )


def _build_external_chatbot_context(message, khachhang):
    normalized = _normalize_chat_text(message)

    context_lines = []

    # Attach short product context for shopping-related requests
    if any(keyword in normalized for keyword in ['giay', 'san pham', 'gia', 'mua', 'danh muc', 'size']):
        products = _chat_find_products('')
        for sp in products[:5]:
            context_lines.append(
                f"SP: {sp.TenSanPham} | DanhMuc: {sp.TenDanhMuc} | Gia: {int(sp.Gia or 0):,}đ | Link: /san-pham/{sp.SanPhamID}"
            )

    # Attach active promotions context
    if any(keyword in normalized for keyword in ['khuyen mai', 'sale', 'giam gia']):
        promos = _chat_get_active_promotions()
        for promo in promos[:5]:
            loai = (promo.LoaiGiam or '').strip()
            value = f"{int(promo.GiaTriGiam or 0)}%" if loai == 'PhanTram' else f"{int(promo.GiaTriGiam or 0):,}đ"
            until = promo.NgayKetThuc.strftime('%d/%m/%Y') if promo.NgayKetThuc else 'N/A'
            context_lines.append(f"KM: {promo.TenKhuyenMai} | GiaTri: {value} | Den: {until}")

    # Attach customer order context for order/tracking questions
    if khachhang and any(keyword in normalized for keyword in ['don hang', 'ma don', 'van don', 'giao hang', 'thanh toan']):
        order = _chat_get_order_summary(int(khachhang.KhachHangID))
        if order:
            ngay_dat = order.NgayDat.strftime('%d/%m/%Y %H:%M') if order.NgayDat else 'N/A'
            context_lines.append(
                f"DON_GAN_NHAT: ID={order.DonHangID} | NgayDat={ngay_dat} | TongTien={int(order.TongTien or 0):,}đ | TrangThai={order.TrangThai or 'N/A'} | ThanhToan={order.TrangThaiThanhToan or 'N/A'} | VanChuyen={order.TrangThaiHienTai or 'N/A'}"
            )

    return '\n'.join(context_lines[:12])


def _call_external_chatbot_provider(config, message, khachhang):
    provider = config.get('provider') or 'unknown'
    if not config.get('configured'):
        return None, f'{provider}_not_configured'
    error_prefix = 'groq'

    user_content = (
        f"Câu hỏi khách: {(message or '').strip()}\n"
        "Yêu cầu: Tự phân tích câu hỏi và trả lời ngắn gọn, đúng trọng tâm, thân thiện, thực dụng bằng tiếng Việt."
    )

    payload = {
        'model': config['model'],
        'messages': [
            {
                'role': 'system',
                'content': _build_external_chatbot_system_prompt(khachhang),
            },
            {
                'role': 'user',
                'content': user_content,
            },
        ],
        'temperature': 0.45,
        'max_tokens': 380,
    }

    request_obj = urllib.request.Request(
        config['api_url'],
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Content-Type': 'application/json',
            'Authorization': f"Bearer {config['api_key']}",
            'Accept': 'application/json',
            'User-Agent': 'WEBGIAYDA-Chatbot/1.0',
        },
        method='POST',
    )

    try:
        with urllib.request.urlopen(request_obj, timeout=20) as response:
            data = json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode('utf-8')[:220]
        except Exception:
            detail = ''
        return None, f'{error_prefix}_http_{exc.code}:{detail}'
    except urllib.error.URLError as exc:
        return None, f'{error_prefix}_url_error:{str(exc.reason)[:120]}'
    except (json.JSONDecodeError, TimeoutError, ValueError):
        return None, f'{error_prefix}_parse_or_timeout'

    choices = data.get('choices') if isinstance(data, dict) else None
    if not choices or len(choices) == 0:
        return None, f'{error_prefix}_no_choices'
    first_choice = choices[0] or {}
    message_obj = first_choice.get('message') or {}
    content_raw = message_obj.get('content')
    if isinstance(content_raw, list):
        content = ''.join(
            part.get('text', '') for part in content_raw
            if isinstance(part, dict)
        ).strip()
    else:
        content = (content_raw or '').strip()
    if not content:
        return None, f'{error_prefix}_empty_content'
    return content, None


def _call_external_chatbot_api(message, khachhang):
    candidates = _external_chatbot_candidates()
    if len(candidates) == 0:
        return {
            'answer': None,
            'provider': 'none',
            'error': 'no_configured_provider',
        }

    last_error = 'external_unknown_error'
    attempts = []
    for config in candidates:
        provider = config.get('provider') or 'unknown'
        answer, error = _call_external_chatbot_provider(config, message, khachhang)
        if answer:
            return {
                'answer': answer,
                'provider': provider,
                'error': None,
                'attempts': attempts + [provider],
            }
        # Retry once for transient failures before moving to next provider.
        if error and any(token in error for token in ['_http_5', 'url_error', 'timeout', 'parse_or_timeout']):
            retry_answer, retry_error = _call_external_chatbot_provider(config, message, khachhang)
            if retry_answer:
                return {
                    'answer': retry_answer,
                    'provider': provider,
                    'error': None,
                    'attempts': attempts + [provider],
                }
            error = retry_error or error

        attempts.append(provider)
        if error:
            last_error = error

    return {
        'answer': None,
        'provider': candidates[0].get('provider') or 'unknown',
        'error': last_error,
        'attempts': attempts,
    }


def _chatbot_internal_answer(message, khachhang):
    normalized = _normalize_chat_text(message)

    greeting_tokens = ['hi', 'hello', 'alo', 'xin chao', 'chao shop', 'chao ban']
    if normalized in greeting_tokens or normalized.startswith('hi ') or normalized.startswith('hello ') or normalized.startswith('xin chao'):
        return (
            'Chào bạn, mình có thể hỗ trợ tư vấn sản phẩm, khuyến mãi, size phù hợp, '
            'và theo dõi đơn hàng. Bạn cần mình hỗ trợ phần nào trước ạ?'
        )

    if any(token in normalized for token in ['khuyen mai', 'sale', 'giam gia', 'voucher']):
        promotions = _chat_get_active_promotions()
        if len(promotions) == 0:
            return 'Hiện tại chưa có chương trình khuyến mãi đang hoạt động. Bạn có thể xem thêm sản phẩm mới để mình tư vấn phù hợp nhé.'

        lines = ['Khuyến mãi đang áp dụng:']
        for promo in promotions[:3]:
            loai = (promo.LoaiGiam or '').strip()
            value = f"{int(promo.GiaTriGiam or 0)}%" if loai == 'PhanTram' else f"{int(promo.GiaTriGiam or 0):,}đ"
            until = promo.NgayKetThuc.strftime('%d/%m/%Y') if promo.NgayKetThuc else 'N/A'
            lines.append(f"- {promo.TenKhuyenMai}: giảm {value} (đến {until})")
        lines.append('Bạn muốn mình gợi ý sản phẩm nào đang áp dụng ưu đãi không?')
        return '\n'.join(lines)

    if any(token in normalized for token in ['don hang', 'ma don', 'van don', 'giao hang', 'thanh toan']):
        if not khachhang:
            return 'Bạn vui lòng đăng nhập để mình kiểm tra đơn hàng chính xác nhé.'

        order_id = None
        order_match = re.search(r'(?:ma don|don hang)\s*#?\s*(\d{1,12})', normalized)
        if order_match:
            order_id = int(order_match.group(1))

        order = _chat_get_order_summary(int(khachhang.KhachHangID), order_id)
        if not order:
            if order_id:
                return f'Mình chưa tìm thấy đơn hàng #{order_id} trong tài khoản của bạn. Bạn kiểm tra lại mã đơn giúp mình nhé.'
            return 'Bạn chưa có đơn hàng nào gần đây. Nếu cần mình có thể gợi ý sản phẩm phù hợp để đặt đơn mới.'

        ngay_dat = order.NgayDat.strftime('%d/%m/%Y %H:%M') if order.NgayDat else 'N/A'
        tong_tien = f"{int(order.TongTien or 0):,}đ"
        return (
            f"Đơn gần nhất #{order.DonHangID}: đặt lúc {ngay_dat}, tổng {tong_tien}. "
            f"Trạng thái đơn: {order.TrangThai or 'N/A'}. "
            f"Thanh toán: {order.TrangThaiThanhToan or 'N/A'}. "
            f"Vận chuyển: {order.TrangThaiHienTai or 'N/A'}."
        )

    if any(token in normalized for token in ['size', 'co chan', 'ban chan', 'rong chan']):
        return (
            'Để tư vấn size chuẩn, bạn cho mình chiều dài bàn chân (cm) và form mang (ôm chân hay thoải mái) nhé. '
            'Ví dụ: chân 25.5cm thường phù hợp size 40-41 tùy mẫu.'
        )

    product_keyword = ''
    budget_hint = _extract_budget_hint(message, normalized)
    product_intent_tokens = [
        'giay', 'san pham', 'danh muc', 'mua', 'gia',
        'mau gi', 'co mau gi', 'shop co', 'co gi', 'ban gi', 'hang moi', 'mau moi',
    ]
    if any(token in normalized for token in product_intent_tokens):
        cleaned = normalized
        cleaned = re.sub(r'\d[\d\.,]*\s*(k|ngan|nghin|tr|trieu|m|d|đ)?', ' ', cleaned)
        noise_phrases = [
            'shop', 'co', 'mau', 'gi', 'khong', 'a', 'ah', 'nhe', 'voi', 'minh',
            'ban', 'cho', 'xin', 'tu van', 'tu van giup', 'mua', 'nao', 'gia', 'khoang', 'tam',
        ]
        for phrase in noise_phrases:
            cleaned = re.sub(rf'\b{re.escape(phrase)}\b', ' ', cleaned)

        words = [word for word in re.split(r'[^a-z0-9]+', cleaned) if len(word) >= 2]
        keyword_guess = ' '.join(words[:4]).strip()

        if keyword_guess:
            product_keyword = keyword_guess
        else:
            product_keyword = ''

    if product_keyword or any(token in normalized for token in product_intent_tokens):
        min_price = budget_hint.get('min_price') if budget_hint else None
        max_price = budget_hint.get('max_price') if budget_hint else None
        target_price = budget_hint.get('target_price') if budget_hint else None

        products = _chat_find_products(
            product_keyword,
            min_price=min_price,
            max_price=max_price,
            target_price=target_price,
        )

        if len(products) == 0 and budget_hint:
            products = _chat_find_products(
                '',
                min_price=min_price,
                max_price=max_price,
                target_price=target_price,
            )

        if len(products) == 0:
            products = _chat_find_products(product_keyword)

        if len(products) == 0:
            products = _chat_find_products('', target_price=target_price)

        if len(products) > 0:
            if budget_hint:
                lines = [f"Mình chọn các mẫu {budget_hint.get('label')} bạn có thể tham khảo:"]
            else:
                lines = ['Một số sản phẩm bạn có thể tham khảo:']
            for sp in products[:5]:
                gia = f"{int(sp.Gia or 0):,}đ"
                lines.append(f"- {sp.TenSanPham} ({sp.TenDanhMuc}) - {gia} | /san-pham/{sp.SanPhamID}")
            if budget_hint:
                lines.append('Bạn muốn mình lọc thêm theo giày nam/nữ hoặc kiểu đi làm, đi chơi không?')
            else:
                lines.append('Bạn muốn mình lọc theo tầm giá hoặc danh mục cụ thể không?')
            return '\n'.join(lines)

    return (
        'Mình có thể hỗ trợ về sản phẩm, size, khuyến mãi và đơn hàng. '
        'Bạn cho mình biết nhu cầu cụ thể để mình tư vấn nhanh và chính xác hơn nhé.'
    )


def _google_callback_url():
    base_url = (os.getenv('GOOGLE_OAUTH_BASE_URL') or '').strip().rstrip('/')
    if base_url:
        return base_url + url_for('user.google_callback')
    return request.url_root.rstrip('/') + url_for('user.google_callback')


def _render_verify_email_page(email='', next_url='', error=None, success=None):
    return render_template(
        'User/verify_email.html',
        email=(email or '').strip().lower(),
        next_url=_safe_next_url(next_url),
        error=error,
        success=success,
    )


def _issue_customer_email_verification(email, ho_ten):
    verification_code = generate_email_verification_code()
    updated = thuc_thi(
        """
        UPDATE KHACHHANG
        SET EmailDaXacMinh = 0,
            MaXacMinhEmail = ?,
            MaXacMinhHetHan = DATEADD(MINUTE, 10, GETDATE())
        WHERE Email = ?
        """,
        (verification_code, email)
    )
    if not updated:
        return False
    return send_registration_verification_email(email, ho_ten, verification_code)


def _exchange_google_profile(code, redirect_uri):
    client_id, client_secret, configured = _google_oauth_configured()
    if not configured:
        raise ValueError('google_not_configured')

    token_payload = {
        'code': code,
        'client_id': client_id,
        'client_secret': client_secret,
        'redirect_uri': redirect_uri,
        'grant_type': 'authorization_code',
    }
    token_req = urllib.request.Request(
        GOOGLE_TOKEN_URL,
        data=urllib.parse.urlencode(token_payload).encode('utf-8'),
        headers={'Content-Type': 'application/x-www-form-urlencoded'},
        method='POST',
    )
    with urllib.request.urlopen(token_req, timeout=15) as token_resp:
        token_data = json.loads(token_resp.read().decode('utf-8'))

    access_token = (token_data.get('access_token') or '').strip()
    if not access_token:
        raise ValueError('missing_access_token')

    info_req = urllib.request.Request(
        GOOGLE_USERINFO_URL,
        headers={'Authorization': f'Bearer {access_token}'},
        method='GET',
    )
    with urllib.request.urlopen(info_req, timeout=15) as info_resp:
        return json.loads(info_resp.read().decode('utf-8'))


def _current_customer():
    kh_id = session.get('khachhang_id')
    if not kh_id:
        return None

    rows = lay_du_lieu(
        """
        SELECT KhachHangID, TaiKhoan, Email, HoTen, DienThoai, DiaChi, NgaySinh, HangThanhVien, TrangThai
        FROM KHACHHANG
        WHERE KhachHangID = ?
        """,
        (int(kh_id),)
    )

    if len(rows) == 0:
        session.pop('khachhang_id', None)
        return None

    if int(rows[0].TrangThai or 0) != 1:
        session.pop('khachhang_id', None)
        return None

    return rows[0]


def _get_cart_badge_count(khachhang_id):
    if not khachhang_id:
        return 0

    rows = lay_du_lieu(
        """
        SELECT ISNULL(SUM(gct.SoLuong), 0) AS TongSoLuong
        FROM GIOHANG gh
        LEFT JOIN GIOHANG_CHITIET gct ON gct.GioHangID = gh.GioHangID
        WHERE gh.KhachHangID = ?
        """,
        (int(khachhang_id),)
    )
    if len(rows) == 0:
        return 0
    return max(0, int(rows[0].TongSoLuong or 0))


@user_bp.context_processor
def _inject_user_layout_context():
    khachhang = _current_customer()
    cart_badge_count = 0
    if khachhang:
        cart_badge_count = _get_cart_badge_count(int(khachhang.KhachHangID))
    return {
        'cart_badge_count': cart_badge_count,
    }


def _to_date_input_value(value):
    if not value:
        return ''
    return str(value)[:10]


def _profile_view_model(khachhang):
    return {
        'KhachHangID': getattr(khachhang, 'KhachHangID', None),
        'TaiKhoan': getattr(khachhang, 'TaiKhoan', ''),
        'HoTen': getattr(khachhang, 'HoTen', ''),
        'Email': getattr(khachhang, 'Email', ''),
        'DienThoai': getattr(khachhang, 'DienThoai', ''),
        'DiaChi': getattr(khachhang, 'DiaChi', ''),
        'NgaySinh': getattr(khachhang, 'NgaySinh', None),
        'NgaySinhInput': _to_date_input_value(getattr(khachhang, 'NgaySinh', None)),
        'HangThanhVien': getattr(khachhang, 'HangThanhVien', ''),
    }


def _get_or_create_cart_id(khachhang_id):
    rows = lay_du_lieu(
        "SELECT TOP 1 GioHangID FROM GIOHANG WHERE KhachHangID = ?",
        (int(khachhang_id),)
    )
    if len(rows) > 0:
        return int(rows[0].GioHangID)

    created = lay_du_lieu(
        """
        INSERT INTO GIOHANG (KhachHangID)
        OUTPUT INSERTED.GioHangID
        VALUES (?)
        """,
        (int(khachhang_id),)
    )
    if len(created) == 0:
        return None
    return int(created[0][0])


def _get_default_size_for_product(sanpham_id):
    rows = lay_du_lieu(
        """
        SELECT TOP 1 tk.SizeID, sz.GiaTriSize, tk.SoLuong
        FROM TONKHO tk
        INNER JOIN SIZE sz ON sz.SizeID = tk.SizeID
        WHERE tk.SanPhamID = ?
            AND tk.SoLuong > 0
            AND sz.TrangThai = 1
        ORDER BY sz.GiaTriSize ASC
        """,
        (int(sanpham_id),)
    )
    if len(rows) == 0:
        return None
    return rows[0]


def _get_available_sizes_for_product(sanpham_id):
    rows = lay_du_lieu(
        """
        SELECT
            sz.SizeID,
            sz.GiaTriSize,
            ISNULL(tk.SoLuong, 0) AS SoLuong
        FROM SIZE sz
        LEFT JOIN TONKHO tk ON tk.SizeID = sz.SizeID AND tk.SanPhamID = ?
        WHERE sz.TrangThai = 1
        ORDER BY sz.GiaTriSize ASC
        """,
        (int(sanpham_id),)
    )

    items = []
    for row in rows:
        so_luong = int(row.SoLuong or 0)
        items.append({
            'SizeID': int(row.SizeID),
            'GiaTriSize': int(row.GiaTriSize or 0),
            'SoLuong': so_luong,
            'ConHang': so_luong > 0,
        })
    return items


def _get_cart_items(khachhang_id, keyword='', favorite_only=False):
    keyword = (keyword or '').strip().lower()

    rows = lay_du_lieu(
        """
        SELECT
            gct.ChiTietID,
            gct.GioHangID,
            gct.SanPhamID,
            gct.SizeID,
            gct.SoLuong,
            sp.TenSanPham,
            sp.Gia,
            sz.GiaTriSize,
            CASE WHEN yt.YeuThichID IS NULL THEN 0 ELSE 1 END AS IsYeuThich,
            ISNULL(img.UrlAnh, '') AS UrlAnh,
            ISNULL(tk.SoLuong, 0) AS TonKhoCon,
            kmx.LoaiGiam,
            kmx.GiaTriGiam,
            CASE
                WHEN kmx.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - kmx.GiaTriGiam) / 100.0
                WHEN kmx.LoaiGiam = N'TienMat' THEN CASE WHEN sp.Gia - kmx.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - kmx.GiaTriGiam END
                ELSE sp.Gia
            END AS DonGiaHienTai
        FROM GIOHANG gh
        INNER JOIN GIOHANG_CHITIET gct ON gct.GioHangID = gh.GioHangID
        INNER JOIN SANPHAM sp ON sp.SanPhamID = gct.SanPhamID
        INNER JOIN SIZE sz ON sz.SizeID = gct.SizeID
        LEFT JOIN YEUTHICH yt ON yt.SanPhamID = gct.SanPhamID AND yt.KhachHangID = gh.KhachHangID
        LEFT JOIN TONKHO tk ON tk.SanPhamID = gct.SanPhamID AND tk.SizeID = gct.SizeID
        OUTER APPLY (
            SELECT TOP 1 UrlAnh
            FROM HINHANH_SANPHAM
            WHERE SanPhamID = sp.SanPhamID
            ORDER BY LaAnhChinh DESC, HinhAnhID ASC
        ) img
        OUTER APPLY (
            SELECT TOP 1 km.LoaiGiam, km.GiaTriGiam
            FROM SANPHAM_KHUYENMAI spkm
            INNER JOIN KHUYENMAI km ON km.KhuyenMaiID = spkm.KhuyenMaiID
            WHERE spkm.SanPhamID = sp.SanPhamID
                AND km.TrangThai = 1
                AND GETDATE() BETWEEN km.NgayBatDau AND km.NgayKetThuc
            ORDER BY
                CASE
                    WHEN km.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - km.GiaTriGiam) / 100.0
                    WHEN km.LoaiGiam = N'TienMat' THEN CASE WHEN sp.Gia - km.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - km.GiaTriGiam END
                    ELSE sp.Gia
                END ASC,
                km.KhuyenMaiID DESC
        ) kmx
        WHERE gh.KhachHangID = ?
        ORDER BY gct.ChiTietID DESC
        """,
        (int(khachhang_id),)
    )

    items = []
    total_quantity = 0
    total_amount = 0.0
    for row in rows:
        # Apply Python-side filtering
        if keyword and keyword not in row.TenSanPham.lower():
            continue
        if favorite_only and int(row.IsYeuThich or 0) == 0:
            continue

        unit_price = float(row.DonGiaHienTai or row.Gia or 0)
        quantity = int(row.SoLuong or 0)
        line_total = unit_price * quantity
        total_quantity += quantity
        total_amount += line_total
        items.append({
            'ChiTietID': int(row.ChiTietID),
            'GioHangID': int(row.GioHangID),
            'SanPhamID': int(row.SanPhamID),
            'SizeID': int(row.SizeID),
            'SoLuong': quantity,
            'TenSanPham': row.TenSanPham,
            'GiaTriSize': int(row.GiaTriSize or 0),
            'IsYeuThich': int(row.IsYeuThich or 0) == 1,
            'TonKhoCon': int(row.TonKhoCon or 0),
            'DonGia': unit_price,
            'DonGiaText': _format_vnd(unit_price),
            'ThanhTien': line_total,
            'ThanhTienText': _format_vnd(line_total),
            'UrlAnh': row.UrlAnh or 'https://images.unsplash.com/photo-1549298916-b41d501d3772?w=900',
            'Sizes': _get_available_sizes_for_product(int(row.SanPhamID)),
        })

    return {
        'items': items,
        'total_quantity': total_quantity,
        'total_amount': total_amount,
        'total_amount_text': _format_vnd(total_amount),
    }


def _toggle_favorite(khachhang_id, sanpham_id):
    product_rows = lay_du_lieu(
        "SELECT TOP 1 SanPhamID, TrangThai FROM SANPHAM WHERE SanPhamID = ?",
        (int(sanpham_id),)
    )
    if len(product_rows) == 0 or int(product_rows[0].TrangThai or 0) != 1:
        return False, False, 'Sản phẩm không tồn tại hoặc đã ngừng kinh doanh.'

    existing = lay_du_lieu(
        "SELECT TOP 1 YeuThichID FROM YEUTHICH WHERE KhachHangID = ? AND SanPhamID = ?",
        (int(khachhang_id), int(sanpham_id))
    )
    if len(existing) > 0:
        ok = thuc_thi(
            "DELETE FROM YEUTHICH WHERE YeuThichID = ?",
            (int(existing[0].YeuThichID),)
        )
        return ok, False, 'Đã bỏ khỏi danh sách yêu thích.' if ok else 'Không thể cập nhật yêu thích.'

    ok = thuc_thi(
        "INSERT INTO YEUTHICH (KhachHangID, SanPhamID) VALUES (?, ?)",
        (int(khachhang_id), int(sanpham_id))
    )
    return ok, True, 'Đã thêm vào danh sách yêu thích.' if ok else 'Không thể cập nhật yêu thích.'


def _add_product_to_cart(khachhang_id, sanpham_id, quantity=1, size_id=None):
    cart_id = _get_or_create_cart_id(khachhang_id)
    if not cart_id:
        return False, 'Không thể tạo giỏ hàng.'

    product_rows = lay_du_lieu(
        "SELECT TOP 1 SanPhamID, TrangThai FROM SANPHAM WHERE SanPhamID = ?",
        (int(sanpham_id),)
    )
    if len(product_rows) == 0 or int(product_rows[0].TrangThai or 0) != 1:
        return False, 'Sản phẩm không tồn tại hoặc đã ngừng kinh doanh.'

    if size_id is None:
        return False, 'Vui lòng chọn size trước khi thêm vào giỏ hàng.'

    try:
        size_id = int(size_id)
    except (TypeError, ValueError):
        return False, 'Size không hợp lệ.'

    selected_size_rows = lay_du_lieu(
        """
        SELECT TOP 1 tk.SoLuong
        FROM TONKHO tk
        INNER JOIN SIZE sz ON sz.SizeID = tk.SizeID
        WHERE tk.SanPhamID = ? AND tk.SizeID = ? AND sz.TrangThai = 1
        """,
        (int(sanpham_id), size_id)
    )
    if len(selected_size_rows) == 0:
        return False, 'Size không tồn tại cho sản phẩm này.'
    stock_qty = int(selected_size_rows[0].SoLuong or 0)
    if stock_qty <= 0:
        return False, 'Size đã chọn hiện đang hết hàng.'

    existing = lay_du_lieu(
        """
        SELECT TOP 1 ChiTietID, SoLuong
        FROM GIOHANG_CHITIET
        WHERE GioHangID = ? AND SanPhamID = ? AND SizeID = ?
        """,
        (cart_id, int(sanpham_id), size_id)
    )

    qty = max(1, int(quantity or 1))

    if len(existing) > 0:
        current_qty = int(existing[0].SoLuong or 0)
        new_qty = current_qty + qty
        if new_qty > stock_qty:
            new_qty = stock_qty
        if new_qty <= 0:
            new_qty = 1
        ok = thuc_thi(
            "UPDATE GIOHANG_CHITIET SET SoLuong = ? WHERE ChiTietID = ?",
            (new_qty, int(existing[0].ChiTietID))
        )
        return ok, 'Đã cập nhật số lượng trong giỏ hàng.' if ok else 'Không thể cập nhật giỏ hàng.'

    if qty > stock_qty:
        return False, 'Số lượng vượt quá tồn kho hiện tại.'

    ok = thuc_thi(
        """
        INSERT INTO GIOHANG_CHITIET (GioHangID, SanPhamID, SizeID, SoLuong)
        VALUES (?, ?, ?, ?)
        """,
        (cart_id, int(sanpham_id), size_id, qty)
    )
    return ok, 'Đã thêm sản phẩm vào giỏ hàng.' if ok else 'Không thể thêm vào giỏ hàng.'


def _parse_selected_item_ids(raw_value):
    raw = (raw_value or '').strip()
    if not raw:
        return []

    ids = []
    for token in raw.split(','):
        value = token.strip()
        if not value:
            continue
        try:
            item_id = int(value)
        except ValueError:
            continue
        if item_id > 0 and item_id not in ids:
            ids.append(item_id)
    return ids


def _filter_cart_items_by_selected(cart, selected_item_ids):
    selected_set = set(int(item_id) for item_id in (selected_item_ids or []) if int(item_id) > 0)
    if not selected_set:
        return {
            'items': [],
            'total_quantity': 0,
            'total_amount': 0.0,
            'total_amount_text': _format_vnd(0),
        }

    filtered_items = []
    total_quantity = 0
    total_amount = 0.0
    for item in cart.get('items', []):
        if int(item.get('ChiTietID') or 0) not in selected_set:
            continue
        filtered_items.append(item)
        total_quantity += int(item.get('SoLuong') or 0)
        total_amount += float(item.get('ThanhTien') or 0)

    return {
        'items': filtered_items,
        'total_quantity': total_quantity,
        'total_amount': total_amount,
        'total_amount_text': _format_vnd(total_amount),
    }


def _place_order_from_cart(khachhang_id, ho_ten, so_dien_thoai, dia_chi_giao, phuong_thuc, selected_item_ids=None):
    selected_item_ids = [int(item_id) for item_id in (selected_item_ids or []) if int(item_id) > 0]
    phuong_thuc = _normalize_payment_method(phuong_thuc)
    conn = ket_noi_sqlserver()
    if conn is None:
        return False, 'Không thể kết nối cơ sở dữ liệu.', None

    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT TOP 1 GioHangID FROM GIOHANG WHERE KhachHangID = ?",
            (int(khachhang_id),)
        )
        cart_row = cursor.fetchone()
        if not cart_row:
            conn.rollback()
            return False, 'Giỏ hàng đang trống.', None

        cart_id = int(cart_row[0])
        item_sql = """
            SELECT
                gct.ChiTietID,
                gct.SanPhamID,
                gct.SizeID,
                gct.SoLuong,
                sp.Gia,
                ISNULL(tk.SoLuong, 0) AS TonKhoCon,
                kmx.LoaiGiam,
                kmx.GiaTriGiam
            FROM GIOHANG_CHITIET gct
            INNER JOIN SANPHAM sp ON sp.SanPhamID = gct.SanPhamID
            LEFT JOIN TONKHO tk ON tk.SanPhamID = gct.SanPhamID AND tk.SizeID = gct.SizeID
            OUTER APPLY (
                SELECT TOP 1 km.LoaiGiam, km.GiaTriGiam
                FROM SANPHAM_KHUYENMAI spkm
                INNER JOIN KHUYENMAI km ON km.KhuyenMaiID = spkm.KhuyenMaiID
                WHERE spkm.SanPhamID = sp.SanPhamID
                    AND km.TrangThai = 1
                    AND GETDATE() BETWEEN km.NgayBatDau AND km.NgayKetThuc
                ORDER BY
                    CASE
                        WHEN km.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - km.GiaTriGiam) / 100.0
                        WHEN km.LoaiGiam = N'TienMat' THEN CASE WHEN sp.Gia - km.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - km.GiaTriGiam END
                        ELSE sp.Gia
                    END ASC,
                    km.KhuyenMaiID DESC
            ) kmx
            WHERE gct.GioHangID = ?
        """
        item_params = [cart_id]
        if selected_item_ids:
            placeholders = ','.join('?' for _ in selected_item_ids)
            item_sql += f" AND gct.ChiTietID IN ({placeholders})"
            item_params.extend(selected_item_ids)
        cursor.execute(item_sql, tuple(item_params))
        cart_items = cursor.fetchall()
        if len(cart_items) == 0:
            conn.rollback()
            return False, 'Bạn chưa chọn sản phẩm để thanh toán.', None

        total_amount = 0.0
        normalized_items = []
        for row in cart_items:
            quantity = int(row.SoLuong or 0)
            stock_left = int(row.TonKhoCon or 0)
            if quantity <= 0 or quantity > stock_left:
                conn.rollback()
                return False, 'Có sản phẩm trong giỏ vượt quá tồn kho hiện tại.', None
            unit_price = float(row.Gia or 0)
            if row.LoaiGiam == 'PhanTram':
                unit_price = unit_price * (100.0 - float(row.GiaTriGiam or 0)) / 100.0
            elif row.LoaiGiam == 'TienMat':
                unit_price = max(0.0, unit_price - float(row.GiaTriGiam or 0))
            total_amount += unit_price * quantity
            normalized_items.append({
                'ChiTietID': int(row.ChiTietID),
                'SanPhamID': int(row.SanPhamID),
                'SizeID': int(row.SizeID),
                'SoLuong': quantity,
                'DonGia': unit_price,
            })

        cursor.execute(
            """
            INSERT INTO DONHANG (KhachHangID, TongTien, TrangThai, DiaChiGiao, SoDienThoaiNhan)
            OUTPUT INSERTED.DonHangID
            VALUES (?, ?, N'Chờ xác nhận', ?, ?)
            """,
            (int(khachhang_id), total_amount, dia_chi_giao, so_dien_thoai)
        )
        order_row = cursor.fetchone()
        if not order_row:
            conn.rollback()
            return False, 'Không thể tạo đơn hàng.', None
        don_hang_id = int(order_row[0])

        for item in normalized_items:
            cursor.execute(
                """
                INSERT INTO CHITIET_DONHANG (DonHangID, SanPhamID, SizeID, SoLuong, DonGia)
                VALUES (?, ?, ?, ?, ?)
                """,
                (don_hang_id, item['SanPhamID'], item['SizeID'], item['SoLuong'], item['DonGia'])
            )
            cursor.execute(
                """
                UPDATE TONKHO
                SET SoLuong = SoLuong - ?, NgayCapNhat = GETDATE()
                WHERE SanPhamID = ? AND SizeID = ? AND SoLuong >= ?
                """,
                (item['SoLuong'], item['SanPhamID'], item['SizeID'], item['SoLuong'])
            )
            if cursor.rowcount == 0:
                conn.rollback()
                return False, 'Tồn kho đã thay đổi, vui lòng kiểm tra lại giỏ hàng.', None

        transfer_reference = _generate_transfer_reference(don_hang_id) if phuong_thuc == 'Chuyển khoản' else None
        cursor.execute(
            """
            INSERT INTO THANHTOAN (DonHangID, SoTien, PhuongThuc, TrangThai, MaGiaoDich)
            VALUES (?, ?, ?, N'Chưa thanh toán', ?)
            """,
            (don_hang_id, total_amount, phuong_thuc, transfer_reference)
        )
        cursor.execute(
            """
            INSERT INTO VANCHUYEN (DonHangID, DonViVanChuyen, MaVanDon, TrangThaiHienTai)
            OUTPUT INSERTED.VanChuyenID
            VALUES (?, N'WEBGIAYDA Express', ?, N'Chờ lấy hàng')
            """,
            (don_hang_id, generate_tracking_code(don_hang_id))
        )
        shipping_row = cursor.fetchone()
        van_chuyen_id = int(shipping_row[0]) if shipping_row else None
        if van_chuyen_id:
            cursor.execute(
                """
                INSERT INTO VANCHUYEN_LICHSU (VanChuyenID, TrangThai, DiaDiem, GhiChu)
                VALUES (?, N'Chờ lấy hàng', N'Kho WEBGIAYDA', N'Đơn hàng vừa được tạo trên hệ thống')
                """,
                (van_chuyen_id,)
            )

        if normalized_items:
            purchased_ids = [item['ChiTietID'] for item in normalized_items]
            placeholders = ','.join('?' for _ in purchased_ids)
            delete_sql = f"DELETE FROM GIOHANG_CHITIET WHERE GioHangID = ? AND ChiTietID IN ({placeholders})"
            cursor.execute(delete_sql, tuple([cart_id] + purchased_ids))
        cursor.execute(
            """
            UPDATE KHACHHANG
            SET HoTen = ?, DienThoai = ?, DiaChi = ?
            WHERE KhachHangID = ?
            """,
            (ho_ten, so_dien_thoai, dia_chi_giao, int(khachhang_id))
        )
        conn.commit()
        return True, 'Đặt hàng thành công.', don_hang_id
    except Exception:
        conn.rollback()
        return False, 'Không thể tạo đơn hàng, vui lòng thử lại.', None
    finally:
        conn.close()


def _get_orders(khachhang_id):
    rows = lay_du_lieu(
        """
        SELECT
            dh.DonHangID,
            dh.NgayDat,
            dh.TongTien,
            dh.TrangThai,
            dh.DiaChiGiao,
            dh.SoDienThoaiNhan,
            tt.PhuongThuc,
            tt.TrangThai AS TrangThaiThanhToan,
            tt.MaGiaoDich,
            vc.VanChuyenID,
            vc.TrangThaiHienTai,
            vc.DonViVanChuyen,
            vc.MaVanDon,
            latest_history.TrangThai AS LichSuTrangThaiGanNhat,
            latest_history.DiaDiem AS LichSuDiaDiemGanNhat,
            latest_history.GhiChu AS LichSuGhiChuGanNhat,
            latest_history.ThoiGian AS LichSuThoiGianGanNhat
        FROM DONHANG dh
        LEFT JOIN THANHTOAN tt ON tt.DonHangID = dh.DonHangID
        LEFT JOIN VANCHUYEN vc ON vc.DonHangID = dh.DonHangID
        OUTER APPLY (
            SELECT TOP 1 TrangThai, DiaDiem, GhiChu, ThoiGian
            FROM VANCHUYEN_LICHSU
            WHERE VanChuyenID = vc.VanChuyenID
            ORDER BY ThoiGian DESC, LichSuID DESC
        ) latest_history
        WHERE dh.KhachHangID = ?
        ORDER BY dh.NgayDat DESC, dh.DonHangID DESC
        """,
        (int(khachhang_id),)
    )
    orders = []
    for row in rows:
        orders.append({
            'DonHangID': int(row.DonHangID),
            'NgayDat': row.NgayDat,
            'NgayDatText': str(row.NgayDat)[:16] if row.NgayDat else 'N/A',
            'TongTien': float(row.TongTien or 0),
            'TongTienText': _format_vnd(row.TongTien or 0),
            'TrangThai': row.TrangThai,
            'DiaChiGiao': row.DiaChiGiao,
            'SoDienThoaiNhan': row.SoDienThoaiNhan,
            'PhuongThuc': row.PhuongThuc or 'N/A',
            'TrangThaiThanhToan': _get_payment_status_label(row.TrangThaiThanhToan, row.PhuongThuc),
            'MaGiaoDich': row.MaGiaoDich or '',
            'TrangThaiVanChuyen': row.TrangThaiHienTai or 'N/A',
            'DonViVanChuyen': row.DonViVanChuyen or 'WEBGIAYDA Express',
            'MaVanDon': row.MaVanDon or 'Đang chờ hãng vận chuyển cấp mã',
            'CoVanChuyen': bool(getattr(row, 'VanChuyenID', None)),
            'LichSuVanChuyenGanNhat': {
                'TrangThai': row.LichSuTrangThaiGanNhat,
                'DiaDiem': row.LichSuDiaDiemGanNhat or 'Đang cập nhật',
                'GhiChu': row.LichSuGhiChuGanNhat or '',
                'ThoiGianText': str(row.LichSuThoiGianGanNhat)[:16] if row.LichSuThoiGianGanNhat else 'N/A',
            } if getattr(row, 'LichSuTrangThaiGanNhat', None) else None,
        })
    return orders


def _get_order_detail(khachhang_id, don_hang_id):
    order_rows = lay_du_lieu(
        """
        SELECT TOP 1
            dh.DonHangID,
            dh.NgayDat,
            dh.TongTien,
            dh.TrangThai,
            dh.DiaChiGiao,
            dh.SoDienThoaiNhan,
            tt.PhuongThuc,
            tt.TrangThai AS TrangThaiThanhToan,
            tt.MaGiaoDich,
            tt.NgayThanhToan,
            tt.LyDoTuChoi,
            vc.VanChuyenID,
            vc.TrangThaiHienTai,
            vc.DonViVanChuyen,
            vc.MaVanDon
        FROM DONHANG dh
        LEFT JOIN THANHTOAN tt ON tt.DonHangID = dh.DonHangID
        LEFT JOIN VANCHUYEN vc ON vc.DonHangID = dh.DonHangID
        WHERE dh.DonHangID = ? AND dh.KhachHangID = ?
        """,
        (int(don_hang_id), int(khachhang_id))
    )
    if len(order_rows) == 0:
        return None

    row = order_rows[0]
    item_rows = lay_du_lieu(
        """
        SELECT ctdh.ChiTietDonHangID, ctdh.SoLuong, ctdh.DonGia, sp.TenSanPham, sz.GiaTriSize,
               ISNULL(img.UrlAnh, '') AS UrlAnh
        FROM CHITIET_DONHANG ctdh
        INNER JOIN SANPHAM sp ON sp.SanPhamID = ctdh.SanPhamID
        INNER JOIN SIZE sz ON sz.SizeID = ctdh.SizeID
        OUTER APPLY (
            SELECT TOP 1 UrlAnh
            FROM HINHANH_SANPHAM
            WHERE SanPhamID = sp.SanPhamID
            ORDER BY LaAnhChinh DESC, HinhAnhID ASC
        ) img
        WHERE ctdh.DonHangID = ?
        ORDER BY ctdh.ChiTietDonHangID ASC
        """,
        (int(don_hang_id),)
    )
    history_rows = []
    if getattr(row, 'VanChuyenID', None):
        history_rows = lay_du_lieu(
            """
            SELECT TrangThai, DiaDiem, GhiChu, ThoiGian
            FROM VANCHUYEN_LICHSU
            WHERE VanChuyenID = ?
            ORDER BY ThoiGian DESC, LichSuID DESC
            """,
            (int(row.VanChuyenID),)
        )

    phuong_thuc = row.PhuongThuc or 'N/A'
    ma_giao_dich = (row.MaGiaoDich or '').strip()
    thong_tin_chuyen_khoan = None
    if _normalize_payment_method(phuong_thuc) == 'Chuyển khoản':
        ma_giao_dich = _ensure_transfer_reference_for_order(int(row.DonHangID), ma_giao_dich)
        thong_tin_chuyen_khoan = _get_bank_transfer_info(row.DonHangID, row.TongTien or 0)
        thong_tin_chuyen_khoan['TransferReference'] = ma_giao_dich or thong_tin_chuyen_khoan['TransferReference']

    return {
        'DonHangID': int(row.DonHangID),
        'NgayDatText': str(row.NgayDat)[:16] if row.NgayDat else 'N/A',
        'TongTienText': _format_vnd(row.TongTien or 0),
        'TrangThai': row.TrangThai,
        'DiaChiGiao': row.DiaChiGiao,
        'SoDienThoaiNhan': row.SoDienThoaiNhan,
        'PhuongThuc': phuong_thuc,
        'TrangThaiThanhToan': _get_payment_status_label(row.TrangThaiThanhToan, phuong_thuc),
        'MaGiaoDich': ma_giao_dich,
        'NgayThanhToanText': str(row.NgayThanhToan)[:16] if row.NgayThanhToan else '',
        'LyDoTuChoi': (row.LyDoTuChoi or '').strip(),
        'ThongTinChuyenKhoan': thong_tin_chuyen_khoan,
        'TrangThaiVanChuyen': row.TrangThaiHienTai or 'N/A',
        'DonViVanChuyen': row.DonViVanChuyen or 'WEBGIAYDA Express',
        'MaVanDon': row.MaVanDon or 'Đang chờ hãng vận chuyển cấp mã',
        'Items': [{
            'TenSanPham': item.TenSanPham,
            'GiaTriSize': int(item.GiaTriSize or 0),
            'SoLuong': int(item.SoLuong or 0),
            'DonGiaText': _format_vnd(item.DonGia or 0),
            'ThanhTienText': _format_vnd((item.DonGia or 0) * (item.SoLuong or 0)),
            'UrlAnh': item.UrlAnh or 'https://images.unsplash.com/photo-1549298916-b41d501d3772?w=900',
        } for item in item_rows],
        'LichSuVanChuyen': [{
            'TrangThai': history.TrangThai,
            'DiaDiem': history.DiaDiem or 'Đang cập nhật',
            'GhiChu': history.GhiChu or '',
            'ThoiGianText': str(history.ThoiGian)[:16] if history.ThoiGian else 'N/A',
        } for history in history_rows],
    }


@user_bp.route('/thong-tin', methods=['GET', 'POST'])
def thong_tin():
    khachhang = _current_customer()
    if not khachhang:
        return redirect(url_for('user.login', next=url_for('user.thong_tin')))

    if request.method == 'POST':
        ho_ten = (request.form.get('ho_ten') or '').strip()
        email = (request.form.get('email') or '').strip().lower()
        dien_thoai = (request.form.get('dien_thoai') or '').strip()
        dia_chi = (request.form.get('dia_chi') or '').strip()
        ngay_sinh = (request.form.get('ngay_sinh') or '').strip()

        form_data = {
            'KhachHangID': khachhang.KhachHangID,
            'TaiKhoan': getattr(khachhang, 'TaiKhoan', ''),
            'HoTen': ho_ten,
            'Email': email,
            'DienThoai': dien_thoai,
            'DiaChi': dia_chi,
            'NgaySinh': ngay_sinh,
            'NgaySinhInput': ngay_sinh,
            'HangThanhVien': getattr(khachhang, 'HangThanhVien', ''),
        }

        if not ho_ten or not email:
            return render_template(
                'User/thongtin/index.html',
                khachhang=form_data,
                error='Vui lòng nhập họ tên và email.',
                success=None,
            )

        if '@' not in email or ' ' in email:
            return render_template(
                'User/thongtin/index.html',
                khachhang=form_data,
                error='Email không hợp lệ.',
                success=None,
            )

        if dien_thoai and not _is_valid_phone(dien_thoai):
            return render_template(
                'User/thongtin/index.html',
                khachhang=form_data,
                error='Số điện thoại không đúng định dạng (bắt đầu bằng 0, 10-11 số).',
                success=None,
            )

        existing = lay_du_lieu(
            """
            SELECT TOP 1 KhachHangID
            FROM KHACHHANG
            WHERE Email = ? AND KhachHangID <> ?
            """,
            (email, int(khachhang.KhachHangID))
        )
        if len(existing) > 0:
            return render_template(
                'User/thongtin/index.html',
                khachhang=form_data,
                error='Email đã được sử dụng bởi tài khoản khác.',
                success=None,
            )

        email_changed = email != (getattr(khachhang, 'Email', '') or '').strip().lower()

        if email_changed and not _is_gmail_email(email):
            return render_template(
                'User/thongtin/index.html',
                khachhang=form_data,
                error='Email mới phải là Gmail hợp lệ (@gmail.com).',
                success=None,
            )

        verification_code = generate_email_verification_code() if email_changed else None

        if email_changed and not is_email_delivery_configured():
            return render_template(
                'User/thongtin/index.html',
                khachhang=form_data,
                error='Chưa cấu hình gửi email xác minh nên chưa thể đổi email tài khoản.',
                success=None,
            )

        updated = thuc_thi(
            """
            UPDATE KHACHHANG
            SET HoTen = ?, Email = ?, DienThoai = ?, DiaChi = ?, NgaySinh = ?,
                EmailDaXacMinh = CASE WHEN ? = 1 THEN 0 ELSE EmailDaXacMinh END,
                MaXacMinhEmail = CASE WHEN ? = 1 THEN ? ELSE MaXacMinhEmail END,
                MaXacMinhHetHan = CASE WHEN ? = 1 THEN DATEADD(MINUTE, 10, GETDATE()) ELSE MaXacMinhHetHan END
            WHERE KhachHangID = ?
            """,
            (
                ho_ten,
                email,
                dien_thoai if dien_thoai else None,
                dia_chi if dia_chi else None,
                ngay_sinh if ngay_sinh else None,
                1 if email_changed else 0,
                1 if email_changed else 0,
                verification_code,
                1 if email_changed else 0,
                int(khachhang.KhachHangID),
            )
        )

        if not updated:
            return render_template(
                'User/thongtin/index.html',
                khachhang=form_data,
                error='Không thể cập nhật thông tin. Vui lòng thử lại.',
                success=None,
            )

        if email_changed and not send_registration_verification_email(email, ho_ten, verification_code):
            return render_template(
                'User/thongtin/index.html',
                khachhang=form_data,
                error='Đã cập nhật email mới nhưng chưa thể gửi mã xác minh. Vui lòng dùng chức năng gửi lại mã ở màn hình đăng nhập.',
                success=None,
            )

        khachhang = _current_customer()
        return render_template(
            'User/thongtin/index.html',
            khachhang=_profile_view_model(khachhang),
            error=None,
            success='Cập nhật thông tin thành công. Vui lòng xác minh email mới nếu bạn vừa thay đổi địa chỉ email.' if email_changed else 'Cập nhật thông tin thành công.',
        )

    return render_template(
        'User/thongtin/index.html',
        khachhang=_profile_view_model(khachhang),
        error=None,
        success=None,
    )


def _format_vnd(value):
    try:
        amount = float(value or 0)
    except (TypeError, ValueError):
        amount = 0
    return f"{amount:,.0f}".replace(',', '.') + "đ"


def _normalize_payment_method(method):
    normalized = (method or '').strip().lower()
    if normalized in {
        'chuyển khoản',
        'chuyen khoan',
        'chuyển-khoản',
        'chuyen-khoan',
        'chuyenkhoan',
        'chuyểnkhoản',
        'chuyển khoảng',
        'chuyen khoang',
        'bank_transfer',
        'transfer',
    }:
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


def _generate_transfer_reference(order_id):
    random_suffix = ''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(6))
    return f"WGD{int(order_id):06d}-{random_suffix}"


def _ensure_transfer_reference_for_order(order_id, existing_reference=''):
    reference = (existing_reference or '').strip()
    if reference:
        return reference

    generated_reference = _generate_transfer_reference(order_id)
    thuc_thi(
        "UPDATE THANHTOAN SET MaGiaoDich = ? WHERE DonHangID = ? AND (MaGiaoDich IS NULL OR LTRIM(RTRIM(MaGiaoDich)) = '')",
        (generated_reference, int(order_id))
    )
    return generated_reference


def _get_bank_transfer_info(order_id=None, total_amount=None):
    transfer_reference = _generate_transfer_reference(order_id) if order_id else ''
    bank_name = (os.getenv('BANK_NAME') or 'Vietcombank').strip()
    bank_bin = (os.getenv('BANK_BIN') or '970436').strip()
    account_number = (os.getenv('BANK_ACCOUNT_NUMBER') or '0123456789').strip()
    account_holder = (os.getenv('BANK_ACCOUNT_NAME') or 'WEBGIAYDA').strip()
    qr_image_url = (os.getenv('BANK_QR_IMAGE_URL') or '').strip()
    amount_value = int(float(total_amount or 0)) if str(total_amount or '').strip() else 0

    if not qr_image_url and bank_bin and account_number:
        qr_query = urllib.parse.urlencode({
            'amount': str(max(0, amount_value)),
            'addInfo': transfer_reference,
            'accountName': account_holder,
        })
        qr_image_url = f"https://img.vietqr.io/image/{bank_bin}-{account_number}-compact2.png?{qr_query}"

    return {
        'BankName': bank_name,
        'BankBin': bank_bin,
        'AccountNumber': account_number,
        'AccountHolder': account_holder,
        'TransferReference': transfer_reference,
        'AmountText': _format_vnd(total_amount or 0),
        'QrImageUrl': qr_image_url,
    }


def _mark_customer_transfer_confirmed(khachhang_id, don_hang_id):
    rows = lay_du_lieu(
        """
        SELECT TOP 1
            dh.DonHangID,
            tt.PhuongThuc,
            tt.TrangThai,
            tt.MaGiaoDich
        FROM DONHANG dh
        LEFT JOIN THANHTOAN tt ON tt.DonHangID = dh.DonHangID
        WHERE dh.DonHangID = ? AND dh.KhachHangID = ?
        """,
        (int(don_hang_id), int(khachhang_id))
    )
    if len(rows) == 0:
        return False, 'Không tìm thấy đơn hàng để xác nhận thanh toán.'

    payment_method = _normalize_payment_method(getattr(rows[0], 'PhuongThuc', ''))
    payment_status = (getattr(rows[0], 'TrangThai', '') or '').strip()

    if payment_method != 'Chuyển khoản':
        return False, 'Đơn hàng này không sử dụng phương thức chuyển khoản.'

    if payment_status == 'Đã thanh toán':
        return False, 'Đơn hàng này đã được xác nhận thanh toán trước đó.'

    if payment_status not in {'Chưa thanh toán', 'Chờ xác nhận', 'Từ chối đối soát'}:
        return False, 'Không thể xác nhận chuyển khoản ở trạng thái hiện tại.'

    transfer_reference = _ensure_transfer_reference_for_order(
        int(don_hang_id),
        getattr(rows[0], 'MaGiaoDich', '')
    )

    updated = thuc_thi(
        """
        UPDATE THANHTOAN
        SET TrangThai = N'Đã thanh toán',
            NgayThanhToan = GETDATE(),
            MaGiaoDich = ?,
            LyDoTuChoi = NULL
        WHERE DonHangID = ? AND TrangThai IN (N'Chưa thanh toán', N'Chờ xác nhận', N'Từ chối đối soát')
        """,
        (transfer_reference, int(don_hang_id))
    )
    if not updated:
        return False, 'Không thể ghi nhận yêu cầu xác nhận thanh toán, vui lòng thử lại.'

    return True, 'Đã ghi nhận thanh toán thành công.'


def _simulate_mock_bank_transfer(khachhang_id, don_hang_id, outcome):
    normalized_outcome = (outcome or '').strip().lower()
    if normalized_outcome not in {'success', 'failed'}:
        return False, 'Kết quả mô phỏng ngân hàng không hợp lệ.'

    rows = lay_du_lieu(
        """
        SELECT TOP 1
            dh.DonHangID,
            tt.PhuongThuc,
            tt.TrangThai,
            tt.MaGiaoDich
        FROM DONHANG dh
        LEFT JOIN THANHTOAN tt ON tt.DonHangID = dh.DonHangID
        WHERE dh.DonHangID = ? AND dh.KhachHangID = ?
        """,
        (int(don_hang_id), int(khachhang_id))
    )
    if len(rows) == 0:
        return False, 'Không tìm thấy đơn hàng để mô phỏng thanh toán.'

    row = rows[0]
    payment_method = _normalize_payment_method(getattr(row, 'PhuongThuc', ''))
    payment_status = (getattr(row, 'TrangThai', '') or '').strip()

    if payment_method != 'Chuyển khoản':
        return False, 'Mô phỏng ngân hàng chỉ áp dụng cho đơn chuyển khoản.'

    if payment_status == 'Đã thanh toán':
        return False, 'Đơn hàng này đã thanh toán, không cần mô phỏng thêm.'

    transfer_reference = (getattr(row, 'MaGiaoDich', '') or '').strip()
    if not transfer_reference:
        transfer_reference = _generate_transfer_reference(don_hang_id)
        thuc_thi(
            "UPDATE THANHTOAN SET MaGiaoDich = ? WHERE DonHangID = ?",
            (transfer_reference, int(don_hang_id))
        )

    if normalized_outcome == 'success':
        updated = thuc_thi(
            """
            UPDATE THANHTOAN
            SET TrangThai = N'Đã thanh toán',
                NgayThanhToan = GETDATE(),
                MaGiaoDich = ?,
                LyDoTuChoi = NULL
            WHERE DonHangID = ?
              AND TrangThai IN (N'Chưa thanh toán', N'Từ chối đối soát', N'Chờ xác nhận')
            """,
            (transfer_reference, int(don_hang_id))
        )
        if not updated:
            return False, 'Không thể ghi nhận giao dịch mô phỏng thành công.'
        return True, 'Mô phỏng thành công: đơn hàng đã được ghi nhận thanh toán.'

    updated = thuc_thi(
        """
        UPDATE THANHTOAN
        SET TrangThai = N'Từ chối đối soát',
            LyDoTuChoi = N'Mô phỏng ngân hàng: giao dịch thất bại hoặc sai nội dung chuyển khoản',
            NgayThanhToan = NULL
        WHERE DonHangID = ?
          AND TrangThai IN (N'Chưa thanh toán', N'Từ chối đối soát', N'Chờ xác nhận')
        """,
        (int(don_hang_id),)
    )
    if not updated:
        return False, 'Không thể ghi nhận giao dịch mô phỏng thất bại.'
    return True, 'Mô phỏng thất bại: giao dịch bị từ chối, bạn có thể thử mô phỏng lại hoặc chuyển khoản lại.'


def _get_categories(limit=None):
    top_sql = f"TOP {int(limit)}" if limit is not None else ""
    rows = lay_du_lieu(
        f"""
        SELECT {top_sql}
            dm.DanhMucID,
            dm.TenDanhMuc,
            COUNT(sp.SanPhamID) AS SoSanPham
        FROM DANHMUC dm
        LEFT JOIN SANPHAM sp
            ON sp.DanhMucID = dm.DanhMucID
            AND sp.TrangThai = 1
        WHERE dm.TrangThai = 1
        GROUP BY dm.DanhMucID, dm.TenDanhMuc
        ORDER BY SoSanPham DESC, dm.DanhMucID DESC
        """
    )

    items = []
    for row in rows:
        items.append({
            'DanhMucID': int(row.DanhMucID),
            'TenDanhMuc': row.TenDanhMuc,
            'SoSanPham': int(row.SoSanPham or 0),
        })
    return items


def _get_products_by_category(danhmuc_id, page=1, per_page=12, khachhang_id=0, keyword='', sort_by='newest'):
    danhmuc_id = int(danhmuc_id)
    page = max(1, int(page or 1))
    per_page = max(1, int(per_page or 12))
    keyword = (keyword or '').strip()
    sort_by = (sort_by or 'newest').strip().lower()
    offset = (page - 1) * per_page
    
    # Get category info
    cat_rows = lay_du_lieu(
        "SELECT TOP 1 DanhMucID, TenDanhMuc FROM DANHMUC WHERE DanhMucID = ? AND TrangThai = 1",
        (danhmuc_id,)
    )
    if len(cat_rows) == 0:
        return None, [], 1, 0
    
    category = {
        'DanhMucID': int(cat_rows[0].DanhMucID),
        'TenDanhMuc': cat_rows[0].TenDanhMuc,
    }

    where_sql = " WHERE sp.DanhMucID = ? AND sp.TrangThai = 1"
    where_params = [danhmuc_id]
    if keyword:
        where_sql += " AND (sp.TenSanPham LIKE ? OR dm.TenDanhMuc LIKE ?)"
        like_value = f"%{keyword}%"
        where_params.extend([like_value, like_value])

    if sort_by == 'price_asc':
        order_sql = " ORDER BY GiaSauGiam ASC, sp.SanPhamID DESC "
    elif sort_by == 'price_desc':
        order_sql = " ORDER BY GiaSauGiam DESC, sp.SanPhamID DESC "
    elif sort_by == 'name_asc':
        order_sql = " ORDER BY sp.TenSanPham ASC, sp.SanPhamID DESC "
    else:
        sort_by = 'newest'
        order_sql = " ORDER BY sp.SanPhamID DESC "

    # Count total products in this category (after filter)
    count_rows = lay_du_lieu(
        f"""
        SELECT COUNT(*) AS cnt
        FROM SANPHAM sp
        INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
        {where_sql}
        """,
        tuple(where_params)
    )
    total_items = int(count_rows[0].cnt or 0) if count_rows else 0
    total_pages = max(1, (total_items + per_page - 1) // per_page)
    if page > total_pages:
        page = total_pages
        offset = (page - 1) * per_page
    
    # Get products with pagination
    rows = lay_du_lieu(
        f"""
        SELECT
            sp.SanPhamID,
            sp.TenSanPham,
            sp.Gia,
            dm.TenDanhMuc,
            kmx.LoaiGiam,
            kmx.GiaTriGiam,
            CASE
                WHEN kmx.LoaiGiam IS NULL THEN 0
                WHEN kmx.LoaiGiam = N'PhanTram' THEN CAST(ROUND(kmx.GiaTriGiam, 0) AS INT)
                ELSE CAST(ROUND((kmx.GiaTriGiam * 100.0) / NULLIF(sp.Gia, 0), 0) AS INT)
            END AS PhanTramGiam,
            CASE
                WHEN kmx.LoaiGiam IS NULL THEN sp.Gia
                WHEN kmx.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - kmx.GiaTriGiam) / 100.0
                ELSE CASE WHEN sp.Gia - kmx.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - kmx.GiaTriGiam END
            END AS GiaSauGiam,
            CASE WHEN yt.YeuThichID IS NULL THEN 0 ELSE 1 END AS IsYeuThich,
            ISNULL(img.UrlAnh, '') AS UrlAnh,
            ISNULL(stock.TongTonKho, 0) AS TongTonKho
        FROM SANPHAM sp
        INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
        LEFT JOIN YEUTHICH yt ON yt.SanPhamID = sp.SanPhamID AND yt.KhachHangID = ?
        OUTER APPLY (
            SELECT TOP 1
                km.LoaiGiam,
                km.GiaTriGiam
            FROM SANPHAM_KHUYENMAI spkm
            INNER JOIN KHUYENMAI km ON km.KhuyenMaiID = spkm.KhuyenMaiID
            WHERE spkm.SanPhamID = sp.SanPhamID
                AND km.TrangThai = 1
                AND GETDATE() BETWEEN km.NgayBatDau AND km.NgayKetThuc
            ORDER BY
                CASE
                    WHEN km.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - km.GiaTriGiam) / 100.0
                    WHEN km.LoaiGiam = N'TienMat' THEN CASE WHEN sp.Gia - km.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - km.GiaTriGiam END
                    ELSE sp.Gia
                END ASC,
                km.KhuyenMaiID DESC
        ) kmx
        OUTER APPLY (
            SELECT TOP 1 UrlAnh
            FROM HINHANH_SANPHAM
            WHERE SanPhamID = sp.SanPhamID
            ORDER BY LaAnhChinh DESC, HinhAnhID ASC
        ) img
        OUTER APPLY (
            SELECT SUM(SoLuong) AS TongTonKho
            FROM TONKHO
            WHERE SanPhamID = sp.SanPhamID
        ) stock
        {where_sql}
        {order_sql}
        OFFSET {offset} ROWS FETCH NEXT {int(per_page)} ROWS ONLY
        """,
        tuple([int(khachhang_id or 0)] + where_params)
    )
    
    items = []
    for row in rows:
        gia_goc = float(row.Gia or 0)
        gia_sau_giam = float(row.GiaSauGiam or 0)
        phan_tram = max(0, min(100, int(row.PhanTramGiam or 0)))
        ton_kho = int(row.TongTonKho or 0)
        items.append({
            'SanPhamID': int(row.SanPhamID),
            'TenSanPham': row.TenSanPham,
            'TenDanhMuc': row.TenDanhMuc,
            'Gia': gia_goc,
            'GiaSauGiam': gia_sau_giam,
            'GiaText': _format_vnd(gia_goc),
            'GiaSauGiamText': _format_vnd(gia_sau_giam),
            'PhanTramGiam': phan_tram,
            'TongTonKho': ton_kho,
            'HetHang': ton_kho <= 0,
            'IsYeuThich': int(row.IsYeuThich or 0) == 1,
            'UrlAnh': row.UrlAnh or 'https://images.unsplash.com/photo-1549298916-b41d501d3772?w=900',
        })

    return category, items, total_pages, total_items, {
        'keyword': keyword,
        'sort_by': sort_by,
    }


def _get_all_products(page=1, per_page=12, khachhang_id=0, keyword='', danhmuc_id=0, sort_by='newest'):
    page = max(1, int(page or 1))
    per_page = max(1, int(per_page or 12))

    keyword = (keyword or '').strip()
    sort_by = (sort_by or 'newest').strip().lower()
    try:
        danhmuc_id = int(danhmuc_id or 0)
    except (ValueError, TypeError):
        danhmuc_id = 0

    where_sql = " WHERE sp.TrangThai = 1 "
    where_params = []

    if keyword:
        where_sql += " AND (sp.TenSanPham LIKE ? OR dm.TenDanhMuc LIKE ?)"
        like_value = f"%{keyword}%"
        where_params.extend([like_value, like_value])

    if danhmuc_id > 0:
        where_sql += " AND sp.DanhMucID = ?"
        where_params.append(danhmuc_id)

    count_rows = lay_du_lieu(
        f"""
        SELECT COUNT(*) AS cnt
        FROM SANPHAM sp
        INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
        {where_sql}
        """,
        tuple(where_params)
    )
    total_items = int(count_rows[0].cnt or 0) if count_rows else 0
    total_pages = max(1, (total_items + per_page - 1) // per_page)
    if page > total_pages:
        page = total_pages

    offset = (page - 1) * per_page

    if sort_by == 'price_asc':
        order_sql = " ORDER BY GiaSauGiam ASC, sp.SanPhamID DESC "
    elif sort_by == 'price_desc':
        order_sql = " ORDER BY GiaSauGiam DESC, sp.SanPhamID DESC "
    elif sort_by == 'name_asc':
        order_sql = " ORDER BY sp.TenSanPham ASC, sp.SanPhamID DESC "
    else:
        sort_by = 'newest'
        order_sql = " ORDER BY sp.SanPhamID DESC "

    rows = lay_du_lieu(
        f"""
        SELECT
            sp.SanPhamID,
            sp.TenSanPham,
            sp.Gia,
            dm.TenDanhMuc,
            kmx.LoaiGiam,
            kmx.GiaTriGiam,
            CASE
                WHEN kmx.LoaiGiam IS NULL THEN 0
                WHEN kmx.LoaiGiam = N'PhanTram' THEN CAST(ROUND(kmx.GiaTriGiam, 0) AS INT)
                ELSE CAST(ROUND((kmx.GiaTriGiam * 100.0) / NULLIF(sp.Gia, 0), 0) AS INT)
            END AS PhanTramGiam,
            CASE
                WHEN kmx.LoaiGiam IS NULL THEN sp.Gia
                WHEN kmx.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - kmx.GiaTriGiam) / 100.0
                ELSE CASE WHEN sp.Gia - kmx.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - kmx.GiaTriGiam END
            END AS GiaSauGiam,
            CASE WHEN yt.YeuThichID IS NULL THEN 0 ELSE 1 END AS IsYeuThich,
            ISNULL(img.UrlAnh, '') AS UrlAnh,
            ISNULL(stock.TongTonKho, 0) AS TongTonKho
        FROM SANPHAM sp
        INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
        LEFT JOIN YEUTHICH yt ON yt.SanPhamID = sp.SanPhamID AND yt.KhachHangID = ?
        OUTER APPLY (
            SELECT TOP 1
                km.LoaiGiam,
                km.GiaTriGiam
            FROM SANPHAM_KHUYENMAI spkm
            INNER JOIN KHUYENMAI km ON km.KhuyenMaiID = spkm.KhuyenMaiID
            WHERE spkm.SanPhamID = sp.SanPhamID
                AND km.TrangThai = 1
                AND GETDATE() BETWEEN km.NgayBatDau AND km.NgayKetThuc
            ORDER BY
                CASE
                    WHEN km.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - km.GiaTriGiam) / 100.0
                    WHEN km.LoaiGiam = N'TienMat' THEN CASE WHEN sp.Gia - km.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - km.GiaTriGiam END
                    ELSE sp.Gia
                END ASC,
                km.KhuyenMaiID DESC
        ) kmx
        OUTER APPLY (
            SELECT TOP 1 UrlAnh
            FROM HINHANH_SANPHAM
            WHERE SanPhamID = sp.SanPhamID
            ORDER BY LaAnhChinh DESC, HinhAnhID ASC
        ) img
        OUTER APPLY (
            SELECT SUM(SoLuong) AS TongTonKho
            FROM TONKHO
            WHERE SanPhamID = sp.SanPhamID
        ) stock
        {where_sql}
        {order_sql}
        OFFSET {offset} ROWS FETCH NEXT {per_page} ROWS ONLY
        """,
        tuple([int(khachhang_id or 0)] + where_params)
    )

    items = []
    for row in rows:
        gia_goc = float(row.Gia or 0)
        gia_sau_giam = float(row.GiaSauGiam or 0)
        phan_tram = max(0, min(100, int(row.PhanTramGiam or 0)))
        ton_kho = int(row.TongTonKho or 0)
        items.append({
            'SanPhamID': int(row.SanPhamID),
            'TenSanPham': row.TenSanPham,
            'TenDanhMuc': row.TenDanhMuc,
            'Gia': gia_goc,
            'GiaSauGiam': gia_sau_giam,
            'GiaText': _format_vnd(gia_goc),
            'GiaSauGiamText': _format_vnd(gia_sau_giam),
            'PhanTramGiam': phan_tram,
            'TongTonKho': ton_kho,
            'HetHang': ton_kho <= 0,
            'IsYeuThich': int(row.IsYeuThich or 0) == 1,
            'UrlAnh': row.UrlAnh or 'https://images.unsplash.com/photo-1549298916-b41d501d3772?w=900',
        })

    return {
        'items': items,
        'page': page,
        'total_pages': total_pages,
        'total_items': total_items,
        'filters': {
            'keyword': keyword,
            'danhmuc_id': danhmuc_id,
            'sort_by': sort_by,
        },
    }


def _get_product_detail(sanpham_id, khachhang_id=0):
    sanpham_id = int(sanpham_id)
    rows = lay_du_lieu(
        """
        SELECT TOP 1
            sp.SanPhamID,
            sp.TenSanPham,
            sp.MoTa,
            sp.Gia,
            dm.DanhMucID,
            dm.TenDanhMuc,
            kmx.LoaiGiam,
            kmx.GiaTriGiam,
            CASE
                WHEN kmx.LoaiGiam IS NULL THEN 0
                WHEN kmx.LoaiGiam = N'PhanTram' THEN CAST(ROUND(kmx.GiaTriGiam, 0) AS INT)
                ELSE CAST(ROUND((kmx.GiaTriGiam * 100.0) / NULLIF(sp.Gia, 0), 0) AS INT)
            END AS PhanTramGiam,
            CASE
                WHEN kmx.LoaiGiam IS NULL THEN sp.Gia
                WHEN kmx.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - kmx.GiaTriGiam) / 100.0
                ELSE CASE WHEN sp.Gia - kmx.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - kmx.GiaTriGiam END
            END AS GiaSauGiam,
            CASE WHEN yt.YeuThichID IS NULL THEN 0 ELSE 1 END AS IsYeuThich,
            ISNULL(img.UrlAnh, '') AS UrlAnh,
            ISNULL(stock.TongTonKho, 0) AS TongTonKho
        FROM SANPHAM sp
        INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
        LEFT JOIN YEUTHICH yt ON yt.SanPhamID = sp.SanPhamID AND yt.KhachHangID = ?
        OUTER APPLY (
            SELECT TOP 1
                km.LoaiGiam,
                km.GiaTriGiam
            FROM SANPHAM_KHUYENMAI spkm
            INNER JOIN KHUYENMAI km ON km.KhuyenMaiID = spkm.KhuyenMaiID
            WHERE spkm.SanPhamID = sp.SanPhamID
                AND km.TrangThai = 1
                AND GETDATE() BETWEEN km.NgayBatDau AND km.NgayKetThuc
            ORDER BY
                CASE
                    WHEN km.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - km.GiaTriGiam) / 100.0
                    WHEN km.LoaiGiam = N'TienMat' THEN CASE WHEN sp.Gia - km.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - km.GiaTriGiam END
                    ELSE sp.Gia
                END ASC,
                km.KhuyenMaiID DESC
        ) kmx
        OUTER APPLY (
            SELECT TOP 1 UrlAnh
            FROM HINHANH_SANPHAM
            WHERE SanPhamID = sp.SanPhamID
            ORDER BY LaAnhChinh DESC, HinhAnhID ASC
        ) img
        OUTER APPLY (
            SELECT SUM(SoLuong) AS TongTonKho
            FROM TONKHO
            WHERE SanPhamID = sp.SanPhamID
        ) stock
        WHERE sp.SanPhamID = ? AND sp.TrangThai = 1 AND dm.TrangThai = 1
        """,
        (int(khachhang_id or 0), sanpham_id)
    )

    if len(rows) == 0:
        return None

    row = rows[0]
    gia_goc = float(row.Gia or 0)
    gia_sau_giam = float(row.GiaSauGiam or 0)
    ton_kho = int(row.TongTonKho or 0)

    image_rows = lay_du_lieu(
        """
        SELECT UrlAnh
        FROM HINHANH_SANPHAM
        WHERE SanPhamID = ?
        ORDER BY LaAnhChinh DESC, HinhAnhID ASC
        """,
        (sanpham_id,)
    )
    images = [img.UrlAnh for img in image_rows if (img.UrlAnh or '').strip()]
    if len(images) == 0:
        images = [row.UrlAnh or 'https://images.unsplash.com/photo-1549298916-b41d501d3772?w=900']

    sizes = _get_available_sizes_for_product(sanpham_id)
    default_size = next((size for size in sizes if size['ConHang']), None)

    return {
        'SanPhamID': int(row.SanPhamID),
        'TenSanPham': row.TenSanPham,
        'MoTa': row.MoTa or '',
        'DanhMucID': int(row.DanhMucID),
        'TenDanhMuc': row.TenDanhMuc,
        'Gia': gia_goc,
        'GiaSauGiam': gia_sau_giam,
        'GiaText': _format_vnd(gia_goc),
        'GiaSauGiamText': _format_vnd(gia_sau_giam),
        'PhanTramGiam': max(0, min(100, int(row.PhanTramGiam or 0))),
        'TongTonKho': ton_kho,
        'HetHang': ton_kho <= 0,
        'IsYeuThich': int(row.IsYeuThich or 0) == 1,
        'UrlAnh': row.UrlAnh or 'https://images.unsplash.com/photo-1549298916-b41d501d3772?w=900',
        'Images': images,
        'Sizes': sizes,
        'DefaultSizeID': default_size['SizeID'] if default_size else None,
    }


def _get_related_products(sanpham_id, danhmuc_id, khachhang_id=0, limit=4):
    rows = lay_du_lieu(
        f"""
        SELECT TOP {int(limit)}
            sp.SanPhamID,
            sp.TenSanPham,
            sp.Gia,
            dm.TenDanhMuc,
            kmx.LoaiGiam,
            kmx.GiaTriGiam,
            CASE
                WHEN kmx.LoaiGiam IS NULL THEN 0
                WHEN kmx.LoaiGiam = N'PhanTram' THEN CAST(ROUND(kmx.GiaTriGiam, 0) AS INT)
                ELSE CAST(ROUND((kmx.GiaTriGiam * 100.0) / NULLIF(sp.Gia, 0), 0) AS INT)
            END AS PhanTramGiam,
            CASE
                WHEN kmx.LoaiGiam IS NULL THEN sp.Gia
                WHEN kmx.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - kmx.GiaTriGiam) / 100.0
                ELSE CASE WHEN sp.Gia - kmx.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - kmx.GiaTriGiam END
            END AS GiaSauGiam,
            CASE WHEN yt.YeuThichID IS NULL THEN 0 ELSE 1 END AS IsYeuThich,
            ISNULL(img.UrlAnh, '') AS UrlAnh,
            ISNULL(stock.TongTonKho, 0) AS TongTonKho
        FROM SANPHAM sp
        INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
        LEFT JOIN YEUTHICH yt ON yt.SanPhamID = sp.SanPhamID AND yt.KhachHangID = ?
        OUTER APPLY (
            SELECT TOP 1
                km.LoaiGiam,
                km.GiaTriGiam
            FROM SANPHAM_KHUYENMAI spkm
            INNER JOIN KHUYENMAI km ON km.KhuyenMaiID = spkm.KhuyenMaiID
            WHERE spkm.SanPhamID = sp.SanPhamID
                AND km.TrangThai = 1
                AND GETDATE() BETWEEN km.NgayBatDau AND km.NgayKetThuc
            ORDER BY
                CASE
                    WHEN km.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - km.GiaTriGiam) / 100.0
                    WHEN km.LoaiGiam = N'TienMat' THEN CASE WHEN sp.Gia - km.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - km.GiaTriGiam END
                    ELSE sp.Gia
                END ASC,
                km.KhuyenMaiID DESC
        ) kmx
        OUTER APPLY (
            SELECT TOP 1 UrlAnh
            FROM HINHANH_SANPHAM
            WHERE SanPhamID = sp.SanPhamID
            ORDER BY LaAnhChinh DESC, HinhAnhID ASC
        ) img
        OUTER APPLY (
            SELECT SUM(SoLuong) AS TongTonKho
            FROM TONKHO
            WHERE SanPhamID = sp.SanPhamID
        ) stock
        WHERE sp.TrangThai = 1
            AND dm.TrangThai = 1
            AND sp.SanPhamID <> ?
            AND sp.DanhMucID = ?
        ORDER BY sp.SanPhamID DESC
        """,
        (int(khachhang_id or 0), int(sanpham_id), int(danhmuc_id))
    )

    items = []
    for row in rows:
        gia_goc = float(row.Gia or 0)
        gia_sau_giam = float(row.GiaSauGiam or 0)
        phan_tram = max(0, min(100, int(row.PhanTramGiam or 0)))
        ton_kho = int(row.TongTonKho or 0)
        items.append({
            'SanPhamID': int(row.SanPhamID),
            'TenSanPham': row.TenSanPham,
            'TenDanhMuc': row.TenDanhMuc,
            'Gia': gia_goc,
            'GiaSauGiam': gia_sau_giam,
            'GiaText': _format_vnd(gia_goc),
            'GiaSauGiamText': _format_vnd(gia_sau_giam),
            'PhanTramGiam': phan_tram,
            'TongTonKho': ton_kho,
            'HetHang': ton_kho <= 0,
            'IsYeuThich': int(row.IsYeuThich or 0) == 1,
            'UrlAnh': row.UrlAnh or 'https://images.unsplash.com/photo-1549298916-b41d501d3772?w=900',
        })
    return items


def _get_product_reviews(sanpham_id):
    summary_rows = lay_du_lieu(
        """
        SELECT
            COUNT(*) AS TongDanhGia,
            CAST(AVG(CAST(SoSao AS FLOAT)) AS DECIMAL(3,2)) AS DiemTrungBinh
        FROM DANHGIA
        WHERE SanPhamID = ?
        """,
        (int(sanpham_id),)
    )

    review_rows = lay_du_lieu(
        """
        SELECT
            dg.DanhGiaID,
            dg.KhachHangID,
            dg.SoSao,
            dg.NoiDung,
            dg.NgayDanhGia,
            kh.HoTen
        FROM DANHGIA dg
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dg.KhachHangID
        WHERE dg.SanPhamID = ?
        ORDER BY dg.NgayDanhGia DESC, dg.DanhGiaID DESC
        """,
        (int(sanpham_id),)
    )

    tong_danh_gia = int(summary_rows[0].TongDanhGia or 0) if len(summary_rows) > 0 else 0
    diem_trung_binh = float(summary_rows[0].DiemTrungBinh or 0) if len(summary_rows) > 0 else 0.0

    items = []
    for row in review_rows:
        ho_ten = (row.HoTen or '').strip() or 'Khach hang'
        viet_tat = ''.join([part[0] for part in ho_ten.split()[:2]]).upper() or 'KH'
        items.append({
            'DanhGiaID': int(row.DanhGiaID),
            'KhachHangID': int(row.KhachHangID),
            'SoSao': int(row.SoSao or 5),
            'NoiDung': (row.NoiDung or '').strip(),
            'NgayDanhGia': str(row.NgayDanhGia)[:10] if row.NgayDanhGia else '',
            'HoTen': ho_ten,
            'VietTat': viet_tat,
        })

    return {
        'TongDanhGia': tong_danh_gia,
        'DiemTrungBinh': round(diem_trung_binh, 1),
        'Items': items,
    }


def _upsert_product_review(khachhang_id, sanpham_id, so_sao, noi_dung):
    so_sao = int(so_sao)
    noi_dung = (noi_dung or '').strip()
    if so_sao < 1 or so_sao > 5:
        return False, 'Số sao phải từ 1 đến 5.'
    if not noi_dung:
        return False, 'Vui lòng nhập nội dung đánh giá.'

    purchase_rows = lay_du_lieu(
        """
        SELECT TOP 1
            dh.DonHangID,
            ctdh.SizeID
        FROM DONHANG dh
        INNER JOIN CHITIET_DONHANG ctdh ON ctdh.DonHangID = dh.DonHangID
        WHERE dh.KhachHangID = ?
            AND ctdh.SanPhamID = ?
            AND dh.TrangThai IN (N'Đã giao', N'Hoàn thành')
        ORDER BY dh.NgayDat DESC, dh.DonHangID DESC, ctdh.ChiTietDonHangID DESC
        """,
        (int(khachhang_id), int(sanpham_id))
    )
    if len(purchase_rows) == 0:
        return False, 'Bạn chỉ có thể đánh giá sản phẩm sau khi đơn hàng đã giao thành công.'

    don_hang_id = int(purchase_rows[0].DonHangID)
    size_id = int(purchase_rows[0].SizeID)

    existing_review = lay_du_lieu(
        """
        SELECT TOP 1 DanhGiaID
        FROM DANHGIA
        WHERE DonHangID = ? AND SanPhamID = ? AND KhachHangID = ?
        ORDER BY DanhGiaID DESC
        """,
        (don_hang_id, int(sanpham_id), int(khachhang_id))
    )

    if len(existing_review) > 0:
        updated = thuc_thi(
            """
            UPDATE DANHGIA
            SET SoSao = ?, NoiDung = ?, NgayDanhGia = GETDATE()
            WHERE DanhGiaID = ?
            """,
            (so_sao, noi_dung, int(existing_review[0].DanhGiaID))
        )
        if not updated:
            return False, 'Không thể cập nhật đánh giá. Vui lòng thử lại.'
        return True, 'Đã cập nhật đánh giá của bạn.'

    inserted = lay_du_lieu(
        """
        INSERT INTO DANHGIA (DonHangID, SanPhamID, SizeID, KhachHangID, SoSao, NoiDung)
        OUTPUT INSERTED.DanhGiaID
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (don_hang_id, int(sanpham_id), size_id, int(khachhang_id), so_sao, noi_dung)
    )
    if len(inserted) == 0:
        return False, 'Không thể gửi đánh giá. Vui lòng thử lại.'
    return True, 'Gửi đánh giá thành công.'


def _get_flash_products(limit=None, khachhang_id=0):
    top_clause = ''
    if limit is not None:
        top_clause = f"TOP {int(limit)}"

    rows = lay_du_lieu(
        f"""
        SELECT {top_clause}
            sp.SanPhamID,
            sp.TenSanPham,
            sp.Gia,
            dm.TenDanhMuc,
            kmx.LoaiGiam,
            kmx.GiaTriGiam,
            CASE
                WHEN kmx.LoaiGiam = N'PhanTram' THEN CAST(ROUND(kmx.GiaTriGiam, 0) AS INT)
                ELSE CAST(ROUND((kmx.GiaTriGiam * 100.0) / NULLIF(sp.Gia, 0), 0) AS INT)
            END AS PhanTramGiam,
            CASE
                WHEN kmx.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - kmx.GiaTriGiam) / 100.0
                ELSE CASE WHEN sp.Gia - kmx.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - kmx.GiaTriGiam END
            END AS GiaSauGiam,
            CASE WHEN yt.YeuThichID IS NULL THEN 0 ELSE 1 END AS IsYeuThich,
            ISNULL(img.UrlAnh, '') AS UrlAnh,
            ISNULL(stock.TongTonKho, 0) AS TongTonKho
        FROM SANPHAM sp
        INNER JOIN DANHMUC dm ON dm.DanhMucID = sp.DanhMucID
        LEFT JOIN YEUTHICH yt ON yt.SanPhamID = sp.SanPhamID AND yt.KhachHangID = ?
        CROSS APPLY (
            SELECT TOP 1
                km.LoaiGiam,
                km.GiaTriGiam
            FROM SANPHAM_KHUYENMAI spkm
            INNER JOIN KHUYENMAI km ON km.KhuyenMaiID = spkm.KhuyenMaiID
            WHERE spkm.SanPhamID = sp.SanPhamID
                AND km.TrangThai = 1
                AND GETDATE() BETWEEN km.NgayBatDau AND km.NgayKetThuc
            ORDER BY
                CASE
                    WHEN km.LoaiGiam = N'PhanTram' THEN sp.Gia * (100.0 - km.GiaTriGiam) / 100.0
                    WHEN km.LoaiGiam = N'TienMat' THEN CASE WHEN sp.Gia - km.GiaTriGiam < 0 THEN 0 ELSE sp.Gia - km.GiaTriGiam END
                    ELSE sp.Gia
                END ASC,
                km.KhuyenMaiID DESC
        ) kmx
        OUTER APPLY (
            SELECT TOP 1 UrlAnh
            FROM HINHANH_SANPHAM
            WHERE SanPhamID = sp.SanPhamID
            ORDER BY LaAnhChinh DESC, HinhAnhID ASC
        ) img
        OUTER APPLY (
            SELECT SUM(SoLuong) AS TongTonKho
            FROM TONKHO
            WHERE SanPhamID = sp.SanPhamID
        ) stock
        WHERE sp.TrangThai = 1
        ORDER BY PhanTramGiam DESC, sp.SanPhamID DESC
        """,
        (int(khachhang_id or 0),)
    )

    items = []
    for row in rows:
        gia_goc = float(row.Gia or 0)
        gia_sau_giam = float(row.GiaSauGiam or 0)
        phan_tram = max(0, min(100, int(row.PhanTramGiam or 0)))
        ton_kho = int(row.TongTonKho or 0)
        items.append({
            'SanPhamID': int(row.SanPhamID),
            'TenSanPham': row.TenSanPham,
            'TenDanhMuc': row.TenDanhMuc,
            'Gia': gia_goc,
            'GiaSauGiam': gia_sau_giam,
            'GiaText': _format_vnd(gia_goc),
            'GiaSauGiamText': _format_vnd(gia_sau_giam),
            'PhanTramGiam': phan_tram,
            'TongTonKho': ton_kho,
            'HetHang': ton_kho <= 0,
            'IsYeuThich': int(row.IsYeuThich or 0) == 1,
            'UrlAnh': row.UrlAnh or 'https://images.unsplash.com/photo-1549298916-b41d501d3772?w=900',
        })
    return items


def _get_latest_reviews(limit=3):
    rows = lay_du_lieu(
        f"""
        SELECT TOP {int(limit)}
            dg.DanhGiaID,
            dg.SoSao,
            dg.NoiDung,
            dg.NgayDanhGia,
            kh.HoTen,
            sp.TenSanPham
        FROM DANHGIA dg
        INNER JOIN KHACHHANG kh ON kh.KhachHangID = dg.KhachHangID
        INNER JOIN SANPHAM sp ON sp.SanPhamID = dg.SanPhamID
        WHERE dg.NoiDung IS NOT NULL
            AND LTRIM(RTRIM(dg.NoiDung)) <> ''
        ORDER BY dg.NgayDanhGia DESC, dg.DanhGiaID DESC
        """
    )

    items = []
    for row in rows:
        ho_ten = (row.HoTen or '').strip() or 'Khach hang'
        items.append({
            'DanhGiaID': int(row.DanhGiaID),
            'SoSao': int(row.SoSao or 5),
            'NoiDung': row.NoiDung,
            'HoTen': ho_ten,
            'TenSanPham': row.TenSanPham,
            'VietTat': ''.join([part[0] for part in ho_ten.split()[:2]]).upper() or 'KH',
        })
    return items


def _get_latest_news(limit=6):
    rows = lay_du_lieu(
        f"""
        SELECT TOP {int(limit)}
            TinTucID,
            TieuDe,
            TomTat,
            NoiDung,
            HinhAnh,
            NgayDang
        FROM TINTUC
        WHERE TrangThai = 1
        ORDER BY NgayDang DESC, TinTucID DESC
        """
    )

    items = []
    for row in rows:
        tom_tat = (row.TomTat or '').strip()
        if not tom_tat:
            noi_dung = (row.NoiDung or '').strip()
            tom_tat = (noi_dung[:180] + '...') if len(noi_dung) > 180 else noi_dung

        items.append({
            'TinTucID': int(row.TinTucID),
            'TieuDe': row.TieuDe,
            'TomTat': tom_tat,
            'HinhAnh': (row.HinhAnh or '').strip() or 'https://images.unsplash.com/photo-1520607162513-77705c0f0d4a?w=1200',
            'NgayDang': row.NgayDang,
            'NgayDangText': row.NgayDang.strftime('%d/%m/%Y') if row.NgayDang else '',
        })
    return items


def _get_news_detail(tintuc_id):
    rows = lay_du_lieu(
        """
        SELECT TOP 1 TinTucID, TieuDe, TomTat, NoiDung, HinhAnh, NgayDang
        FROM TINTUC
        WHERE TinTucID = ? AND TrangThai = 1
        """,
        (int(tintuc_id),)
    )
    if len(rows) == 0:
        return None

    row = rows[0]
    return {
        'TinTucID': int(row.TinTucID),
        'TieuDe': row.TieuDe,
        'TomTat': (row.TomTat or '').strip(),
        'NoiDung': row.NoiDung,
        'HinhAnh': (row.HinhAnh or '').strip() or 'https://images.unsplash.com/photo-1520607162513-77705c0f0d4a?w=1200',
        'NgayDang': row.NgayDang,
        'NgayDangText': row.NgayDang.strftime('%d/%m/%Y %H:%M') if row.NgayDang else '',
    }


def _get_news_page(page=1, page_size=9):
    page = max(1, int(page or 1))
    page_size = max(1, int(page_size or 9))

    count_rows = lay_du_lieu(
        "SELECT COUNT(*) AS cnt FROM TINTUC WHERE TrangThai = 1"
    )
    total_items = int(count_rows[0].cnt or 0) if count_rows else 0
    total_pages = max(1, (total_items + page_size - 1) // page_size)
    if page > total_pages:
        page = total_pages

    offset = (page - 1) * page_size
    rows = lay_du_lieu(
        """
        SELECT TinTucID, TieuDe, TomTat, NoiDung, HinhAnh, NgayDang
        FROM TINTUC
        WHERE TrangThai = 1
        ORDER BY NgayDang DESC, TinTucID DESC
        OFFSET ? ROWS FETCH NEXT ? ROWS ONLY
        """,
        (offset, page_size)
    )

    items = []
    for row in rows:
        tom_tat = (row.TomTat or '').strip()
        if not tom_tat:
            noi_dung = (row.NoiDung or '').strip()
            tom_tat = (noi_dung[:220] + '...') if len(noi_dung) > 220 else noi_dung

        items.append({
            'TinTucID': int(row.TinTucID),
            'TieuDe': row.TieuDe,
            'TomTat': tom_tat,
            'HinhAnh': (row.HinhAnh or '').strip() or 'https://images.unsplash.com/photo-1520607162513-77705c0f0d4a?w=1200',
            'NgayDangText': row.NgayDang.strftime('%d/%m/%Y') if row.NgayDang else '',
        })

    return {
        'items': items,
        'page': page,
        'total_pages': total_pages,
        'total_items': total_items,
    }


def _pick_category_image(ten_danh_muc):
    normalized = _normalize_chat_text(ten_danh_muc)

    image_rules = [
        (
            ['tay nam', 'derby', 'oxford'],
            'https://images.unsplash.com/photo-1614252369475-531eba835eb1?w=1200',
        ),
        (
            ['luoi nam', 'loafer'],
            'https://images.unsplash.com/photo-1449505278894-297fdb3edbc1?w=1200',
        ),
        (
            ['tang chieu cao', 'cao nam'],
            'https://images.unsplash.com/photo-1549298916-b41d501d3772?w=1200',
        ),
        (
            ['da nu', 'bup be', 'cao got'],
            'https://images.unsplash.com/photo-1515347619252-60a4bf4fff4f?w=1200',
        ),
        (
            ['dep', 'sandal'],
            'https://images.unsplash.com/photo-1491553895911-0055eca6402d?w=1200',
        ),
        (
            ['the thao', 'sneaker', 'sport'],
            'https://images.unsplash.com/photo-1614252369475-531eba835eb1?w=1200',
        ),
    ]

    for keywords, image_url in image_rules:
        if any(keyword in normalized for keyword in keywords):
            return image_url

    return 'https://images.unsplash.com/photo-1614252369475-531eba835eb1?w=1200'


@user_bp.route('/trang-chu')
def home():
    khachhang = _current_customer()
    categories = _get_categories()
    flash_products = _get_flash_products(khachhang_id=int(khachhang.KhachHangID) if khachhang else 0)
    reviews = _get_latest_reviews(3)
    latest_news = _get_latest_news(3)

    category_images = [
        _pick_category_image(item.get('TenDanhMuc', ''))
        for item in categories
    ]

    return render_template(
        'User/User.html',
        categories=categories,
        categories_nav=categories,
        flash_products=flash_products,
        reviews=reviews,
        latest_news=latest_news,
        category_images=category_images,
        khachhang=khachhang,
    )


@user_bp.route('/gioi-thieu')
def gioi_thieu():
    khachhang = _current_customer()
    return render_template(
        'user/gioithieu/index.html',
        khachhang=khachhang,
    )


@user_bp.route('/lien-he', methods=['GET'])
def lien_he():
    khachhang = _current_customer()
    form_data = {
        'ho_ten': getattr(khachhang, 'HoTen', '') if khachhang else '',
        'email': getattr(khachhang, 'Email', '') if khachhang else '',
        'dien_thoai': getattr(khachhang, 'DienThoai', '') if khachhang else '',
        'noi_dung': '',
    }
    return render_template(
        'user/lienhe/index.html',
        khachhang=khachhang,
        error=None,
        success=(request.args.get('sent') == '1'),
        form_data=form_data,
    )


@user_bp.route('/tin-tuc')
def tin_tuc():
    khachhang = _current_customer()
    try:
        page = int(request.args.get('page', 1))
    except ValueError:
        page = 1

    news_page = _get_news_page(page=page, page_size=9)
    return render_template(
        'user/tintuc/index.html',
        khachhang=khachhang,
        news_items=news_page['items'],
        current_page=news_page['page'],
        total_pages=news_page['total_pages'],
        total_items=news_page['total_items'],
    )


@user_bp.route('/tin-tuc/<int:tintuc_id>')
def chi_tiet_tin_tuc(tintuc_id):
    khachhang = _current_customer()
    article = _get_news_detail(tintuc_id)
    if article is None:
        return render_template(
            'user/tintuc/chitiet.html',
            khachhang=khachhang,
            error=True,
            article=None,
            related_news=_get_latest_news(4),
        ), 404

    related_news = [item for item in _get_latest_news(6) if item['TinTucID'] != int(tintuc_id)][:4]
    return render_template(
        'user/tintuc/chitiet.html',
        khachhang=khachhang,
        error=False,
        article=article,
        related_news=related_news,
    )


@user_bp.route('/danh-muc/<int:danhmuc_id>')
def xem_danh_muc(danhmuc_id):
    khachhang = _current_customer()
    
    try:
        page = int(request.args.get('page', 1))
        if page < 1:
            page = 1
    except ValueError:
        page = 1

    keyword = (request.args.get('q') or '').strip()
    sort_by = (request.args.get('sort') or 'newest').strip().lower()

    category, products, total_pages, _, filter_data = _get_products_by_category(
        danhmuc_id,
        page,
        12,
        int(khachhang.KhachHangID) if khachhang else 0,
        keyword=keyword,
        sort_by=sort_by,
    )
    if category is None:
        return render_template(
            'User/danhmuc/index.html',
            khachhang=khachhang,
            category={'TenDanhMuc': 'Không tìm thấy'},
            products=[],
            error=True,
            current_page=page,
            total_pages=1,
            filter_data={'keyword': keyword, 'sort_by': sort_by},
        ), 404
    
    return render_template(
        'User/danhmuc/index.html',
        khachhang=khachhang,
        category=category,
        products=products,
        error=False,
        current_page=page,
        total_pages=total_pages,
        filter_data=filter_data,
    )


@user_bp.route('/san-pham/<int:sanpham_id>')
def xem_san_pham(sanpham_id):
    khachhang = _current_customer()
    product = _get_product_detail(sanpham_id, int(khachhang.KhachHangID) if khachhang else 0)
    if product is None:
        return render_template(
            'User/sanpham/chitiet.html',
            khachhang=khachhang,
            error=True,
            product=None,
            reviews={'TongDanhGia': 0, 'DiemTrungBinh': 0, 'Items': []},
            related_products=[],
        ), 404

    reviews = _get_product_reviews(sanpham_id)
    related_products = _get_related_products(
        sanpham_id,
        int(product.get('DanhMucID') or 0),
        int(khachhang.KhachHangID) if khachhang else 0,
        limit=8,
    )
    return render_template(
        'User/sanpham/chitiet.html',
        khachhang=khachhang,
        error=False,
        product=product,
        reviews=reviews,
        related_products=related_products,
    )


@user_bp.route('/san-pham')
def tat_ca_san_pham():
    khachhang = _current_customer()
    try:
        page = int(request.args.get('page', 1))
    except ValueError:
        page = 1

    keyword = (request.args.get('q') or '').strip()
    sort_by = (request.args.get('sort') or 'newest').strip().lower()
    try:
        danhmuc_id = int(request.args.get('danh_muc', 0) or 0)
    except (ValueError, TypeError):
        danhmuc_id = 0

    categories_filter = lay_du_lieu(
        """
        SELECT
            dm.DanhMucID,
            dm.TenDanhMuc,
            COUNT(sp.SanPhamID) AS SoSanPham
        FROM DANHMUC dm
        INNER JOIN SANPHAM sp
            ON sp.DanhMucID = dm.DanhMucID
            AND sp.TrangThai = 1
        WHERE dm.TrangThai = 1
        GROUP BY dm.DanhMucID, dm.TenDanhMuc
        ORDER BY dm.TenDanhMuc ASC
        """
    )

    result = _get_all_products(
        page=page,
        per_page=12,
        khachhang_id=int(khachhang.KhachHangID) if khachhang else 0,
        keyword=keyword,
        danhmuc_id=danhmuc_id,
        sort_by=sort_by,
    )
    return render_template(
        'user/sanpham/index.html',
        khachhang=khachhang,
        products=result['items'],
        current_page=result['page'],
        total_pages=result['total_pages'],
        total_items=result['total_items'],
        categories_filter=categories_filter,
        filter_data=result['filters'],
    )


@user_bp.route('/san-pham/<int:sanpham_id>/danh-gia', methods=['POST'])
def danh_gia_san_pham(sanpham_id):
    khachhang = _current_customer()
    if not khachhang:
        flash('Vui lòng đăng nhập để đánh giá sản phẩm.', 'auth_error')
        return redirect(url_for('user.login', next=url_for('user.xem_san_pham', sanpham_id=sanpham_id)))

    so_sao_raw = (request.form.get('so_sao') or '0').strip()
    noi_dung = (request.form.get('noi_dung') or '').strip()
    try:
        so_sao = int(so_sao_raw)
    except ValueError:
        so_sao = 0

    success, message = _upsert_product_review(int(khachhang.KhachHangID), int(sanpham_id), so_sao, noi_dung)
    flash(message, 'product_success' if success else 'product_error')
    return redirect(url_for('user.xem_san_pham', sanpham_id=sanpham_id))


@user_bp.route('/dang-nhap', methods=['GET', 'POST'])
def login():
    if _current_customer():
        return redirect(url_for('user.home'))

    next_url = _safe_next_url(request.args.get('next'))
    _, _, google_enabled = _google_oauth_configured()

    if request.method == 'POST':
        email = (request.form.get('email') or '').strip().lower()
        mat_khau = (request.form.get('mat_khau') or '').strip()
        next_url = _safe_next_url(request.form.get('next') or next_url)

        if not email or not mat_khau:
            return render_template(
                'User/login.html',
                error='Vui lòng nhập email và mật khẩu.',
                form_data={'email': email},
                next_url=next_url,
                google_enabled=google_enabled,
                verify_email_url='',
            )

        if not _is_gmail_email(email):
            return render_template(
                'User/login.html',
                error='Vui lòng dùng Gmail hợp lệ để đăng nhập.',
                form_data={'email': email},
                next_url=next_url,
                google_enabled=google_enabled,
                verify_email_url='',
            )

        rows = lay_du_lieu(
            """
            SELECT TOP 1 KhachHangID, TrangThai, EmailDaXacMinh
            FROM KHACHHANG
            WHERE Email = ? AND MatKhau = ?
            """,
            (email, mat_khau)
        )

        if len(rows) == 0:
            return render_template(
                'User/login.html',
                error='Email hoặc mật khẩu không đúng.',
                form_data={'email': email},
                next_url=next_url,
                google_enabled=google_enabled,
                verify_email_url='',
            )

        if int(rows[0].TrangThai or 0) != 1:
            return render_template(
                'User/login.html',
                error='Tài khoản của bạn đang bị khóa.',
                form_data={'email': email},
                next_url=next_url,
                google_enabled=google_enabled,
                verify_email_url='',
            )

        if int(rows[0].EmailDaXacMinh or 0) != 1:
            return render_template(
                'User/login.html',
                error='Email của bạn chưa được xác minh. Vui lòng nhập mã xác minh đã gửi vào hộp thư.',
                form_data={'email': email},
                next_url=next_url,
                google_enabled=google_enabled,
                verify_email_url=url_for('user.verify_email', email=email, next=next_url),
            )

        session['khachhang_id'] = int(rows[0].KhachHangID)
        pending_redirect = _consume_pending_cart_action(int(rows[0].KhachHangID))
        if pending_redirect:
            return redirect(pending_redirect)
        if next_url:
            return redirect(next_url)
        return redirect(url_for('user.home'))

    return render_template(
        'User/login.html',
        error=None,
        form_data={},
        next_url=next_url,
        google_enabled=google_enabled,
        verify_email_url='',
    )


@user_bp.route('/dang-ky', methods=['GET', 'POST'])
def register():
    if _current_customer():
        return redirect(url_for('user.home'))

    next_url = _safe_next_url(request.args.get('next'))
    _, _, google_enabled = _google_oauth_configured()

    if request.method == 'POST':
        ho_ten = (request.form.get('ho_ten') or '').strip()
        mat_khau = (request.form.get('mat_khau') or '').strip()
        xac_nhan = (request.form.get('xac_nhan') or '').strip()
        email = (request.form.get('email') or '').strip().lower()
        dia_chi = (request.form.get('dia_chi') or '').strip()
        dien_thoai = (request.form.get('dien_thoai') or '').strip()
        ngay_sinh = (request.form.get('ngay_sinh') or '').strip()
        next_url = _safe_next_url(request.form.get('next') or next_url)

        form_data = {
            'ho_ten': ho_ten,
            'email': email,
            'dia_chi': dia_chi,
            'dien_thoai': dien_thoai,
            'ngay_sinh': ngay_sinh,
        }

        if not ho_ten or not mat_khau or not xac_nhan or not email or not dien_thoai:
            return render_template(
                'User/register.html',
                error='Vui lòng nhập đầy đủ các trường bắt buộc.',
                form_data=form_data,
                next_url=next_url,
                google_enabled=google_enabled,
            )

        if mat_khau != xac_nhan:
            return render_template(
                'User/register.html',
                error='Mật khẩu xác nhận không khớp.',
                form_data=form_data,
                next_url=next_url,
                google_enabled=google_enabled,
            )

        if len(mat_khau) < 6:
            return render_template(
                'User/register.html',
                error='Mật khẩu phải có ít nhất 6 ký tự.',
                form_data=form_data,
                next_url=next_url,
                google_enabled=google_enabled,
            )

        if not _is_valid_phone(dien_thoai):
            return render_template(
                'User/register.html',
                error='Số điện thoại không đúng định dạng (bắt đầu bằng 0, 10-11 số).',
                form_data=form_data,
                next_url=next_url,
                google_enabled=google_enabled,
            )

        if not _is_gmail_email(email):
            return render_template(
                'User/register.html',
                error='Chỉ chấp nhận Gmail hợp lệ (đuôi @gmail.com).',
                form_data=form_data,
                next_url=next_url,
                google_enabled=google_enabled,
            )

        email_exists = lay_du_lieu(
            "SELECT TOP 1 KhachHangID, HoTen, EmailDaXacMinh FROM KHACHHANG WHERE Email = ?",
            (email,)
        )
        if len(email_exists) > 0:
            if int(email_exists[0].EmailDaXacMinh or 0) == 1:
                return render_template(
                    'User/register.html',
                    error='Email đã tồn tại.',
                    form_data=form_data,
                    next_url=next_url,
                    google_enabled=google_enabled,
                )

            if is_email_delivery_configured():
                resent = _issue_customer_email_verification(email, email_exists[0].HoTen or ho_ten)
                if resent:
                    return _render_verify_email_page(
                        email=email,
                        next_url=next_url,
                        success='Email này đã đăng ký nhưng chưa xác minh. Hệ thống vừa gửi lại mã xác minh mới.',
                    )

            return _render_verify_email_page(
                email=email,
                next_url=next_url,
                error='Tài khoản đã tồn tại nhưng chưa xác minh. Hiện chưa thể gửi mã, vui lòng dùng chức năng gửi lại mã khi hệ thống cấu hình mail xong.',
            )

        tai_khoan_auto = _build_unique_username_from_email(email)
        verification_code = generate_email_verification_code()

        created = lay_du_lieu(
            """
            INSERT INTO KHACHHANG (HoTen, TaiKhoan, MatKhau, Email, DiaChi, DienThoai, NgaySinh, EmailDaXacMinh, MaXacMinhEmail, MaXacMinhHetHan, TrangThai)
            OUTPUT INSERTED.KhachHangID
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, DATEADD(MINUTE, 10, GETDATE()), 1)
            """,
            (
                ho_ten,
                tai_khoan_auto,
                mat_khau,
                email,
                dia_chi if dia_chi else None,
                dien_thoai,
                ngay_sinh if ngay_sinh else None,
                verification_code,
            )
        )

        if len(created) == 0:
            return render_template(
                'User/register.html',
                error='Không thể tạo tài khoản, vui lòng thử lại.',
                form_data=form_data,
                next_url=next_url,
                google_enabled=google_enabled,
            )

        if not is_email_delivery_configured():
            return _render_verify_email_page(
                email=email,
                next_url=next_url,
                error='Tài khoản đã được tạo nhưng hệ thống chưa cấu hình gửi mail xác minh. Vui lòng thử gửi lại mã sau khi cấu hình MAIL_USERNAME/MAIL_PASSWORD.',
            )

        sent = send_registration_verification_email(email, ho_ten, verification_code)
        if not sent:
            return _render_verify_email_page(
                email=email,
                next_url=next_url,
                error='Tài khoản đã được tạo nhưng chưa thể gửi email xác minh. Vui lòng dùng chức năng gửi lại mã.',
            )

        return _render_verify_email_page(
            email=email,
            next_url=next_url,
            success='Tài khoản đã được tạo. Mã xác minh đã được gửi vào email của bạn.',
        )

    return render_template(
        'User/register.html',
        error=None,
        form_data={},
        next_url=next_url,
        google_enabled=google_enabled,
    )


@user_bp.route('/xac-minh-email', methods=['GET', 'POST'])
def verify_email():
    if _current_customer():
        return redirect(url_for('user.home'))

    next_url = _safe_next_url(request.values.get('next'))
    email = (request.values.get('email') or '').strip().lower()

    if request.method == 'POST':
        code = (request.form.get('code') or '').strip()

        if not email or not code:
            return _render_verify_email_page(
                email=email,
                next_url=next_url,
                error='Vui lòng nhập email và mã xác minh.',
            )

        rows = lay_du_lieu(
            """
            SELECT TOP 1 KhachHangID, EmailDaXacMinh
            FROM KHACHHANG
            WHERE Email = ?
            """,
            (email,)
        )
        if len(rows) == 0:
            return _render_verify_email_page(
                email=email,
                next_url=next_url,
                error='Không tìm thấy tài khoản cần xác minh.',
            )

        if int(rows[0].EmailDaXacMinh or 0) == 1:
            flash('Email của bạn đã được xác minh. Bạn có thể đăng nhập ngay.', 'auth_success')
            return redirect(url_for('user.login', next=next_url))

        valid_rows = lay_du_lieu(
            """
            SELECT TOP 1 KhachHangID
            FROM KHACHHANG
            WHERE Email = ?
                AND EmailDaXacMinh = 0
                AND MaXacMinhEmail = ?
                AND MaXacMinhHetHan >= GETDATE()
            """,
            (email, code)
        )
        if len(valid_rows) == 0:
            return _render_verify_email_page(
                email=email,
                next_url=next_url,
                error='Mã xác minh không đúng hoặc đã hết hạn.',
            )

        updated = thuc_thi(
            """
            UPDATE KHACHHANG
            SET EmailDaXacMinh = 1,
                MaXacMinhEmail = NULL,
                MaXacMinhHetHan = NULL
            WHERE Email = ?
            """,
            (email,)
        )
        if not updated:
            return _render_verify_email_page(
                email=email,
                next_url=next_url,
                error='Không thể xác minh email lúc này. Vui lòng thử lại.',
            )

        flash('Xác minh email thành công. Bạn có thể đăng nhập ngay.', 'auth_success')
        return redirect(url_for('user.login', next=next_url))

    return _render_verify_email_page(email=email, next_url=next_url, error=None, success=None)


@user_bp.route('/gui-lai-ma-xac-minh', methods=['POST'])
def resend_verification_email():
    if _current_customer():
        return redirect(url_for('user.home'))

    next_url = _safe_next_url(request.form.get('next'))
    email = (request.form.get('email') or '').strip().lower()

    if not email:
        return _render_verify_email_page(next_url=next_url, error='Vui lòng nhập email cần gửi lại mã.')

    if not is_email_delivery_configured():
        return _render_verify_email_page(
            email=email,
            next_url=next_url,
            error='Chưa cấu hình gửi email xác minh trên hệ thống.',
        )

    rows = lay_du_lieu(
        """
        SELECT TOP 1 KhachHangID, HoTen, EmailDaXacMinh
        FROM KHACHHANG
        WHERE Email = ?
        """,
        (email,)
    )
    if len(rows) == 0:
        return _render_verify_email_page(
            email=email,
            next_url=next_url,
            error='Không tìm thấy tài khoản cần gửi lại mã.',
        )

    if int(rows[0].EmailDaXacMinh or 0) == 1:
        flash('Email này đã được xác minh. Bạn có thể đăng nhập ngay.', 'auth_success')
        return redirect(url_for('user.login', next=next_url))

    sent = _issue_customer_email_verification(email, rows[0].HoTen)
    if not sent:
        return _render_verify_email_page(
            email=email,
            next_url=next_url,
            error='Không thể gửi lại mã xác minh. Vui lòng thử lại sau.',
        )

    return _render_verify_email_page(
        email=email,
        next_url=next_url,
        success='Mã xác minh mới đã được gửi vào email của bạn.',
    )


@user_bp.route('/dang-nhap/google')
def google_login():
    if _current_customer():
        return redirect(url_for('user.home'))

    client_id, _, configured = _google_oauth_configured()
    if not configured:
        return render_template(
            'User/login.html',
            error='Chưa cấu hình đăng nhập Google. Thiếu GOOGLE_CLIENT_ID hoặc GOOGLE_CLIENT_SECRET.',
            form_data={},
            next_url=_safe_next_url(request.args.get('next')),
            google_enabled=False,
        )

    next_url = _safe_next_url(request.args.get('next'))
    state = secrets.token_urlsafe(24)
    session['google_oauth_state'] = state
    session['google_oauth_next'] = next_url

    params = {
        'client_id': client_id,
        'redirect_uri': _google_callback_url(),
        'response_type': 'code',
        'scope': 'openid email profile',
        'state': state,
        'prompt': 'select_account',
    }
    return redirect(f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}")


@user_bp.route('/dang-ky/google')
def google_register():
    return redirect(url_for('user.google_login'))


@user_bp.route('/dang-ky/google/callback')
def google_register_callback():
    return redirect(url_for('user.google_callback', **request.args))


@user_bp.route('/dang-nhap/google/callback')
def google_callback():
    client_id, client_secret, configured = _google_oauth_configured()
    if not configured:
        return render_template(
            'User/login.html',
            error='Chưa cấu hình đăng nhập Google. Thiếu GOOGLE_CLIENT_ID hoặc GOOGLE_CLIENT_SECRET.',
            form_data={},
            next_url='',
            google_enabled=False,
        )

    if request.args.get('error'):
        return render_template(
            'User/login.html',
            error='Bạn đã hủy đăng nhập Google hoặc quyền truy cập bị từ chối.',
            form_data={},
            next_url='',
            google_enabled=True,
        )

    state = (request.args.get('state') or '').strip()
    expected_state = session.pop('google_oauth_state', '')
    next_url = _safe_next_url(session.pop('google_oauth_next', ''))
    if not expected_state or state != expected_state:
        return render_template(
            'User/login.html',
            error='Phiên đăng nhập Google không hợp lệ. Vui lòng thử lại.',
            form_data={},
            next_url=next_url,
            google_enabled=True,
        )

    code = (request.args.get('code') or '').strip()
    if not code:
        return render_template(
            'User/login.html',
            error='Không nhận được mã xác thực từ Google.',
            form_data={},
            next_url=next_url,
            google_enabled=True,
        )

    try:
        profile = _exchange_google_profile(code, _google_callback_url())
    except (urllib.error.URLError, ValueError, json.JSONDecodeError):
        return render_template(
            'User/login.html',
            error='Không thể xác thực tài khoản Google. Vui lòng thử lại.',
            form_data={},
            next_url=next_url,
            google_enabled=True,
        )

    email = (profile.get('email') or '').strip().lower()
    email_verified = bool(profile.get('email_verified'))
    ho_ten = (profile.get('name') or '').strip()

    if not email_verified:
        return render_template(
            'User/login.html',
            error='Google chưa xác minh email của bạn. Vui lòng dùng email đã xác minh.',
            form_data={},
            next_url=next_url,
            google_enabled=True,
        )

    if not _is_gmail_email(email):
        return render_template(
            'User/login.html',
            error='Hệ thống chỉ hỗ trợ đăng nhập bằng Gmail (@gmail.com).',
            form_data={},
            next_url=next_url,
            google_enabled=True,
        )

    rows = lay_du_lieu(
        """
        SELECT TOP 1 KhachHangID, TrangThai
        FROM KHACHHANG
        WHERE Email = ?
        """,
        (email,)
    )

    if len(rows) == 0:
        tai_khoan_auto = _build_unique_username_from_email(email)
        created = lay_du_lieu(
            """
            INSERT INTO KHACHHANG (Email, TaiKhoan, MatKhau, HoTen, EmailDaXacMinh, MaXacMinhEmail, MaXacMinhHetHan, TrangThai)
            OUTPUT INSERTED.KhachHangID
            VALUES (?, ?, NULL, ?, 1, NULL, NULL, 1)
            """,
            (email, tai_khoan_auto, ho_ten if ho_ten else None)
        )
        if len(created) == 0:
            return render_template(
                'User/login.html',
                error='Không thể tạo tài khoản từ Gmail. Vui lòng thử lại.',
                form_data={},
                next_url=next_url,
                google_enabled=True,
            )
        kh_id = int(created[0][0])
    else:
        kh_id = int(rows[0].KhachHangID)
        if int(rows[0].TrangThai or 0) != 1:
            return render_template(
                'User/login.html',
                error='Tài khoản của bạn đang bị khóa.',
                form_data={},
                next_url=next_url,
                google_enabled=True,
            )
        thuc_thi(
            """
            UPDATE KHACHHANG
            SET EmailDaXacMinh = 1,
                MaXacMinhEmail = NULL,
                MaXacMinhHetHan = NULL
            WHERE KhachHangID = ?
            """,
            (kh_id,)
        )

    session['khachhang_id'] = kh_id

    pending_redirect = _consume_pending_cart_action(kh_id)
    if pending_redirect:
        return redirect(pending_redirect)

    if next_url:
        return redirect(next_url)
    return redirect(url_for('user.home'))


@user_bp.route('/dang-xuat')
def logout():
    session.pop('khachhang_id', None)
    return redirect(url_for('user.home'))


@user_bp.route('/mua-ngay/<int:sanpham_id>', methods=['GET', 'POST'])
def mua_ngay(sanpham_id):
    khachhang = _current_customer()
    if not khachhang:
        size_id_raw = (request.form.get('size_id') if request.method == 'POST' else request.args.get('size_id'))
        so_luong_raw = (request.form.get('so_luong') if request.method == 'POST' else request.args.get('so_luong'))
        _set_pending_cart_action('buy_now', sanpham_id, size_id_raw, so_luong_raw)
        return redirect(url_for('user.login', next=url_for('user.xem_san_pham', sanpham_id=sanpham_id)))

    size_id_raw = (request.form.get('size_id') if request.method == 'POST' else request.args.get('size_id'))
    size_id = None
    if size_id_raw is not None and str(size_id_raw).strip() != '':
        try:
            size_id = int(str(size_id_raw).strip())
        except ValueError:
            flash('Size không hợp lệ.', 'product_error')
            return redirect(url_for('user.xem_san_pham', sanpham_id=sanpham_id))

    try:
        so_luong = max(1, int((request.form.get('so_luong') if request.method == 'POST' else request.args.get('so_luong')) or 1))
    except (ValueError, TypeError):
        so_luong = 1

    ok, message = _add_product_to_cart(int(khachhang.KhachHangID), sanpham_id, so_luong, size_id=size_id)
    flash(message, 'cart_success' if ok else 'cart_error')
    if not ok:
        return redirect(url_for('user.xem_san_pham', sanpham_id=sanpham_id))
    return redirect(url_for('user.thanh_toan'))


@user_bp.route('/gio-hang')
@user_bp.route('/gio-hang/')
@user_bp.route('/giohang')
@user_bp.route('/giohang/')
def gio_hang():
    khachhang = _current_customer()
    if not khachhang:
        return redirect(url_for('user.login', next=url_for('user.gio_hang')))

    keyword = (request.args.get('q') or '').strip()
    favorite_only = (request.args.get('yeu_thich') or '0') == '1'

    cart = _get_cart_items(int(khachhang.KhachHangID), keyword, favorite_only)
    return render_template(
        'User/giohang/index.html',
        khachhang=khachhang,
        cart=cart,
        keyword=keyword,
        favorite_only=favorite_only,
        has_filter=bool(keyword or favorite_only),
    )


@user_bp.route('/yeu-thich/toggle/<int:sanpham_id>', methods=['POST'])
def toggle_yeu_thich(sanpham_id):
    khachhang = _current_customer()
    if not khachhang:
        flash('Vui lòng đăng nhập để cập nhật danh sách yêu thích.', 'auth_error')
        return redirect(url_for('user.login', next=request.referrer or url_for('user.home')))

    ok, _, message = _toggle_favorite(int(khachhang.KhachHangID), int(sanpham_id))
    flash(message, 'favorite_success' if ok else 'favorite_error')
    return redirect(request.referrer or url_for('user.home'))


@user_bp.route('/gio-hang/them/<int:sanpham_id>', methods=['GET', 'POST'])
@user_bp.route('/gio-hang/them/<int:sanpham_id>/', methods=['GET', 'POST'])
@user_bp.route('/giohang/them/<int:sanpham_id>', methods=['GET', 'POST'])
@user_bp.route('/giohang/them/<int:sanpham_id>/', methods=['GET', 'POST'])
def them_vao_gio_hang(sanpham_id):
    khachhang = _current_customer()
    if not khachhang:
        size_id_raw = (request.form.get('size_id') if request.method == 'POST' else request.args.get('size_id'))
        so_luong_raw = (request.form.get('so_luong') if request.method == 'POST' else request.args.get('so_luong'))
        _set_pending_cart_action('add_to_cart', sanpham_id, size_id_raw, so_luong_raw)
        return redirect(url_for('user.login', next=url_for('user.xem_san_pham', sanpham_id=sanpham_id)))

    size_id_raw = (request.form.get('size_id') if request.method == 'POST' else request.args.get('size_id'))
    size_id = None
    if size_id_raw is not None and str(size_id_raw).strip() != '':
        try:
            size_id = int(str(size_id_raw).strip())
        except ValueError:
            flash('Size không hợp lệ.', 'cart_error')
            return redirect(request.referrer or url_for('user.xem_san_pham', sanpham_id=sanpham_id))

    try:
        so_luong = max(1, int((request.form.get('so_luong') if request.method == 'POST' else request.args.get('so_luong')) or 1))
    except (ValueError, TypeError):
        so_luong = 1

    ok, message = _add_product_to_cart(int(khachhang.KhachHangID), sanpham_id, so_luong, size_id=size_id)
    flash(message, 'cart_success' if ok else 'cart_error')
    return redirect(request.referrer or url_for('user.gio_hang'))


@user_bp.route('/gio-hang/cap-nhat/<int:chi_tiet_id>', methods=['POST'])
@user_bp.route('/gio-hang/cap-nhat/<int:chi_tiet_id>/', methods=['POST'])
@user_bp.route('/giohang/cap-nhat/<int:chi_tiet_id>', methods=['POST'])
@user_bp.route('/giohang/cap-nhat/<int:chi_tiet_id>/', methods=['POST'])
def cap_nhat_gio_hang(chi_tiet_id):
    khachhang = _current_customer()
    if not khachhang:
        return redirect(url_for('user.login', next=url_for('user.gio_hang')))

    try:
        so_luong = int(request.form.get('so_luong', '1'))
    except (ValueError, TypeError):
        so_luong = 1

    try:
        new_size_id = int(request.form.get('size_id') or 0) or None
    except (ValueError, TypeError):
        new_size_id = None

    cart_item = lay_du_lieu(
        """
        SELECT TOP 1 gct.ChiTietID, gct.GioHangID, gct.SanPhamID, gct.SizeID,
               ISNULL(tk.SoLuong, 0) AS TonKhoCon
        FROM GIOHANG gh
        INNER JOIN GIOHANG_CHITIET gct ON gct.GioHangID = gh.GioHangID
        LEFT JOIN TONKHO tk ON tk.SanPhamID = gct.SanPhamID AND tk.SizeID = gct.SizeID
        WHERE gh.KhachHangID = ? AND gct.ChiTietID = ?
        """,
        (int(khachhang.KhachHangID), int(chi_tiet_id))
    )
    if len(cart_item) == 0:
        flash('Không tìm thấy sản phẩm trong giỏ hàng.', 'cart_error')
        return redirect(request.referrer or url_for('user.gio_hang'))

    item = cart_item[0]
    cart_id = int(item.GioHangID)
    sanpham_id = int(item.SanPhamID)
    current_size_id = int(item.SizeID)
    target_size_id = new_size_id if new_size_id else current_size_id
    size_changed = target_size_id != current_size_id

    if so_luong <= 0:
        thuc_thi("DELETE FROM GIOHANG_CHITIET WHERE ChiTietID = ?", (int(chi_tiet_id),))
        flash('Đã xóa sản phẩm khỏi giỏ hàng.', 'cart_success')
        return redirect(request.referrer or url_for('user.gio_hang'))

    # Validate stock for the target size
    stock_rows = lay_du_lieu(
        "SELECT ISNULL(SoLuong, 0) AS SoLuong FROM TONKHO WHERE SanPhamID = ? AND SizeID = ?",
        (sanpham_id, target_size_id)
    )
    stock_available = int(stock_rows[0].SoLuong) if stock_rows else 0
    if so_luong > stock_available:
        flash('Số lượng vượt quá tồn kho hiện tại.', 'cart_error')
        return redirect(request.referrer or url_for('user.gio_hang'))

    if not size_changed:
        thuc_thi("UPDATE GIOHANG_CHITIET SET SoLuong = ? WHERE ChiTietID = ?", (so_luong, int(chi_tiet_id)))
        flash('Đã cập nhật giỏ hàng.', 'cart_success')
    else:
        # Check if a row with the new size already exists in the cart
        existing = lay_du_lieu(
            "SELECT TOP 1 ChiTietID, SoLuong FROM GIOHANG_CHITIET WHERE GioHangID = ? AND SanPhamID = ? AND SizeID = ?",
            (cart_id, sanpham_id, target_size_id)
        )
        if existing:
            # Merge: add quantity to existing row, delete this row
            requested_qty = int(existing[0].SoLuong or 0) + so_luong
            merged_qty = min(requested_qty, stock_available)
            thuc_thi("UPDATE GIOHANG_CHITIET SET SoLuong = ? WHERE ChiTietID = ?",
                     (merged_qty, int(existing[0].ChiTietID)))
            thuc_thi("DELETE FROM GIOHANG_CHITIET WHERE ChiTietID = ?", (int(chi_tiet_id),))
            if merged_qty < requested_qty:
                flash('Đã gộp sản phẩm cùng size trong giỏ hàng và tự điều chỉnh số lượng theo tồn kho hiện tại.', 'cart_success')
            else:
                flash('Đã gộp sản phẩm cùng size trong giỏ hàng.', 'cart_success')
        else:
            thuc_thi("UPDATE GIOHANG_CHITIET SET SizeID = ?, SoLuong = ? WHERE ChiTietID = ?",
                     (target_size_id, so_luong, int(chi_tiet_id)))
            flash('Đã cập nhật giỏ hàng.', 'cart_success')
    return redirect(request.referrer or url_for('user.gio_hang'))


@user_bp.route('/gio-hang/xoa/<int:chi_tiet_id>', methods=['POST'])
@user_bp.route('/gio-hang/xoa/<int:chi_tiet_id>/', methods=['POST'])
@user_bp.route('/giohang/xoa/<int:chi_tiet_id>', methods=['POST'])
@user_bp.route('/giohang/xoa/<int:chi_tiet_id>/', methods=['POST'])
def xoa_khoi_gio_hang(chi_tiet_id):
    khachhang = _current_customer()
    if not khachhang:
        return redirect(url_for('user.login', next=url_for('user.gio_hang')))

    thuc_thi(
        """
        DELETE gct
        FROM GIOHANG gh
        INNER JOIN GIOHANG_CHITIET gct ON gct.GioHangID = gh.GioHangID
        WHERE gh.KhachHangID = ? AND gct.ChiTietID = ?
        """,
        (int(khachhang.KhachHangID), int(chi_tiet_id))
    )
    flash('Đã xóa sản phẩm khỏi giỏ hàng.', 'cart_success')
    return redirect(request.referrer or url_for('user.gio_hang'))


@user_bp.route('/gio-hang/xoa-tat-ca', methods=['POST'])
@user_bp.route('/gio-hang/xoa-tat-ca/', methods=['POST'])
@user_bp.route('/giohang/xoa-tat-ca', methods=['POST'])
@user_bp.route('/giohang/xoa-tat-ca/', methods=['POST'])
def xoa_tat_ca_khoi_gio_hang():
    khachhang = _current_customer()
    if not khachhang:
        return redirect(url_for('user.login', next=url_for('user.gio_hang')))

    thuc_thi(
        """
        DELETE gct
        FROM GIOHANG gh
        INNER JOIN GIOHANG_CHITIET gct ON gct.GioHangID = gh.GioHangID
        WHERE gh.KhachHangID = ?
        """,
        (int(khachhang.KhachHangID),)
    )
    flash('Đã xóa tất cả sản phẩm khỏi giỏ hàng.', 'cart_success')
    return redirect(url_for('user.gio_hang'))


@user_bp.route('/thanh-toan', methods=['GET', 'POST'])
def thanh_toan():
    khachhang = _current_customer()
    if not khachhang:
        return redirect(url_for('user.login', next=url_for('user.thanh_toan')))

    selected_ids_raw = (request.values.get('selected_ids') or '').strip()
    selected_item_ids = _parse_selected_item_ids(selected_ids_raw)

    full_cart = _get_cart_items(int(khachhang.KhachHangID))
    if len(full_cart['items']) == 0:
        flash('Giỏ hàng đang trống.', 'cart_error')
        return redirect(url_for('user.gio_hang'))

    cart = _filter_cart_items_by_selected(full_cart, selected_item_ids)
    if len(cart['items']) == 0:
        flash('Vui lòng chọn ít nhất 1 sản phẩm để thanh toán.', 'cart_error')
        return redirect(url_for('user.gio_hang'))

    if request.method == 'POST':
        ho_ten = (request.form.get('ho_ten') or '').strip()
        so_dien_thoai = (request.form.get('so_dien_thoai') or '').strip()
        dia_chi_giao = (request.form.get('dia_chi_giao') or '').strip()
        phuong_thuc = (request.form.get('phuong_thuc') or '').strip() or 'COD'

        form_data = {
            'ho_ten': ho_ten,
            'so_dien_thoai': so_dien_thoai,
            'dia_chi_giao': dia_chi_giao,
            'phuong_thuc': phuong_thuc,
        }

        if not ho_ten or not so_dien_thoai or not dia_chi_giao:
            return render_template('User/thanhtoan/index.html', khachhang=khachhang, cart=cart, form_data=form_data, error='Vui lòng nhập đầy đủ thông tin nhận hàng.', selected_ids_raw=selected_ids_raw)

        if not _is_valid_phone(so_dien_thoai):
            return render_template('User/thanhtoan/index.html', khachhang=khachhang, cart=cart, form_data=form_data, error='Số điện thoại nhận hàng không hợp lệ.', selected_ids_raw=selected_ids_raw)

        ok, message, don_hang_id = _place_order_from_cart(int(khachhang.KhachHangID), ho_ten, so_dien_thoai, dia_chi_giao, phuong_thuc, selected_item_ids)
        if not ok:
            return render_template('User/thanhtoan/index.html', khachhang=khachhang, cart=cart, form_data=form_data, error=message, selected_ids_raw=selected_ids_raw)

        flash(message, 'order_success')
        return redirect(url_for('user.chi_tiet_don_hang', don_hang_id=don_hang_id))

    form_data = {
        'ho_ten': khachhang.HoTen if getattr(khachhang, 'HoTen', None) else '',
        'so_dien_thoai': khachhang.DienThoai if getattr(khachhang, 'DienThoai', None) else '',
        'dia_chi_giao': khachhang.DiaChi if getattr(khachhang, 'DiaChi', None) else '',
        'phuong_thuc': 'COD',
    }
    return render_template('User/thanhtoan/index.html', khachhang=khachhang, cart=cart, form_data=form_data, error=None, selected_ids_raw=selected_ids_raw)


@user_bp.route('/don-hang')
def don_hang_cua_toi():
    khachhang = _current_customer()
    if not khachhang:
        return redirect(url_for('user.login', next=url_for('user.don_hang_cua_toi')))

    orders = _get_orders(int(khachhang.KhachHangID))
    return render_template('User/donhang/index.html', khachhang=khachhang, orders=orders)


@user_bp.route('/don-hang/<int:don_hang_id>')
def chi_tiet_don_hang(don_hang_id):
    khachhang = _current_customer()
    if not khachhang:
        return redirect(url_for('user.login', next=url_for('user.chi_tiet_don_hang', don_hang_id=don_hang_id)))

    order = _get_order_detail(int(khachhang.KhachHangID), don_hang_id)
    if not order:
        flash('Không tìm thấy đơn hàng.', 'order_error')
        return redirect(url_for('user.don_hang_cua_toi'))

    return render_template('User/donhang/chitiet.html', khachhang=khachhang, order=order)


@user_bp.route('/don-hang/<int:don_hang_id>/xac-nhan-chuyen-khoan', methods=['POST'])
def xac_nhan_chuyen_khoan(don_hang_id):
    khachhang = _current_customer()
    if not khachhang:
        return redirect(url_for('user.login', next=url_for('user.chi_tiet_don_hang', don_hang_id=don_hang_id)))

    ok, message = _mark_customer_transfer_confirmed(int(khachhang.KhachHangID), int(don_hang_id))
    flash(message, 'order_success' if ok else 'order_error')
    return redirect(url_for('user.chi_tiet_don_hang', don_hang_id=don_hang_id))


@user_bp.route('/don-hang/<int:don_hang_id>/mo-phong-ngan-hang', methods=['POST'])
def mo_phong_ngan_hang(don_hang_id):
    khachhang = _current_customer()
    if not khachhang:
        return redirect(url_for('user.login', next=url_for('user.chi_tiet_don_hang', don_hang_id=don_hang_id)))

    outcome = (request.form.get('ket_qua') or '').strip().lower()
    ok, message = _simulate_mock_bank_transfer(int(khachhang.KhachHangID), int(don_hang_id), outcome)
    flash(message, 'order_success' if ok else 'order_error')
    return redirect(url_for('user.chi_tiet_don_hang', don_hang_id=don_hang_id))


@user_bp.route('/lien-he', methods=['POST'])
def gui_lien_he():
    khachhang = _current_customer()
    ho_ten = (request.form.get('ho_ten') or '').strip()
    email = (request.form.get('email') or '').strip().lower()
    dien_thoai = (request.form.get('dien_thoai') or '').strip()
    noi_dung = (request.form.get('noi_dung') or '').strip()

    if not ho_ten or not email or not noi_dung:
        return render_template(
            'user/lienhe/index.html',
            khachhang=khachhang,
            error='Vui lòng nhập đầy đủ họ tên, email và nội dung liên hệ.',
            success=False,
            form_data={
                'ho_ten': ho_ten,
                'email': email,
                'dien_thoai': dien_thoai,
                'noi_dung': noi_dung,
            }
        )

    if '@' not in email or ' ' in email:
        return render_template(
            'user/lienhe/index.html',
            khachhang=khachhang,
            error='Email liên hệ không hợp lệ.',
            success=False,
            form_data={
                'ho_ten': ho_ten,
                'email': email,
                'dien_thoai': dien_thoai,
                'noi_dung': noi_dung,
            }
        )

    if dien_thoai and not _is_valid_phone(dien_thoai):
        return render_template(
            'user/lienhe/index.html',
            khachhang=khachhang,
            error='Số điện thoại không đúng định dạng (bắt đầu bằng 0, 10-11 số).',
            success=False,
            form_data={
                'ho_ten': ho_ten,
                'email': email,
                'dien_thoai': dien_thoai,
                'noi_dung': noi_dung,
            }
        )

    saved = thuc_thi(
        """
        INSERT INTO LIENHE (HoTen, Email, DienThoai, NoiDung)
        VALUES (?, ?, ?, ?)
        """,
        (ho_ten, email, dien_thoai if dien_thoai else None, noi_dung)
    )

    if not saved:
        return render_template(
            'user/lienhe/index.html',
            khachhang=khachhang,
            error='Không thể gửi liên hệ lúc này, vui lòng thử lại sau.',
            success=False,
            form_data={
                'ho_ten': ho_ten,
                'email': email,
                'dien_thoai': dien_thoai,
                'noi_dung': noi_dung,
            }
        )

    if is_email_delivery_configured():
        send_contact_received_email(email, ho_ten)

    return redirect(url_for('user.lien_he', sent='1'))


@user_bp.route('/chatbot/ask', methods=['POST'])
def chatbot_ask():
    payload = request.get_json(silent=True) or {}
    message = (payload.get('message') or '').strip()
    khachhang = _current_customer()

    if not message:
        return jsonify({
            'answer': 'Bạn hãy nhập câu hỏi cụ thể để mình hỗ trợ ngay nhé.',
            'suggestions': ['Tư vấn sản phẩm', 'Theo dõi đơn hàng', 'Khuyến mãi hiện tại'],
            'source': 'external-empty',
        })

    should_use_external = _chatbot_should_use_external()
    external_answer = None
    external_error = None
    provider = 'none'
    external_attempts = []
    elapsed_ms = 0
    external_attempted = False
    skipped_by_cooldown = False

    if should_use_external:
        cooldown_active, remaining_seconds = _chatbot_external_is_backoff_active()
        if cooldown_active:
            provider = 'groq'
            skipped_by_cooldown = True
            external_error = f'groq_http_429:cooldown_active_{remaining_seconds}s'
            external_attempts = ['skipped_cooldown']
        else:
            external_attempted = True
            started = time.perf_counter()
            external_result = _call_external_chatbot_api(message, khachhang)
            external_answer = external_result.get('answer')
            external_error = external_result.get('error')
            provider = external_result.get('provider') or 'unknown'
            external_attempts = external_result.get('attempts') or []
            elapsed_ms = int((time.perf_counter() - started) * 1000)
    else:
        provider = 'internal'

    if external_answer:
        _chatbot_external_clear_backoff()
        answer = external_answer
        answer_source = 'external'
    else:
        if external_error and not skipped_by_cooldown:
            _chatbot_external_mark_failure(external_error)
        answer = _chatbot_internal_answer(message, khachhang)
        answer_source = 'internal-fallback' if should_use_external else 'internal'

    suggestions = ['Tư vấn sản phẩm theo ngân sách', 'Gợi ý size phù hợp', 'Khuyến mãi hiện tại', 'Theo dõi đơn hàng']

    _log_chatbot_event({
        'source': answer_source,
        'external_attempted': external_attempted,
        'external_provider': provider,
        'external_attempts': external_attempts,
        'external_error': external_error,
        'external_latency_ms': elapsed_ms,
        'message': message[:500],
        'message_len': len(message),
        'answer_len': len(answer or ''),
        'has_login': bool(khachhang),
        'suggestions': suggestions[:4],
    })

    return jsonify({
        'answer': answer,
        'suggestions': suggestions,
        'source': answer_source,
        'error_code': external_error,
        'config_issue': _is_external_config_error(external_error),
    })
