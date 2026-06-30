import os
import secrets
import smtplib
from email.message import EmailMessage


def get_email_settings():
    sender = (os.getenv('MAIL_USERNAME') or os.getenv('SMTP_USERNAME') or '').strip()
    password = (os.getenv('MAIL_PASSWORD') or os.getenv('SMTP_PASSWORD') or '').strip()
    host = (os.getenv('SMTP_HOST') or 'smtp.gmail.com').strip()
    port_raw = (os.getenv('SMTP_PORT') or '587').strip()
    sender_name = (os.getenv('MAIL_SENDER_NAME') or 'WEBGIAYDA').strip()

    try:
        port = int(port_raw)
    except ValueError:
        port = 587

    return {
        'sender': sender,
        'password': password,
        'host': host,
        'port': port,
        'sender_name': sender_name or 'WEBGIAYDA',
        'configured': bool(sender and password and host and port),
    }


def is_email_delivery_configured():
    return get_email_settings()['configured']


def generate_email_verification_code():
    return f"{secrets.randbelow(900000) + 100000}"


def send_email(recipient, subject, text_content, html_content=None):
    settings = get_email_settings()
    if not settings['configured']:
        return False

    message = EmailMessage()
    message['Subject'] = subject
    message['From'] = f"{settings['sender_name']} <{settings['sender']}>"
    message['To'] = recipient
    message.set_content(text_content)

    if html_content:
        message.add_alternative(html_content, subtype='html')

    try:
        with smtplib.SMTP(settings['host'], settings['port'], timeout=20) as smtp:
            smtp.starttls()
            smtp.login(settings['sender'], settings['password'])
            smtp.send_message(message)
        return True
    except Exception as exc:
        print('Khong the gui email:', exc)
        return False


def send_registration_verification_email(recipient, customer_name, verification_code):
    display_name = (customer_name or 'ban').strip() or 'ban'
    subject = 'WEBGIAYDA - Ma xac minh email'
    text_content = (
        f"Xin chao {display_name},\n\n"
        f"Ma xac minh email cua ban la: {verification_code}\n"
        "Ma co hieu luc trong 10 phut.\n\n"
        "Neu ban khong yeu cau dang ky tai khoan, vui long bo qua email nay.\n\n"
        "WEBGIAYDA"
    )
    html_content = f"""
<html>
  <body style=\"font-family: Arial, sans-serif; background:#f8fafc; padding:24px; color:#0f172a;\">
    <div style=\"max-width:560px; margin:0 auto; background:#ffffff; border:1px solid #e2e8f0; border-radius:16px; padding:32px;\">
      <h2 style=\"margin:0 0 12px;\">Xac minh email tai khoan</h2>
      <p style=\"margin:0 0 16px; line-height:1.6;\">Xin chao {display_name}, vui long dung ma duoi day de xac minh email dang ky tai WEBGIAYDA.</p>
      <div style=\"font-size:32px; font-weight:700; letter-spacing:8px; color:#2563eb; margin:24px 0; text-align:center;\">{verification_code}</div>
      <p style=\"margin:0; line-height:1.6;\">Ma co hieu luc trong 10 phut.</p>
    </div>
  </body>
</html>
"""
    return send_email(recipient, subject, text_content, html_content)


def send_order_delivered_email(recipient, customer_name, order_id):
    display_name = (customer_name or 'ban').strip() or 'ban'
    subject = f'WEBGIAYDA - Don hang #{int(order_id)} da giao toi, vui long nhan hang'
    text_content = (
        f"Xin chao {display_name},\n\n"
        f"Don hang #{int(order_id)} cua ban da giao toi dia chi nhan hang.\n"
        "Vui long kiem tra va nhan hang giup shop.\n"
        "Cam on ban da mua sam tai WEBGIAYDA.\n\n"
        "Ban co the dang nhap de xem chi tiet don hang va danh gia san pham.\n\n"
        "WEBGIAYDA"
    )
    html_content = f"""
<html>
  <body style=\"font-family: Arial, sans-serif; background:#f8fafc; padding:24px; color:#0f172a;\">
    <div style=\"max-width:560px; margin:0 auto; background:#ffffff; border:1px solid #e2e8f0; border-radius:16px; padding:32px;\">
            <h2 style="margin:0 0 12px;">Don hang da giao toi</h2>
            <p style="margin:0 0 16px; line-height:1.6;">Xin chao {display_name}, don hang <strong>#{int(order_id)}</strong> cua ban da giao toi dia chi nhan hang.</p>
            <p style="margin:0 0 16px; line-height:1.6;">Vui long kiem tra va nhan hang giup shop.</p>
      <p style=\"margin:0 0 16px; line-height:1.6;\">Cam on ban da mua sam tai WEBGIAYDA. Ban co the dang nhap de xem chi tiet don hang va danh gia san pham.</p>
      <div style=\"margin-top:24px; padding:16px; background:#eff6ff; border-radius:12px; color:#1d4ed8;\">Trang thai: Da giao</div>
    </div>
  </body>
</html>
"""
    return send_email(recipient, subject, text_content, html_content)


