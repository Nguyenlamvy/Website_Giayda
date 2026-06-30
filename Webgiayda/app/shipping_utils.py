from datetime import datetime
import secrets


def generate_tracking_code(order_id):
    timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
    random_suffix = secrets.token_hex(2).upper()
    return f"WGD{int(order_id):06d}{timestamp}{random_suffix}"