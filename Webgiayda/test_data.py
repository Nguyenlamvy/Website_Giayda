from app.database.db_connect import lay_du_lieu
from app.controllers.user_controller import _get_all_products, _get_product_detail

# Test 1: Categories
print("=" * 50)
print("TEST 1: Categories")
print("=" * 50)
categories = lay_du_lieu(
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
print(f"Got {len(categories)} categories")
for cat in categories:
    print(f"  - {cat.TenDanhMuc}: {cat.SoSanPham} products")

# Test 2: Products
print("\n" + "=" * 50)
print("TEST 2: Get All Products")
print("=" * 50)
result = _get_all_products(page=1, per_page=5)
print(f"Total pages: {result['total_pages']}")
print(f"Total items: {result['total_items']}")
print(f"Got {len(result['items'])} items on this page")
if result['items']:
    item = result['items'][0]
    print(f"\nFirst product:")
    print(f"  Name: {item['TenSanPham']}")
    print(f"  Price: {item['GiaSauGiam']}")
    print(f"  Discount %: {item['PhanTramGiam']}")
    print(f"  Stock: {item['TongTonKho']}")
    print(f"  URL: {item['UrlAnh'][:80]}...")

# Test 3: Product Detail
print("\n" + "=" * 50)
print("TEST 3: Product Detail")
print("=" * 50)
if result['items']:
    prod_id = result['items'][0]['SanPhamID']
    detail = _get_product_detail(prod_id)
    print(f"Product ID: {prod_id}")
    print(f"Name: {detail['TenSanPham']}")
    print(f"Price: {detail['GiaSauGiam']}")
    print(f"Original Price: {detail['Gia']}")
    print(f"Discount %: {detail['PhanTramGiam']}")

print("\n✅ All tests completed")