def send_order_cancelled_email(recipient, customer_name, order_id, reason=None):
        display_name = (customer_name or 'ban').strip() or 'ban'
        subject = f'WEBGIAYDA - Don hang #{int(order_id)} da bi huy'
        reason_text = f'\nLy do: {reason}' if reason else ''
        reason_html = f'<p style="margin:0 0 16px; line-height:1.6;">Ly do: <strong>{reason}</strong></p>' if reason else ''
        text_content = (
                f"Xin chao {display_name},\n\n"
                f"Don hang #{int(order_id)} cua ban da duoc cap nhat trang thai: Da huy.{reason_text}\n"
                "So luong san pham da duoc hoan lai vao kho.\n"
                "Neu ban can ho tro, vui long lien he WEBGIAYDA.\n\n"
                "Cam on ban da quan tam den WEBGIAYDA.\n\n"
                "WEBGIAYDA"
        )
        html_content = f"""
<html>
    <body style=\"font-family: Arial, sans-serif; background:#f8fafc; padding:24px; color:#0f172a;\">
        <div style=\"max-width:560px; margin:0 auto; background:#ffffff; border:1px solid #e2e8f0; border-radius:16px; padding:32px;\">
            <h2 style=\"margin:0 0 12px;\">Don hang da bi huy</h2>
            <p style=\"margin:0 0 16px; line-height:1.6;\">Xin chao {display_name}, don hang <strong>#{int(order_id)}</strong> cua ban da bi huy.</p>
            {reason_html}
            <p style=\"margin:0 0 16px; line-height:1.6;\">Neu ban can duoc ho tro them, vui long lien he WEBGIAYDA.</p>
            <div style=\"margin-top:24px; padding:16px; background:#fef2f2; border-radius:12px; color:#b91c1c;\">Trang thai: Da huy</div>
        </div>
    </body>
</html>
"""
        return send_email(recipient, subject, text_content, html_content)


def send_contact_received_email(recipient, customer_name):
        display_name = (customer_name or 'ban').strip() or 'ban'
        subject = 'WEBGIAYDA - Da nhan lien he cua ban'
        text_content = (
                f"Xin chao {display_name},\n\n"
                "WEBGIAYDA da nhan duoc thong tin lien he cua ban.\n"
                "Chung toi se phan hoi trong thoi gian som nhat.\n\n"
                "Cam on ban da tin tuong WEBGIAYDA.\n\n"
                "WEBGIAYDA"
        )
        html_content = f"""
<html>
    <body style=\"font-family: Arial, sans-serif; background:#f8fafc; padding:24px; color:#0f172a;\">
        <div style=\"max-width:560px; margin:0 auto; background:#ffffff; border:1px solid #e2e8f0; border-radius:16px; padding:32px;\">
            <h2 style=\"margin:0 0 12px;\">Da nhan lien he cua ban</h2>
            <p style=\"margin:0 0 16px; line-height:1.6;\">Xin chao {display_name}, WEBGIAYDA da nhan duoc yeu cau lien he cua ban.</p>
            <p style=\"margin:0 0 16px; line-height:1.6;\">Chung toi se phan hoi trong thoi gian som nhat.</p>
            <div style=\"margin-top:24px; padding:16px; background:#eff6ff; border-radius:12px; color:#1d4ed8;\">Trang thai: Da tiep nhan</div>
        </div>
    </body>
</html>
"""
        return send_email(recipient, subject, text_content, html_content)


def send_contact_reply_email(recipient, customer_name, reply_content):
        display_name = (customer_name or 'ban').strip() or 'ban'
        body = (reply_content or '').strip()
        if not body:
                return False

        subject = 'WEBGIAYDA - Phan hoi lien he cua ban'
        text_content = (
                f"Xin chao {display_name},\n\n"
                "WEBGIAYDA gui phan hoi cho lien he cua ban:\n\n"
                f"{body}\n\n"
                "Neu can ho tro them, ban vui long tiep tuc lien he WEBGIAYDA.\n\n"
                "WEBGIAYDA"
        )
        html_content = f"""
<html>
    <body style=\"font-family: Arial, sans-serif; background:#f8fafc; padding:24px; color:#0f172a;\">
        <div style=\"max-width:560px; margin:0 auto; background:#ffffff; border:1px solid #e2e8f0; border-radius:16px; padding:32px;\">
            <h2 style=\"margin:0 0 12px;\">Phan hoi tu WEBGIAYDA</h2>
            <p style=\"margin:0 0 16px; line-height:1.6;\">Xin chao {display_name}, duoi day la phan hoi cho lien he cua ban:</p>
            <div style=\"margin:0 0 16px; padding:16px; background:#f8fafc; border:1px solid #e2e8f0; border-radius:12px; white-space:pre-line; line-height:1.6;\">{body}</div>
            <p style=\"margin:0; line-height:1.6;\">Neu can ho tro them, ban vui long tiep tuc lien he WEBGIAYDA.</p>
        </div>
    </body>
</html>
"""
        return send_email(recipient, subject, text_content, html_content)