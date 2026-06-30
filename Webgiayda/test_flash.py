from app.controllers.user_controller import _get_flash_products

products = _get_flash_products(limit=8)
print(f'Flash products: {len(products)}')
for p in products:
    print(f'  - {p["TenSanPham"]}: {p["PhanTramGiam"]}%')

if not products:
    print('\n❌ No flash products!')
    print('\nLikely causes:')
    print('1. No active promotions in KHUYENMAI')
    print('2. Promotions not linked to products in SANPHAM_KHUYENMAI')
    print('3. Promotion dates not active')
