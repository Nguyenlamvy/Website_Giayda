# db_connect.py
# File dùng để kết nối Python với SQL Server

import pyodbc


# ====================================
# HÀM KẾT NỐI SQL SERVER
# ====================================

def ket_noi_sqlserver():
    try:
        ket_noi = pyodbc.connect(
            "DRIVER={SQL Server};"
            "SERVER=localhost;"          # tên server SQL
            "DATABASE=Webgiayda;"        # tên database
            "Trusted_Connection=yes;"    # đăng nhập bằng Windows
        )
        
        # Tắt autocommit để kiểm soát transaction
        ket_noi.autocommit = False
        print("✅ Kết nối SQL Server thành công - Database: Webgiayda")
        return ket_noi

    except Exception as loi:
        print("❌ Lỗi kết nối SQL Server:", loi)
        return None


# ====================================
# HÀM LẤY DỮ LIỆU (SELECT)
# ====================================

def lay_du_lieu(sql, tham_so=None):

    conn = ket_noi_sqlserver()

    if conn is None:
        return []

    cursor = conn.cursor()

    try:
        if tham_so:
            cursor.execute(sql, tham_so)
        else:
            cursor.execute(sql)

        du_lieu = cursor.fetchall()

        # Nếu là INSERT/UPDATE/DELETE với OUTPUT, cần commit
        sql_upper = sql.strip().upper()
        if sql_upper.startswith(('INSERT', 'UPDATE', 'DELETE')) and 'OUTPUT' in sql_upper:
            conn.commit()
            print(f"✅ COMMIT thành công - Số dòng trả về: {len(du_lieu)}")
            if len(du_lieu) > 0:
                print(f"   ID vừa insert: {du_lieu[0][0]}")

        return du_lieu

    except Exception as loi:
        print("❌ Lỗi lay_du_lieu:", loi)
        print(f"   SQL: {sql[:100]}...")
        conn.rollback()
        return []

    finally:
        conn.close()


# ====================================
# HÀM THÊM / SỬA / XÓA DỮ LIỆU
# ====================================

def thuc_thi(sql, tham_so=None):

    conn = ket_noi_sqlserver()

    if conn is None:
        return False

    cursor = conn.cursor()

    try:

        if tham_so:
            cursor.execute(sql, tham_so)
        else:
            cursor.execute(sql)

        conn.commit()
        print(f"✅ Thực thi & COMMIT thành công")

        return True

    except Exception as loi:

        print("❌ Lỗi thực thi SQL:", loi)
        print(f"   SQL: {sql[:100]}...")
        conn.rollback()
        return False

    finally:

        conn.close()


# ====================================
# TEST KẾT NỐI DATABASE
# ====================================

if __name__ == "__main__":

    print("Đang kiểm tra kết nối SQL Server...")

    conn = ket_noi_sqlserver()

    if conn:
        print("Kết nối thành công!")
        conn.close()
    else:
        print("Kết nối thất bại!")